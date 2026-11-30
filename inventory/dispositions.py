"""Retorno útil y merma contra entrega; Oracle posee límites, valor y permisos."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction
from django.db.models import F, Q, Sum

from .models import MaterialDisposition, Movement
from .services import InventoryError, call_inventory


def register_disposition(*, key, user_id, warehouse_id, delivery_id, kind, quantity,
                         document, note, location_id=None):
    try:
        key = str(UUID(str(key)))
        quantity = Decimal(str(quantity))
        if not quantity.is_finite():
            raise ValueError
    except (ValueError, TypeError, AttributeError, InvalidOperation) as exc:
        raise InventoryError("La confirmación o cantidad no es válida. Revise el formulario.") from exc
    document, note = document.strip(), note.strip()
    payload = [user_id, warehouse_id, delivery_id, kind, str(quantity.normalize()),
               location_id, document, note]
    fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()
    with transaction.atomic():
        result = call_inventory("registrar_disposicion", [key, fingerprint, user_id, warehouse_id,
            delivery_id, kind, quantity, location_id, document, note])
        return MaterialDisposition.objects.get(pk=result)


def review_scrap(*, user_id, warehouse_id, disposition_id, decision, reason=""):
    with transaction.atomic():
        result = call_inventory("resolver_merma", [user_id, warehouse_id, disposition_id,
            decision, reason.strip()])
        return MaterialDisposition.objects.get(pk=result)


def deliveries_with_dispositions(order):
    """Una agregación por entrega; reservas y entregado conservan su historia."""
    active = ~Q(dispositions__status=MaterialDisposition.Status.REJECTED)
    return Movement.objects.filter(reservation__material__work_order=order, kind="SALIDA").select_related(
        "lot__product", "location", "user", "reservation__material__work_order").annotate(
        returned=Sum("dispositions__quantity", filter=Q(dispositions__kind="DEVOLUCION"), default=0),
        scrap_pending=Sum("dispositions__quantity", filter=Q(dispositions__status="PENDIENTE"), default=0),
        scrapped=Sum("dispositions__quantity", filter=Q(dispositions__status="APROBADA"), default=0),
        committed=Sum("dispositions__quantity", filter=active, default=0),
    ).annotate(justifiable=F("quantity") - F("committed")).order_by("-id")
