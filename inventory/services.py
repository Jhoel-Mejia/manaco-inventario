"""Coordinación de una operación. La regla de existencias reside en PL/SQL."""
import hashlib
import json
import re
from decimal import Decimal
from uuid import UUID
from django.db import connection, transaction, DatabaseError
from .models import Movement


class InventoryError(Exception):
    pass


def register_movement(*, key, user_id, warehouse_id, lot_id, location_id, kind,
                      quantity, unit_cost=None, document, note=""):
    try:
        key = str(UUID(str(key)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InventoryError("La confirmación no es válida. Recargue el formulario.") from exc
    quantity = Decimal(str(quantity))
    unit_cost = Decimal(str(unit_cost)) if unit_cost is not None and kind == "ENTRADA" else None
    payload = [user_id, warehouse_id, lot_id, location_id, kind, str(quantity.normalize()),
               str(unit_cost.normalize()) if unit_cost is not None else None, document.strip(), note.strip()]
    fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()
    with transaction.atomic():
        movement_id = call_inventory("registrar_movimiento", [
            key, fingerprint, user_id, warehouse_id, lot_id, location_id, kind,
            quantity, unit_cost, document.strip(), note.strip()])
        return Movement.objects.select_related("lot__product", "location__warehouse", "user").get(pk=movement_id)


def call_inventory(procedure, parameters):
    """Invoca un procedimiento conocido con OUT entero; el servicio controla atomic."""
    try:
        connection.ensure_connection()
        call_timeout = connection.connection.call_timeout
        connection.connection.call_timeout = 10000
        try:
            with connection.wrap_database_errors:
                with connection.connection.cursor() as cursor:
                    output = cursor.var(int)
                    cursor.callproc("PKG_INVENTARIO." + procedure, [*parameters, output])
                    return int(output.getvalue())
        finally:
            connection.connection.call_timeout = call_timeout
    except DatabaseError as exc:
        text = str(exc)
        domain = re.search(r"ORA-20\d{3}: ([^\n]+)", text)
        if domain:
            raise InventoryError(domain.group(1)) from exc
        if any(code in text for code in ["ORA-30006", "ORA-00060", "ORA-00054"]):
            raise InventoryError("Otra operación está utilizando estas existencias. Espere y vuelva a confirmar.") from exc
        if any(code in text for code in ["DPY-4024", "DPI-1067"]):
            raise InventoryError("La operación tardó demasiado. Consulte su estado y reintente la misma confirmación.") from exc
        if "ORA-01438" in text:
            raise InventoryError("El valor del movimiento supera la precisión permitida. Revise cantidad y costo.") from exc
        raise
