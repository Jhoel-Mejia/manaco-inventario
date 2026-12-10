"""Mantenimiento conservador de catálogos y calidad de lotes vía PKG_INVENTARIO."""
import hashlib
import json
from uuid import UUID

from django.db import transaction
from django.db.models import Q

from .models import (Balance, BillOfMaterials, Location, LotQualityEvent,
                     Product, PurchaseOrder, PurchaseOrderLine, Supplier,
                     Transfer, WorkOrder, WorkOrderMaterial)
from .services import InventoryError, call_inventory


class CatalogError(InventoryError):
    pass


OPEN_PO_STATUSES = [
    PurchaseOrder.Status.DRAFT,
    PurchaseOrder.Status.APPROVED,
    PurchaseOrder.Status.PARTIAL,
]
OPEN_WO_STATUSES = [
    WorkOrder.Status.DRAFT,
    WorkOrder.Status.AUTHORIZED,
    WorkOrder.Status.PARTIAL_RESERVED,
    WorkOrder.Status.RESERVED,
    WorkOrder.Status.IN_PROGRESS,
    WorkOrder.Status.PENDING_CLOSE,
]
OPEN_TRANSFER_STATUSES = [
    Transfer.Status.PENDING,
    Transfer.Status.RESERVED,
    Transfer.Status.IN_TRANSIT,
    Transfer.Status.DIFFERENCE,
]


def _key(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CatalogError("La confirmación no es válida. Recargue el formulario.") from exc


def _fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def change_lot_quality(*, key, user_id, warehouse_id, lot_id, new_quality, document, reason):
    key = _key(key)
    document, reason = document.strip(), reason.strip()
    if not document or len(document) > 60 or not reason or len(reason) > 240:
        raise CatalogError("Indique documento de respaldo (hasta 60 caracteres) y motivo (hasta 240).")
    fingerprint = _fingerprint([
        "CALIDAD_LOTE", user_id, warehouse_id, lot_id, new_quality, document, reason,
    ])
    with transaction.atomic():
        pk = call_inventory("cambiar_calidad_lote", [
            key, fingerprint, user_id, warehouse_id, lot_id, new_quality, document, reason,
        ])
        return LotQualityEvent.objects.select_related(
            "lot__product", "warehouse", "created_by"
        ).get(pk=pk)


def update_product(*, product_id, name, family, manufacturable, size, color, perishable, active):
    name, family = name.strip(), family.strip()
    size, color = size.strip(), color.strip()
    if not name or not family:
        raise CatalogError("Nombre y familia son obligatorios.")
    with transaction.atomic():
        product = Product.objects.select_for_update().get(pk=product_id)
        if product.active and not active:
            if Balance.objects.filter(lot__product=product).filter(Q(quantity__gt=0) | Q(reserved__gt=0)).exists():
                raise CatalogError("No se puede desactivar un producto con existencias o reservas registradas.")
            if PurchaseOrderLine.objects.filter(product=product, purchase_order__status__in=OPEN_PO_STATUSES).exists():
                raise CatalogError("No se puede desactivar un producto con órdenes de compra abiertas.")
            if (WorkOrder.objects.filter(product=product, status__in=OPEN_WO_STATUSES).exists()
                    or WorkOrderMaterial.objects.filter(product=product, work_order__status__in=OPEN_WO_STATUSES).exists()):
                raise CatalogError("No se puede desactivar un producto con órdenes de trabajo abiertas.")
            if Transfer.objects.filter(lot__product=product, status__in=OPEN_TRANSFER_STATUSES).exists():
                raise CatalogError("No se puede desactivar un producto con transferencias abiertas.")
        if product.manufacturable and not manufacturable:
            if BillOfMaterials.objects.filter(product=product, active=True).exists():
                raise CatalogError("No se puede desmarcar como fabricable mientras tenga una BOM activa.")
            if WorkOrder.objects.filter(product=product, status__in=OPEN_WO_STATUSES).exists():
                raise CatalogError("No se puede desmarcar como fabricable mientras tenga una OT abierta.")
        product.name = name
        product.family = family
        product.manufacturable = bool(manufacturable)
        product.size = size
        product.color = color
        product.perishable = bool(perishable)
        product.active = bool(active)
        product.save(update_fields=[
            "name", "family", "manufacturable", "size", "color", "perishable", "active",
        ])
        return product


def toggle_location_active(*, location_id, warehouse_id, active):
    with transaction.atomic():
        location = Location.objects.select_for_update().get(pk=location_id, warehouse_id=warehouse_id)
        if location.active and not active:
            if Balance.objects.filter(location=location).filter(Q(quantity__gt=0) | Q(reserved__gt=0)).exists():
                raise CatalogError("No se puede desactivar una ubicación con saldo físico o reservas.")
            if Transfer.objects.filter(
                location=location,
                status__in=[Transfer.Status.PENDING, Transfer.Status.RESERVED],
            ).exists():
                raise CatalogError("No se puede desactivar una ubicación comprometida en una GTI pendiente o reservada.")
        location.active = bool(active)
        location.save(update_fields=["active"])
        return location


def update_supplier(*, supplier_id, name, active, lead_time_days, contact):
    name, contact = name.strip(), contact.strip()
    if not name:
        raise CatalogError("El nombre del proveedor es obligatorio.")
    if lead_time_days is None or lead_time_days < 0:
        raise CatalogError("El plazo estimado no puede ser negativo.")
    with transaction.atomic():
        supplier = Supplier.objects.select_for_update().get(pk=supplier_id)
        supplier.name = name
        supplier.active = bool(active)
        supplier.lead_time_days = lead_time_days
        supplier.contact = contact
        supplier.save(update_fields=["name", "active", "lead_time_days", "contact"])
        return supplier
