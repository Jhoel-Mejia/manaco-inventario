"""Reportes de lectura: movimientos históricos, Decimal y copia de sesión."""
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from time import sleep
from uuid import uuid4

import oracledb
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from .models import Assignment

MAX_ROWS = 5000
SNAPSHOT_SECONDS = 30 * 60
SESSION_REPORTS = "inventory_reports_v2"
REPORT_TITLES = {"stock": "Existencias físicas al corte", "kardex": "Kardex valorado por período"}
STOCK_COLUMNS = [("SKU", "text"), ("Producto", "text"), ("Familia", "text"),
    ("Unidad", "text"), ("Físico", "quantity"), ("Valor BOB", "money")]
LEDGER_COLUMNS = [("Movimiento", "text"), ("Fecha", "date"), ("Documento", "text"), ("Lote", "text"),
    ("Ubicación", "text"), ("Responsable", "text"), ("Tipo", "text"),
    ("Cantidad", "quantity"), ("Unitario BOB", "unit_cost"), ("Importe BOB", "money"),
    ("Saldo SKU", "quantity"), ("Valor SKU BOB", "money")]


class ReportError(Exception):
    def __init__(self, message, *, filters=None):
        super().__init__(message)
        self.filters = filters or {}


def authorize_report(user_id, warehouse_id, *, export=False):
    roles = ["GERENTE"] if export else ["GERENTE", "JEFE"]
    if not Assignment.objects.filter(user_id=user_id, user__is_active=True,
        warehouse_id=warehouse_id, warehouse__active=True, role__in=roles).exists():
        raise PermissionDenied("No tiene permiso para esta consulta o descarga.")


def _decimal_output(cursor, metadata):
    if metadata.type_code is oracledb.DB_TYPE_NUMBER:
        return cursor.var(oracledb.DB_TYPE_VARCHAR, arraysize=cursor.arraysize, outconverter=Decimal)


@contextmanager
def _readonly_cursor():
    if connection.in_atomic_block:
        raise ReportError("Genere el reporte en una consulta de lectura independiente.")
    connection.ensure_connection()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
        with connection.wrap_database_errors:
            with connection.connection.cursor() as cursor:
                cursor.outputtypehandler = _decimal_output
                yield cursor


def _utc_boundary(day):
    local = datetime.combine(day, time.min, tzinfo=timezone.get_default_timezone())
    return local.astimezone(dt_timezone.utc).replace(tzinfo=None)


def number(value, places):
    return format(value, f".{places}f")


def _rows(cursor):
    rows = cursor.fetchmany(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ReportError(f"La consulta supera {MAX_ROWS} filas. Restrinja los filtros; no se exportó un resultado incompleto.")
    return rows


def _signed_totals(cursor, warehouse_id, sku, end):
    cursor.execute("""
        SELECT NVL(SUM(CASE WHEN m.KIND='ENTRADA' THEN m.QUANTITY ELSE -m.QUANTITY END),0),
               NVL(SUM(CASE WHEN m.KIND='ENTRADA' THEN m.TOTAL_COST ELSE -m.TOTAL_COST END),0)
        FROM INV_MOVEMENT m JOIN INV_LOT l ON l.ID=m.LOT_ID
          JOIN INV_PRODUCT p ON p.ID=l.PRODUCT_ID JOIN INV_LOCATION u ON u.ID=m.LOCATION_ID
        WHERE u.WAREHOUSE_ID=:wid AND p.SKU=:sku AND m.HAPPENED_AT<:cutoff
    """, wid=warehouse_id, sku=sku, cutoff=end)
    return cursor.fetchone()


def _stock(cursor, warehouse_id, filters):
    cursor.execute("""
        SELECT p.SKU,p.NAME,p.FAMILY,p.UNIT,
          SUM(CASE WHEN m.KIND='ENTRADA' THEN m.QUANTITY ELSE -m.QUANTITY END),
          SUM(CASE WHEN m.KIND='ENTRADA' THEN m.TOTAL_COST ELSE -m.TOTAL_COST END)
        FROM INV_MOVEMENT m JOIN INV_LOT l ON l.ID=m.LOT_ID JOIN INV_PRODUCT p ON p.ID=l.PRODUCT_ID
          JOIN INV_LOCATION u ON u.ID=m.LOCATION_ID
        WHERE u.WAREHOUSE_ID=:wid AND m.HAPPENED_AT<:cutoff
          AND (:sku IS NULL OR p.SKU=:sku) AND (:family IS NULL OR p.FAMILY=:family)
        GROUP BY p.SKU,p.NAME,p.FAMILY,p.UNIT ORDER BY p.SKU
    """, wid=warehouse_id, cutoff=_utc_boundary(filters["as_of"]+timedelta(days=1)),
        sku=filters.get("sku") or None, family=filters.get("family") or None)
    data = _rows(cursor)
    totals, value = {}, Decimal(0)
    result = []
    for sku, name, family, unit, quantity, amount in data:
        if quantity < 0 or amount < 0 or (quantity == 0 and amount != 0):
            raise ReportError("El historial tiene un saldo no conciliado. Solicite revisión; no se corrigieron datos.")
        totals[unit] = totals.get(unit, Decimal(0)) + quantity
        value += amount
        result.append([sku, name or "", family or "", unit, number(quantity, 4), number(amount, 6)])
    summary = [{"label": "Total físico", "quantity": number(q, 4), "unit": unit}
        for unit, q in sorted(totals.items())]
    summary.append({"label": "Valor histórico total", "value": number(value, 6), "unit": "BOB"})
    return STOCK_COLUMNS, result, summary, ""


def _ledger(cursor, warehouse_id, filters):
    sku = filters["sku"]
    cursor.execute("SELECT NAME,UNIT FROM INV_PRODUCT WHERE SKU=:sku", sku=sku)
    product = cursor.fetchone()
    if not product:
        raise ReportError("Seleccione un SKU existente.")
    name, unit = product
    start = _utc_boundary(filters["date_from"])
    end = _utc_boundary(filters["date_to"]+timedelta(days=1))
    opening_q, opening_v = _signed_totals(cursor, warehouse_id, sku, start)
    closing_q, closing_v = _signed_totals(cursor, warehouse_id, sku, end)
    cursor.execute("""
        SELECT m.ID,m.HAPPENED_AT,m.DOCUMENT,l.CODE,u.CODE,a.USERNAME,m.KIND,m.QUANTITY,
          m.UNIT_COST,m.TOTAL_COST,m.WAREHOUSE_QTY,m.WAREHOUSE_VALUE
        FROM INV_MOVEMENT m JOIN INV_LOT l ON l.ID=m.LOT_ID JOIN INV_PRODUCT p ON p.ID=l.PRODUCT_ID
          JOIN INV_LOCATION u ON u.ID=m.LOCATION_ID JOIN AUTH_USER a ON a.ID=m.USER_ID
        WHERE u.WAREHOUSE_ID=:wid AND p.SKU=:sku AND m.HAPPENED_AT>=:start_at AND m.HAPPENED_AT<:end_at
        ORDER BY m.HAPPENED_AT,m.ID
    """, wid=warehouse_id, sku=sku, start_at=start, end_at=end)
    current_q, current_v = opening_q, opening_v
    in_q = in_v = out_q = out_v = Decimal(0)
    result = []
    for movement_id, happened, document, lot, location, actor, kind, quantity, cost, amount, balance_q, balance_v in _rows(cursor):
        if kind not in {"ENTRADA", "SALIDA"} or quantity <= 0 or amount < 0:
            raise ReportError("El Kardex tiene un movimiento no válido. Solicite revisión.")
        if kind == "ENTRADA":
            in_q, in_v = in_q+quantity, in_v+amount
            current_q, current_v = current_q+quantity, current_v+amount
        else:
            out_q, out_v = out_q+quantity, out_v+amount
            current_q, current_v = current_q-quantity, current_v-amount
        if current_q != balance_q or current_v != balance_v:
            raise ReportError("El Kardex no concilia con sus saldos históricos. Solicite revisión.")
        happened = happened.replace(tzinfo=dt_timezone.utc) if happened.tzinfo is None else happened
        result.append([str(int(movement_id)), happened.isoformat(), document, lot, location, actor, kind,
            number(quantity,4), number(cost,6), number(amount,6), number(balance_q,4), number(balance_v,6)])
    if (current_q, current_v) != (closing_q, closing_v):
        raise ReportError("El período no concilia. Solicite revisión; no se alteraron movimientos.")
    summary = [{"label": label, "quantity": number(q,4), "value": number(v,6), "unit": unit}
        for label, q, v in [("Saldo inicial",opening_q,opening_v),("Entradas",in_q,in_v),
            ("Salidas",out_q,out_v),("Saldo final",closing_q,closing_v)]]
    return LEDGER_COLUMNS, result, summary, f"{sku} · {name} · {unit}"


def build_report(*, user, warehouse, kind, filters):
    authorize_report(user.pk, warehouse.pk)
    if kind not in REPORT_TITLES:
        raise ReportError("Seleccione un reporte válido.")
    end = filters.get("as_of") if kind=="stock" else filters.get("date_to")
    start = filters.get("date_from") if kind=="kardex" else end
    if (type(end) is not date or type(start) is not date or end>timezone.localdate()
        or start>end or (kind=="kardex" and not filters.get("sku"))):
        raise ReportError("Revise SKU, fechas y rango; no se admiten fechas futuras.")
    for attempt in range(2):
        try:
            with localcontext() as arithmetic:
                arithmetic.prec = 50
                with _readonly_cursor() as cursor:
                    columns, rows, summary, product_label = (
                        _stock(cursor,warehouse.pk,filters) if kind=="stock" else _ledger(cursor,warehouse.pk,filters))
            break
        except DatabaseError as exc:
            if "ORA-01466" not in str(exc):
                raise
            # Oracle invalida la instantánea tras DDL/TRUNCATE. El atomic ya
            # revirtió; repetir toda la lectura, nunca mezclar saldos parciales.
            if attempt:
                raise ReportError("La definición del historial cambió durante la lectura. Genere el reporte de nuevo.") from exc
            # La limpieza Oracle usa TRUNCATE/DDL: una repetición inmediata
            # puede conservar la ventana temporal del mismo cambio de definición.
            sleep(1)
    generated = timezone.now()
    return {"id": str(uuid4()), "owner": user.pk, "warehouse_id": warehouse.pk,
        "warehouse_name": warehouse.name, "kind": kind, "title": REPORT_TITLES[kind],
        "generated_at": generated.isoformat(), "issued_at": generated.timestamp(), "actor": user.username,
        "filters": {key: value.isoformat() if isinstance(value,date) else value for key,value in filters.items()},
        "columns": [list(item) for item in columns], "rows": rows, "summary": summary, "product_label": product_label}


def save_report(session, report):
    session.pop("inventory_reports_v1", None)
    now = timezone.now().timestamp()
    valid = [item for item in session.get(SESSION_REPORTS, [])
        if now-item["issued_at"]<=SNAPSHOT_SECONDS and item["owner"]==report["owner"]]
    session[SESSION_REPORTS] = [report, *valid][:3]


def load_report(session, report_id, *, user, warehouse, export=False):
    authorize_report(user.pk, warehouse.pk, export=export)
    session.pop("inventory_reports_v1", None)
    now = timezone.now().timestamp()
    records = session.get(SESSION_REPORTS, [])
    report = next((item for item in records if item["id"]==report_id), None)
    session[SESSION_REPORTS] = [item for item in records if now-item["issued_at"]<=SNAPSHOT_SECONDS]
    if report is None:
        raise ReportError("La consulta caducó o fue reemplazada. Genérela de nuevo.")
    if report["owner"]!=user.pk or report["warehouse_id"]!=warehouse.pk:
        raise PermissionDenied("La consulta no pertenece al usuario y almacén activos.")
    if now-report["issued_at"]>SNAPSHOT_SECONDS:
        raise ReportError("La consulta caducó. Genérela de nuevo con los mismos filtros.",
            filters={"kind": report["kind"], **report["filters"]})
    return report


def display_cell(value, kind):
    if kind=="date":
        return timezone.localtime(datetime.fromisoformat(value)).strftime("%d/%m/%Y %H:%M:%S")
    if kind in {"quantity","money","unit_cost"}:
        places = {"quantity": 4, "money": 2, "unit_cost": 6}[kind]
        with localcontext() as ctx:
            ctx.prec = 50
            amount = Decimal(value).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        if not amount:
            amount = abs(amount)
        text = format(amount, f",.{places}f")
        if kind!="money":
            text = text.rstrip("0").rstrip(".")
        return text.replace(",", "_").replace(".", ",").replace("_", ".")
    return value


def report_metadata(report):
    labels = {"as_of": "Fecha de corte", "date_from": "Desde", "date_to": "Hasta", "sku": "SKU", "family": "Familia"}
    return [
        ("Reporte",report["title"]),("Almacén",report["warehouse_name"]),
        ("Producto",report["product_label"] or "Todos los seleccionados"),
        ("Generado",timezone.localtime(datetime.fromisoformat(report["generated_at"])).strftime("%d/%m/%Y %H:%M:%S")),
        ("Responsable",report["actor"]),
        *[(labels[key], str(value) or "Todos") for key,value in report["filters"].items()],
    ]
