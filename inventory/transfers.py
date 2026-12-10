"""GTI y transacciones locales. Las transiciones de stock pertenecen a PL/SQL."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import transaction

from .models import Movement, Transfer, TransferDiscrepancy
from .services import InventoryError, call_inventory


class TransferError(InventoryError):
    pass


def _key(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise TransferError("La confirmación no es válida. Recargue el formulario.") from exc


def _quantity(value):
    try:
        value = Decimal(str(value))
        if not value.is_finite() or value <= 0 or value >= Decimal("10000000000") or value != value.quantize(Decimal("0.0001")):
            raise ValueError
        return value
    except (ValueError, InvalidOperation) as exc:
        raise TransferError("Indique una cantidad positiva con hasta cuatro decimales.") from exc


def _fingerprint(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def create_transfer(*, key, user, source_id, destination_id, lot_id, location_id,
                    quantity, document, notes=""):
    key = _key(key)
    quantity = _quantity(quantity)
    document, notes = document.strip(), notes.strip()
    if not document or len(document) > 60 or len(notes) > 240:
        raise TransferError("Indique una solicitud de hasta 60 caracteres y una observación de hasta 240.")
    with transaction.atomic():
        pk = call_inventory("crear_transferencia", [key, user.pk, source_id, destination_id,
                            lot_id, location_id, quantity, document, notes])
        return Transfer.objects.get(pk=pk)


def reserve_transfer(*, key, user_id, warehouse_id, transfer_id):
    with transaction.atomic():
        pk = call_inventory("reservar_transferencia", [_key(key), user_id, warehouse_id, transfer_id])
        return Transfer.objects.get(pk=pk)


def cancel_transfer(*, user_id, warehouse_id, transfer_id, reason):
    with transaction.atomic():
        pk = call_inventory("cancelar_transferencia", [user_id, warehouse_id, transfer_id, reason.strip()])
        return Transfer.objects.get(pk=pk)


def dispatch_transfer(*, key, user_id, warehouse_id, transfer_id, document, note=""):
    key = _key(key)
    document, note = document.strip(), note.strip()
    fingerprint = _fingerprint(["DESPACHO_GTI", user_id, warehouse_id, transfer_id, document, note])
    with transaction.atomic():
        pk = call_inventory("despachar_transferencia", [key, fingerprint, user_id, warehouse_id,
                            transfer_id, document, note])
        return Movement.objects.get(pk=pk)


def receive_transfer(*, key, user_id, warehouse_id, transfer_id, quantity, location_id, document, note=""):
    key = _key(key)
    quantity = _quantity(quantity)
    document, note = document.strip(), note.strip()
    fingerprint = _fingerprint(["RECEPCION_GTI", user_id, warehouse_id, transfer_id,
                               str(quantity.normalize()), location_id, document, note])
    with transaction.atomic():
        pk = call_inventory("recibir_transferencia", [key, fingerprint, user_id, warehouse_id,
                            transfer_id, quantity, location_id, document, note])
        return Movement.objects.get(pk=pk)


def report_discrepancy(*, key, user_id, warehouse_id, transfer_id, kind, quantity, document, reason):
    with transaction.atomic():
        pk = call_inventory("diferencia_transferencia", [_key(key), user_id, warehouse_id, transfer_id,
                            kind, _quantity(quantity), document.strip(), reason.strip()])
        return TransferDiscrepancy.objects.get(pk=pk)


def resolve_discrepancy(*, key, user_id, warehouse_id, discrepancy_id, decision,
                        document, reason, location_id=None):
    key = _key(key)
    document, reason = document.strip(), reason.strip()
    if not document or len(document) > 60 or not reason or len(reason) > 240:
        raise TransferError("Indique documento de resolución (hasta 60 caracteres) y motivo (hasta 240).")
    fingerprint = _fingerprint([
        "RESOLVER_DIFERENCIA_GTI", user_id, warehouse_id, discrepancy_id,
        decision, location_id, document, reason,
    ])
    with transaction.atomic():
        pk = call_inventory("resolver_diferencia_transferencia", [
            key, fingerprint, user_id, warehouse_id, discrepancy_id,
            decision, location_id, document, reason,
        ])
        return TransferDiscrepancy.objects.select_related(
            "transfer", "movement", "created_by", "resolved_by"
        ).get(pk=pk)
