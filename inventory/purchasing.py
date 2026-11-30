"""Reglas de compras y recepciones. El stock sigue perteneciendo a PKG_INVENTARIO.

Django abre la transacción y actualiza el pendiente de la OC; PKG_INVENTARIO
registra el movimiento de entrada. Si una parte falla, el bloque atómico revierte
el stock, el Kardex, el lote y el pendiente.
"""
from decimal import Decimal
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from .models import Location, Lot, Movement, Operation, PurchaseOrder, PurchaseOrderLine
from .services import register_movement


class PurchaseError(Exception):
    pass


def create_purchase_order(*, warehouse, supplier, user, expected_on=None, notes=""):
    if not supplier.active:
        raise PurchaseError("El proveedor está inactivo.")
    with transaction.atomic():
        order = PurchaseOrder.objects.create(
            number=f"TMP-{uuid4().hex[:16]}",
            warehouse=warehouse,
            supplier=supplier,
            expected_on=expected_on,
            notes=notes.strip(),
            created_by=user,
        )
        order.number = f"OC-{order.pk:06d}"
        order.save(update_fields=["number"])
    return order


def add_purchase_line(*, order, product, quantity, unit_cost):
    quantity = Decimal(str(quantity))
    unit_cost = Decimal(str(unit_cost))
    with transaction.atomic():
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != PurchaseOrder.Status.DRAFT:
            raise PurchaseError("Solo se agregan líneas a una OC en borrador.")
        if not product.active:
            raise PurchaseError("El producto está inactivo.")
        if quantity <= 0:
            raise PurchaseError("La cantidad debe ser mayor que cero.")
        if unit_cost < 0:
            raise PurchaseError("El costo unitario no puede ser negativo.")
        if PurchaseOrderLine.objects.filter(purchase_order=order, product=product).exists():
            raise PurchaseError("El producto ya tiene una línea en esta OC.")
        return PurchaseOrderLine.objects.create(
            purchase_order=order, product=product, quantity=quantity, unit_cost=unit_cost
        )


def approve_purchase_order(*, order, user):
    with transaction.atomic():
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != PurchaseOrder.Status.DRAFT:
            raise PurchaseError("Solo se aprueba una OC en borrador.")
        if not order.lines.exists():
            raise PurchaseError("Agregue al menos una línea antes de aprobar.")
        order.status = PurchaseOrder.Status.APPROVED
        order.approved_by = user
        order.approved_at = timezone.now()
        order.save(update_fields=["status", "approved_by", "approved_at"])
    return order


def cancel_purchase_order(*, order, reason=""):
    with transaction.atomic():
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in (PurchaseOrder.Status.DRAFT, PurchaseOrder.Status.APPROVED):
            raise PurchaseError("Solo se cancela una OC en borrador o aprobada.")
        if order.lines.filter(received_quantity__gt=0).exists():
            raise PurchaseError("No se cancela una OC con recepciones.")
        order.status = PurchaseOrder.Status.CANCELLED
        order.cancel_reason = reason.strip()
        order.save(update_fields=["status", "cancel_reason"])
    return order


def _status_for(order):
    lines = list(order.lines.all())
    if all(line.received_quantity >= line.quantity for line in lines):
        return PurchaseOrder.Status.CLOSED
    if any(line.received_quantity > 0 for line in lines):
        return PurchaseOrder.Status.PARTIAL
    return PurchaseOrder.Status.APPROVED


def receive_purchase_line(*, key, user_id, warehouse_id, order_id, line_id, quantity,
                          lot_code, expires_on, quality, location_id, document, note=""):
    try:
        key = str(UUID(str(key)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise PurchaseError("La confirmación no es válida. Recargue el formulario.") from exc
    quantity = Decimal(str(quantity))
    document = document.strip()
    lot_code = lot_code.strip()
    note = note.strip()

    with transaction.atomic():
        order = PurchaseOrder.objects.select_for_update().get(pk=order_id)
        if order.warehouse_id != warehouse_id:
            raise PurchaseError("La OC no pertenece al almacén activo.")
        if order.status not in (PurchaseOrder.Status.APPROVED, PurchaseOrder.Status.PARTIAL):
            raise PurchaseError("Esta OC no admite recepciones.")
        line = PurchaseOrderLine.objects.select_for_update().get(pk=line_id, purchase_order=order)
        if not line.product.active:
            raise PurchaseError("El producto de la línea está inactivo.")
        if quantity <= 0:
            raise PurchaseError("La cantidad recibida debe ser mayor que cero.")
        if quantity % line.product.quantity_step:
            raise PurchaseError(f"La cantidad debe ser múltiplo de {line.product.quantity_step} {line.product.unit}.")
        if not lot_code:
            raise PurchaseError("Indique el código del lote recibido.")
        if not document:
            raise PurchaseError("Indique el documento de recepción.")

        existing = Movement.objects.select_related("lot").filter(operation_id=key).first()
        if existing:
            if existing.purchase_line_id != line.id:
                raise PurchaseError("La confirmación ya fue usada para otra operación.")
            if (existing.quantity != quantity or existing.lot.code != lot_code or existing.location_id != location_id
                    or existing.document != document or existing.user_id != user_id
                    or existing.unit_cost != line.unit_cost or existing.note != note):
                raise PurchaseError("Esta confirmación ya fue usada para datos diferentes.")
            return existing

        pending = line.quantity - line.received_quantity
        if quantity > pending:
            raise PurchaseError(f"El pendiente de esta línea es {pending} {line.product.unit}.")
        if not Location.objects.filter(pk=location_id, warehouse=order.warehouse, active=True).exists():
            raise PurchaseError("Seleccione una ubicación activa del almacén de la OC.")

        lot = Lot.objects.filter(product=line.product, code=lot_code).first()
        if lot:
            if expires_on and lot.expires_on and expires_on != lot.expires_on:
                raise PurchaseError("El lote ya existe con otra fecha de vencimiento. Use el código correcto.")
            if quality and lot.quality != quality:
                raise PurchaseError("El lote ya existe con otra condición de calidad.")
        else:
            lot = Lot.objects.create(product=line.product, code=lot_code, expires_on=expires_on, quality=quality)
        if line.product.perishable and not lot.expires_on:
            raise PurchaseError("El producto es perecedero y el lote necesita fecha de vencimiento.")

        existed = Operation.objects.filter(pk=key).exists()
        movement = register_movement(
            key=key, user_id=user_id, warehouse_id=warehouse_id, lot_id=lot.id,
            location_id=location_id, kind="ENTRADA", quantity=quantity,
            unit_cost=line.unit_cost, document=document, note=note,
        )
        if existed:
            if movement.purchase_line_id == line.id:
                return movement
            raise PurchaseError("La confirmación ya fue usada para otra operación.")
        line.received_quantity += quantity
        line.save(update_fields=["received_quantity"])
        movement.purchase_line = line
        movement.save(update_fields=["purchase_line"])
        order.status = _status_for(order)
        order.save(update_fields=["status"])
        return movement
