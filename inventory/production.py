"""BOM, órdenes de trabajo, reservas y entrega parcial.

La reserva de existencias se ajusta en PKG_INVENTARIO; Django abre la
transacción y actualiza la OT. La entrega usa PKG_INVENTARIO para el movimiento
de salida, por lo que el stock sigue perteneciendo al paquete de inventario.
"""
from decimal import Decimal
import re
from uuid import UUID, uuid4

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from .models import (BOMLine, BillOfMaterials, Location, Lot, Movement, Product,
                     Reservation, WorkOrder, WorkOrderMaterial)
from .services import InventoryError, register_movement


class ProductionError(Exception):
    pass


def _decimal(value):
    return Decimal(str(value))


def _adjust_reserved(*, user_id, warehouse_id, product_id, lot_id, location_id, delta):
    """Llama a PKG_INVENTARIO.ajustar_reservado; el llamador controla el atomic."""
    try:
        connection.ensure_connection()
        call_timeout = connection.connection.call_timeout
        connection.connection.call_timeout = 10000
        try:
            with connection.wrap_database_errors:
                with connection.connection.cursor() as cursor:
                    output = cursor.var(float)
                    cursor.callproc("PKG_INVENTARIO.ajustar_reservado", [
                        user_id, warehouse_id, product_id, lot_id, location_id,
                        _decimal(delta), output,
                    ])
                    return Decimal(str(output.getvalue()))
        finally:
            connection.connection.call_timeout = call_timeout
    except DatabaseError as exc:
        text = str(exc)
        domain = re.search(r"ORA-200\d{2}: ([^\n]+)", text)
        if domain:
            raise ProductionError(domain.group(1)) from exc
        if any(code in text for code in ["ORA-30006", "ORA-00060", "ORA-00054"]):
            raise ProductionError("Otra operación está utilizando estas existencias. Espere y vuelva a intentar.") from exc
        raise


def _reservation_status(order):
    materials = list(order.materials.all())
    if all(m.delivered_quantity >= m.required_quantity for m in materials):
        return WorkOrder.Status.IN_PROGRESS
    if all(m.reserved_quantity + m.delivered_quantity >= m.required_quantity for m in materials):
        return WorkOrder.Status.RESERVED
    if any(m.reserved_quantity > 0 or m.delivered_quantity > 0 for m in materials):
        return WorkOrder.Status.PARTIAL_RESERVED
    return WorkOrder.Status.AUTHORIZED


def _execution_status(order):
    materials = list(order.materials.all())
    if any(m.delivered_quantity > 0 for m in materials):
        return WorkOrder.Status.IN_PROGRESS
    return _reservation_status(order)


def create_bom(*, product, user):
    with transaction.atomic():
        product = Product.objects.select_for_update().get(pk=product.pk)
        if not product.active or not product.manufacturable:
            raise ProductionError("Seleccione un producto activo marcado como fabricable en el catálogo.")
        last = BillOfMaterials.objects.filter(product=product).order_by("-version").first()
        version = (last.version + 1) if last else 1
        return BillOfMaterials.objects.create(product=product, version=version, created_by=user)


def add_bom_line(*, bom, component, quantity):
    quantity = _decimal(quantity)
    with transaction.atomic():
        bom = BillOfMaterials.objects.select_for_update().get(pk=bom.pk)
        if bom.active:
            raise ProductionError("Una BOM activa no se edita; cree una nueva versión.")
        if not component.active:
            raise ProductionError("El componente está inactivo.")
        if component.pk == bom.product_id:
            raise ProductionError("El producto terminado no puede ser su propio componente.")
        if quantity <= 0:
            raise ProductionError("La cantidad por unidad debe ser mayor que cero.")
        if BOMLine.objects.filter(bom=bom, component=component).exists():
            raise ProductionError("El componente ya tiene una línea en esta BOM.")
        return BOMLine.objects.create(bom=bom, component=component, quantity=quantity)


def activate_bom(*, bom):
    with transaction.atomic():
        bom = BillOfMaterials.objects.select_for_update().select_related("product").get(pk=bom.pk)
        if not bom.product.active or not bom.product.manufacturable:
            raise ProductionError("El producto debe estar activo y marcado como fabricable.")
        if not bom.lines.exists():
            raise ProductionError("Agregue al menos un componente antes de activar la BOM.")
        BillOfMaterials.objects.filter(product=bom.product, active=True).exclude(pk=bom.pk).update(active=False)
        bom.active = True
        bom.save(update_fields=["active"])
    return bom


def create_work_order(*, warehouse, product, quantity, user, notes=""):
    quantity = _decimal(quantity)
    if quantity <= 0:
        raise ProductionError("La cantidad a producir debe ser mayor que cero.")
    product = Product.objects.get(pk=product.pk)
    if not product.active or not product.manufacturable:
        raise ProductionError("El producto debe estar activo y marcado como fabricable.")
    if quantity % product.quantity_step:
        raise ProductionError("La cantidad no respeta el paso del producto a fabricar.")
    bom = BillOfMaterials.objects.filter(product=product, active=True).order_by("-version").first()
    if not bom:
        raise ProductionError("El producto no tiene una BOM activa.")
    if not bom.lines.exists():
        raise ProductionError("La BOM activa no tiene componentes.")
    with transaction.atomic():
        order = WorkOrder.objects.create(
            number=f"TMP-{uuid4().hex[:16]}",
            warehouse=warehouse,
            product=product,
            bom=bom,
            quantity=quantity,
            created_by=user,
            notes=notes.strip(),
        )
        order.number = f"OT-{order.pk:06d}"
        order.save(update_fields=["number"])
        for line in bom.lines.select_related("component"):
            required = (line.quantity * quantity).quantize(Decimal("0.0001"))
            if required <= 0:
                raise ProductionError("La BOM produce un requerimiento inválido.")
            WorkOrderMaterial.objects.create(work_order=order, product=line.component, required_quantity=required)
    return order


def authorize_work_order(*, order, user):
    with transaction.atomic():
        order = WorkOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != WorkOrder.Status.DRAFT:
            raise ProductionError("Solo se autoriza una OT en borrador.")
        if not order.materials.exists():
            raise ProductionError("La OT no tiene materiales requeridos.")
        order.status = WorkOrder.Status.AUTHORIZED
        order.authorized_by = user
        order.authorized_at = timezone.now()
        order.save(update_fields=["status", "authorized_by", "authorized_at"])
    return order


def cancel_work_order(*, order, user, reason=""):
    with transaction.atomic():
        order = WorkOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in (WorkOrder.Status.DRAFT, WorkOrder.Status.AUTHORIZED,
                                WorkOrder.Status.PARTIAL_RESERVED, WorkOrder.Status.RESERVED):
            raise ProductionError("La OT ya tiene entregas o está cerrada; no se cancela.")
        if order.materials.filter(delivered_quantity__gt=0).exists():
            raise ProductionError("No se cancela una OT con materiales entregados.")
        for reservation in Reservation.objects.select_for_update().filter(material__work_order=order):
            remaining = reservation.remaining
            if remaining > 0:
                _adjust_reserved(user_id=user.id,
                    warehouse_id=order.warehouse_id, product_id=reservation.material.product_id,
                    lot_id=reservation.lot_id, location_id=reservation.location_id, delta=-remaining)
                reservation.released_quantity += remaining
                reservation.save(update_fields=["released_quantity"])
                reservation.material.reserved_quantity -= remaining
                reservation.material.save(update_fields=["reserved_quantity"])
        order.status = WorkOrder.Status.CANCELLED
        order.cancel_reason = reason.strip()
        order.save(update_fields=["status", "cancel_reason"])
    return order


def reserve_material(*, key, user_id, warehouse_id, order_id, material_id, lot_id,
                     location_id, quantity):
    try:
        key = str(UUID(str(key)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProductionError("La confirmación no es válida. Recargue el formulario.") from exc
    quantity = _decimal(quantity)
    with transaction.atomic():
        order = WorkOrder.objects.select_for_update().select_related("product").get(pk=order_id)
        if order.warehouse_id != warehouse_id:
            raise ProductionError("La OT no pertenece al almacén activo.")
        if order.status not in (WorkOrder.Status.AUTHORIZED, WorkOrder.Status.PARTIAL_RESERVED,
                                WorkOrder.Status.RESERVED):
            raise ProductionError("La OT no está autorizada para reservar.")
        material = WorkOrderMaterial.objects.select_for_update().select_related("product").get(
            pk=material_id, work_order=order)
        if quantity <= 0:
            raise ProductionError("La cantidad a reservar debe ser mayor que cero.")
        if quantity % material.product.quantity_step:
            raise ProductionError(
                f"La cantidad debe ser múltiplo de {material.product.quantity_step} {material.product.unit}.")
        existing = Reservation.objects.filter(key=key).first()
        if existing:
            if (existing.material_id == material.id and existing.lot_id == lot_id
                    and existing.location_id == location_id and existing.quantity == quantity):
                return existing
            raise ProductionError("Esta confirmación ya fue usada para otra reserva.")
        if quantity > material.to_reserve:
            raise ProductionError(f"Solo quedan {material.to_reserve} {material.product.unit} por reservar.")
        lot = Lot.objects.select_related("product").get(pk=lot_id)
        if lot.product_id != material.product_id:
            raise ProductionError("El lote no corresponde al material de la OT.")
        if not Location.objects.filter(pk=location_id, warehouse=order.warehouse, active=True).exists():
            raise ProductionError("Seleccione una ubicación activa del almacén de la OT.")
        if lot.quality != Lot.Quality.FIT or (lot.expires_on and lot.expires_on <= timezone.localdate()):
            raise ProductionError("No se reserva un lote vencido o bloqueado por calidad.")
        _adjust_reserved(user_id=user_id, warehouse_id=warehouse_id, product_id=material.product_id,
            lot_id=lot.id, location_id=location_id, delta=quantity)
        reservation = Reservation.objects.create(key=key, material=material, lot=lot,
            location_id=location_id, quantity=quantity, created_by_id=user_id)
        material.reserved_quantity += quantity
        material.save(update_fields=["reserved_quantity"])
        order.status = _reservation_status(order)
        order.save(update_fields=["status"])
        return reservation


def deliver_material(*, key, user_id, warehouse_id, order_id, reservation_id, quantity,
                     document, note=""):
    try:
        key = str(UUID(str(key)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProductionError("La confirmación no es válida. Recargue el formulario.") from exc
    quantity = _decimal(quantity)
    document = document.strip()
    note = note.strip()
    with transaction.atomic():
        order = WorkOrder.objects.select_for_update().select_related("product").get(pk=order_id)
        if order.warehouse_id != warehouse_id:
            raise ProductionError("La OT no pertenece al almacén activo.")
        if order.status not in (WorkOrder.Status.RESERVED, WorkOrder.Status.PARTIAL_RESERVED,
                                WorkOrder.Status.IN_PROGRESS):
            raise ProductionError("La OT no tiene una reserva disponible para entregar.")
        reservation = Reservation.objects.select_for_update().select_related(
            "material", "material__product", "lot", "location").get(
            pk=reservation_id, material__work_order=order)
        if quantity <= 0:
            raise ProductionError("La cantidad a entregar debe ser mayor que cero.")
        if quantity % reservation.material.product.quantity_step:
            raise ProductionError(
                f"La cantidad debe ser múltiplo de {reservation.material.product.quantity_step} "
                f"{reservation.material.product.unit}.")
        if quantity > reservation.remaining:
            raise ProductionError(f"Solo quedan {reservation.remaining} {reservation.material.product.unit} reservados.")
        if not document:
            raise ProductionError("Indique el documento de respaldo de la entrega.")
        existing = Movement.objects.filter(operation_id=key).first()
        if existing:
            if existing.reservation_id == reservation.id:
                return existing
            raise ProductionError("Esta confirmación ya fue usada para otra entrega.")
        _adjust_reserved(user_id=user_id, warehouse_id=warehouse_id,
            product_id=reservation.material.product_id, lot_id=reservation.lot_id,
            location_id=reservation.location_id, delta=-quantity)
        movement = register_movement(
            key=key, user_id=user_id, warehouse_id=warehouse_id, lot_id=reservation.lot_id,
            location_id=reservation.location_id, kind="SALIDA", quantity=quantity,
            unit_cost=None, document=document, note=note,
        )
        movement.reservation = reservation
        movement.save(update_fields=["reservation"])
        reservation.delivered_quantity += quantity
        reservation.save(update_fields=["delivered_quantity"])
        reservation.material.reserved_quantity -= quantity
        reservation.material.delivered_quantity += quantity
        reservation.material.save(update_fields=["reserved_quantity", "delivered_quantity"])
        order.status = _execution_status(order)
        order.save(update_fields=["status"])
        return movement
