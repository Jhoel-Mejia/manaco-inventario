"""Coordinación de cierre; balance, permisos y escrituras pertenecen a Oracle."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction

from .models import ProductionCompletion
from .services import InventoryError, call_inventory


def _key(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InventoryError("La confirmación no es válida. Recargue el formulario.") from exc


def _fingerprint(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def declare_production(*, key, user_id, warehouse_id, order_id, quantity,
                       document, reason="", consumption_confirmed=False):
    key = _key(key)
    try:
        quantity = Decimal(str(quantity))
        if not quantity.is_finite():
            raise ValueError
    except (ValueError, InvalidOperation) as exc:
        raise InventoryError("La cantidad producida no es válida.") from exc
    document, reason = document.strip(), reason.strip()
    fingerprint = _fingerprint([user_id, warehouse_id, order_id, str(quantity.normalize()),
        document, reason, bool(consumption_confirmed)])
    with transaction.atomic():
        result = call_inventory("declarar_produccion", [key, fingerprint, user_id, warehouse_id,
            order_id, quantity, document, reason, int(bool(consumption_confirmed))])
        return ProductionCompletion.objects.get(pk=result)


def return_production(*, user_id, warehouse_id, completion_id, reason):
    with transaction.atomic():
        result = call_inventory("devolver_produccion", [user_id, warehouse_id,
            completion_id, reason.strip()])
        return ProductionCompletion.objects.get(pk=result)


def receive_production(*, key, user_id, warehouse_id, completion_id, lot_code,
                       location_id, document, inspection_note, inspected=False, expires_on=None):
    key = _key(key)
    lot_code, document, inspection_note = lot_code.strip(), document.strip(), inspection_note.strip()
    fingerprint = _fingerprint([user_id, warehouse_id, completion_id, lot_code,
        location_id, str(expires_on) if expires_on else None, document, inspection_note, bool(inspected)])
    with transaction.atomic():
        result = call_inventory("recibir_produccion", [key, fingerprint, user_id, warehouse_id,
            completion_id, lot_code, location_id, expires_on, document, inspection_note, int(bool(inspected))])
        return ProductionCompletion.objects.get(pk=result)
