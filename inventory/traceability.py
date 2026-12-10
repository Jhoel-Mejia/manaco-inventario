"""Consultas de trazabilidad por lote dentro del almacén activo."""
from django.db.models import Exists, OuterRef, Q

from .models import Balance, Lot, LotQualityEvent, Movement, ProductionCompletion, ProductionConsumption, Transfer


def transfers_for(warehouse):
    return Transfer.objects.filter(Q(source=warehouse) | Q(destination=warehouse))


def visible_lots(warehouse):
    return Lot.objects.select_related("product").filter(
        Exists(Movement.objects.filter(lot_id=OuterRef("pk"), location__warehouse=warehouse))
        | Exists(Balance.objects.filter(lot_id=OuterRef("pk"), location__warehouse=warehouse))
        | Exists(LotQualityEvent.objects.filter(lot_id=OuterRef("pk"), warehouse=warehouse))
        | Exists(transfers_for(warehouse).filter(lot_id=OuterRef("pk")))
    )


def lot_movements(lot, warehouse):
    return Movement.objects.filter(lot=lot, location__warehouse=warehouse).select_related(
        "location", "user", "purchase_line__purchase_order", "transfer",
        "reservation__material__work_order", "production_completion__work_order",
        "material_return__delivery__reservation__material__work_order",
    ).order_by("-happened_at", "-pk")


def movement_order(movement):
    if completion := getattr(movement, "production_completion", None):
        return completion.work_order
    if returned := getattr(movement, "material_return", None):
        movement = returned.delivery
    if movement.reservation:
        return movement.reservation.material.work_order
    return None


def direct_consumptions(warehouse):
    return ProductionConsumption.objects.filter(
        consumed_quantity__gt=0, completion__status=ProductionCompletion.Status.RECEIVED,
        completion__work_order__warehouse=warehouse,
        completion__movement__location__warehouse=warehouse, delivery__location__warehouse=warehouse,
    ).select_related("completion__work_order", "completion__movement__lot__product",
                     "delivery__lot__product").order_by("-completion__reviewed_at", "pk")
