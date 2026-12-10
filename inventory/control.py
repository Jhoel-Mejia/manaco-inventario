"""Medición, calibración y decisiones de reposición; nunca escribe stock."""
from decimal import Decimal
from uuid import UUID

from django.db import connection, transaction
from django.utils import timezone

from .control_math import ControlError, calculate, decimal_value, stock_level
from .models import (Assignment, ControlEvaluation, PolicyCalibration, Product, PurchaseOrder,
                     ReplenishmentAlert, ReplenishmentPolicy, ReplenishmentRecommendation, Supplier)
from .purchasing import add_purchase_line, create_purchase_order


def authorize(user_id, warehouse_id, roles=None):
    assignments = Assignment.objects.filter(user_id=user_id, user__is_active=True,
        warehouse_id=warehouse_id, warehouse__active=True)
    assignments = assignments.filter(role__in=roles if roles is not None else Assignment.Role.values)
    if not assignments.exists():
        raise ControlError("No tiene permiso para esta operación en el almacén.")


def confirmation_key(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ControlError("La confirmación no es válida. Recargue el formulario.") from exc


def measure_inventory(*, product_id, warehouse_id, as_of=None):
    """Un SELECT Oracle conserva la misma instantánea para todos los sumandos."""
    as_of = as_of or timezone.localdate()
    with connection.cursor() as cursor:
        cursor.execute("""
          WITH ctx AS (SELECT %s pid, %s wid, %s cutoff FROM DUAL),
          balances AS (
            SELECT b.quantity,b.reserved,l.quality,l.expires_on
            FROM INV_BALANCE b JOIN INV_LOT l ON l.id=b.lot_id
              JOIN INV_LOCATION p ON p.id=b.location_id CROSS JOIN ctx
            WHERE l.product_id=ctx.pid AND p.warehouse_id=ctx.wid
          ), transfers AS (
            SELECT t.* FROM INV_TRANSFER t JOIN INV_LOT l ON l.id=t.lot_id CROSS JOIN ctx
            WHERE l.product_id=ctx.pid
          )
          SELECT
            (SELECT NVL(SUM(quantity),0) FROM balances),
            (SELECT NVL(SUM(reserved),0) FROM balances),
            (SELECT NVL(SUM(quantity),0) FROM balances WHERE quality='APTO' AND (expires_on IS NULL OR expires_on>ctx.cutoff)),
            (SELECT NVL(SUM(reserved),0) FROM balances WHERE quality='APTO' AND (expires_on IS NULL OR expires_on>ctx.cutoff)),
            (SELECT NVL(SUM(p.quantity-p.received_quantity),0) FROM INV_PURCHASE_LINE p
              JOIN INV_PURCHASE_ORDER o ON o.id=p.purchase_order_id
              WHERE p.product_id=ctx.pid AND o.warehouse_id=ctx.wid AND o.status IN ('APROBADA','RECIBIDA_PARCIAL')),
            (SELECT NVL(SUM(t.quantity-t.received_quantity-t.lost_quantity),0) FROM transfers t JOIN INV_LOT l ON l.id=t.lot_id
              WHERE t.destination_id=ctx.wid AND t.status='EN_TRANSITO' AND l.quality='APTO'
                AND (l.expires_on IS NULL OR l.expires_on>ctx.cutoff)),
            (SELECT NVL(SUM(quantity-received_quantity-lost_quantity),0) FROM transfers WHERE destination_id=ctx.wid AND status='CON_DIFERENCIA'),
            (SELECT NVL(SUM(GREATEST(m.required_quantity-m.delivered_quantity,0)),0)
              FROM INV_WORK_ORDER_MATERIAL m JOIN INV_WORK_ORDER o ON o.id=m.work_order_id
              WHERE m.product_id=ctx.pid AND o.warehouse_id=ctx.wid
                AND o.status IN ('AUTORIZADA','RESERVADA_PARCIAL','RESERVADA','EN_EJECUCION','PENDIENTE_CIERRE')),
            (SELECT NVL(SUM(quantity),0) FROM transfers WHERE source_id=ctx.wid AND status IN ('PENDIENTE','RESERVADA')),
            (SELECT NVL(SUM(r.quantity-r.delivered_quantity-r.released_quantity),0)
              FROM INV_RESERVATION r JOIN INV_WORK_ORDER_MATERIAL m ON m.id=r.material_id
                JOIN INV_WORK_ORDER o ON o.id=m.work_order_id
              WHERE m.product_id=ctx.pid AND o.warehouse_id=ctx.wid),
            (SELECT NVL(SUM(quantity),0) FROM transfers WHERE source_id=ctx.wid AND status='RESERVADA')
          FROM ctx
        """, [product_id, warehouse_id, as_of])
        names = ("physical", "reserved", "fit", "fit_reserved", "on_order", "in_transit",
                 "in_difference", "work_committed", "transfer_committed", "work_reserved", "transfer_reserved")
        values = {name: Decimal(str(value)).quantize(Decimal("0.0001"))
                  for name, value in zip(names, cursor.fetchone())}
    tracked = values["work_reserved"] + values["transfer_reserved"]
    if tracked < 0 or tracked > values["reserved"]:
        raise ControlError("Las reservas documentadas no coinciden con el saldo reservado. Solicite revisión antes de reponer.")
    values["other_reserved"] = values["reserved"] - tracked
    values["available"] = values["fit"] - values["fit_reserved"]
    values["unusable"] = values["physical"] - values["fit"]
    values["committed"] = values["work_committed"] + values["transfer_committed"] + values["other_reserved"]
    values["position"] = values["fit"] + values["on_order"] + values["in_transit"] - values["committed"]
    return {**{name: str(value) for name, value in values.items()}, "as_of": str(as_of)}


def calibrate_policy(*, key, user, warehouse_id, product_id, parameters, source_notes):
    authorize(user.pk, warehouse_id, [Assignment.Role.CHIEF])
    key = confirmation_key(key)
    source_notes = source_notes.strip()
    if not source_notes or len(source_notes) > 500:
        raise ControlError("Describa la fuente y los supuestos de los datos estimados (hasta 500 caracteres).")
    product = Product.objects.get(pk=product_id)
    if not product.active:
        raise ControlError("El producto está inactivo.")
    calculation = calculate(parameters, step=product.quantity_step, unit=product.unit)
    with transaction.atomic():
        policy, _ = ReplenishmentPolicy.objects.get_or_create(warehouse_id=warehouse_id, product=product)
        policy = ReplenishmentPolicy.objects.select_for_update().get(pk=policy.pk)
        existing = PolicyCalibration.objects.filter(key=key).first()
        if existing:
            if (existing.policy_id != policy.pk or existing.created_by_id != user.pk
                    or existing.calculation != calculation or existing.source_notes != source_notes):
                raise ControlError("Esta confirmación ya se usó para datos diferentes.")
            return existing
        last = policy.calibrations.first()
        record, created = PolicyCalibration.objects.get_or_create(key=key, defaults={"policy":policy,
            "version":last.version+1 if last else 1,"calculation":calculation,"source_notes":source_notes,"created_by":user})
        if not created:
            raise ControlError("Esta confirmación ya se usó para otra política.")
        return record


def _evaluate_locked(policy, user_id):
    calibration = policy.calibrations.first()
    if not calibration:
        raise ControlError("Esta política todavía no tiene calibración.")
    data = calibration.calculation
    if data["unit"] != policy.product.unit or Decimal(data["step"]) != policy.product.quantity_step:
        raise ControlError("Cambió la unidad o el paso del producto; jefatura debe recalibrar.")
    measurement = measure_inventory(product_id=policy.product_id, warehouse_id=policy.warehouse_id)
    level = stock_level(Decimal(measurement["available"]), data)
    evaluation = policy.evaluations.first()
    if not evaluation or evaluation.calibration_id != calibration.pk or evaluation.measurement != measurement:
        evaluation = ControlEvaluation.objects.create(policy=policy,calibration=calibration,
            measurement=measurement,level=level,created_by_id=user_id)
    alert = ReplenishmentAlert.objects.filter(policy=policy).first()
    active = level != "VERDE"
    if alert:
        if alert.evaluation_id != evaluation.pk or alert.active != active:
            alert.evaluation, alert.active = evaluation, active
            alert.save(update_fields=["evaluation", "active"])
    elif active:
        ReplenishmentAlert.objects.create(policy=policy,evaluation=evaluation,active=True)
    opened = policy.recommendations.filter(status=ReplenishmentRecommendation.Status.OPEN).first()
    needs_order = Decimal(measurement["position"]) <= Decimal(data["operational"]["rop"])
    if opened and (not needs_order or opened.evaluation.calibration_id != calibration.pk):
        opened.status = ReplenishmentRecommendation.Status.OBSOLETE
        opened.save(update_fields=["status"])
        opened = None
    draft = policy.recommendations.filter(status=ReplenishmentRecommendation.Status.ORDERED,
        purchase_line__purchase_order__status=PurchaseOrder.Status.DRAFT).select_related("purchase_line__purchase_order").first()
    if needs_order and not opened and not draft:
        opened = ReplenishmentRecommendation.objects.create(policy=policy,evaluation=evaluation,
            quantity=Decimal(data["operational"]["eoq"]))
    return {"policy": policy, "calibration": calibration, "evaluation": evaluation,
            "measurement": measurement, "level": level, "recommendation": opened, "draft": draft}


def evaluate_policy(*, user_id, policy_id):
    with transaction.atomic():
        policy = ReplenishmentPolicy.objects.select_for_update().get(pk=policy_id)
        authorize(user_id, policy.warehouse_id)
        return _evaluate_locked(policy, user_id)


def convert_recommendation(*, user, recommendation_id, supplier_id, unit_cost, expected_on=None, notes=""):
    cost = decimal_value(unit_cost)
    if cost < 0 or cost >= Decimal("1000000000000") or cost != cost.quantize(Decimal("0.000001")):
        raise ControlError("Indique un costo unitario válido, no negativo y con hasta seis decimales.")
    notes = notes.strip()
    if len(notes) > 120:
        raise ControlError("La observación admite hasta 120 caracteres.")
    with transaction.atomic():
        recommendation = ReplenishmentRecommendation.objects.select_related("policy").get(pk=recommendation_id)
        policy = ReplenishmentPolicy.objects.select_for_update().get(pk=recommendation.policy_id)
        authorize(user.pk, policy.warehouse_id, [Assignment.Role.CHIEF])
        recommendation.refresh_from_db()
        order_notes = f"Reposición #{recommendation.pk} · evaluación #{recommendation.evaluation_id}. {notes}".strip()
        if recommendation.purchase_line_id:
            line = recommendation.purchase_line
            order = line.purchase_order
            if (order.supplier_id != supplier_id or line.unit_cost != cost or order.expected_on != expected_on
                    or order.notes != order_notes or order.created_by_id != user.pk):
                raise ControlError("La recomendación ya se convirtió en OC con datos diferentes.")
            return order
        current = _evaluate_locked(policy,user.pk)
        recommendation.refresh_from_db()
        if (recommendation.status != ReplenishmentRecommendation.Status.OPEN
                or not current["recommendation"] or current["recommendation"].pk != recommendation.pk):
            raise ControlError("La recomendación cambió con la nueva medición. Revise el tablero antes de crear la OC.")
        supplier = Supplier.objects.get(pk=supplier_id)
        if not supplier.active:
            raise ControlError("El proveedor está inactivo.")
        order = create_purchase_order(warehouse=policy.warehouse,supplier=supplier,user=user,
                                      expected_on=expected_on,notes=order_notes)
        line = add_purchase_line(order=order,product=policy.product,quantity=recommendation.quantity,unit_cost=cost)
        recommendation.status = ReplenishmentRecommendation.Status.ORDERED
        recommendation.purchase_line = line
        recommendation.save(update_fields=["status", "purchase_line"])
        return order
