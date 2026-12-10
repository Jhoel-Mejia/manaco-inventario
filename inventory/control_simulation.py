"""Simulación diaria de demanda pendiente; no crea órdenes ni mueve existencias."""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext
from random import Random
from platform import python_version

from django.db import transaction

from .control import authorize, confirmation_key
from .control_math import ControlError, quantity
from .models import Assignment, PolicyCalibration, PolicySimulation


def simulate(calibration, *, days, initial_stock, seed):
    if type(days) is not int or not 1 <= days <= 365 or type(seed) is not int or not 0 <= seed <= 4294967295:
        raise ControlError("Use entre 1 y 365 días y una semilla entera entre 0 y 4294967295.")
    step = Decimal(calibration["step"])
    initial = quantity(initial_stock, step)
    inputs = {name: Decimal(value) for name, value in calibration["inputs"].items()}
    if inputs["lead_time"] < 1:
        raise ControlError("La simulación diaria necesita un plazo medio de al menos un día.")
    limits = {name: Decimal(value) for name, value in calibration["operational"].items()}
    random = Random(seed)
    scenarios = []
    for day in range(1,days+1):
        demand_draw = (Decimal(str(random.gauss(float(inputs["daily_demand"]),float(inputs["daily_deviation"]))))
                       if inputs["daily_deviation"] else inputs["daily_demand"])
        demand = (max(Decimal("0"),demand_draw)/step).to_integral_value(rounding=ROUND_HALF_UP)*step
        quantity(demand,step)
        lead_draw = (Decimal(str(random.gauss(float(inputs["lead_time"]),float(inputs["lead_deviation"]))))
                     if inputs["lead_deviation"] else inputs["lead_time"])
        lead = max(1,int(lead_draw.to_integral_value(rounding=ROUND_CEILING)))
        scenarios.append({"day":day,"demand":str(demand),"lead":lead})
    results = {}
    with localcontext() as context:
        context.prec = 40
        for name in ("sQ","sS"):
            stock, backlog = initial, Decimal("0")
            deliveries, rows = [], []
            total_demand = shortage = served = stock_sum = Decimal("0")
            orders = 0
            for scenario in scenarios:
                day, demand = scenario["day"], Decimal(scenario["demand"])
                received = sum((amount for due,amount in deliveries if due == day),Decimal("0"))
                deliveries = [(due,amount) for due,amount in deliveries if due > day]
                stock += received
                old_served = min(stock,backlog)
                stock -= old_served
                backlog -= old_served
                immediate = min(stock,demand)
                stock -= immediate
                new_shortage = demand-immediate
                backlog += new_shortage
                total_demand += demand
                shortage += new_shortage
                served += old_served+immediate
                stock_sum += stock
                in_order = sum((amount for _,amount in deliveries),Decimal("0"))
                position = stock+in_order-backlog
                ordered = Decimal("0")
                if position <= limits["rop"]:
                    ordered = limits["eoq"] if name == "sQ" else limits["rop"]+limits["eoq"]-position
                    quantity(ordered,step)
                    deliveries.append((day+scenario["lead"],ordered))
                    orders += 1
                rows.append({"day":day,"demand":str(demand),"lead":scenario["lead"],
                    "received":str(received),"stock":str(stock),"backlog":str(backlog),
                    "shortage":str(new_shortage),"served":str(old_served+immediate),"ordered":str(ordered)})
            holding = stock_sum * inputs["holding_cost"] / Decimal(365)
            ordering = inputs["order_cost"] * orders
            results[name] = {"rows":rows,"summary":{"total_demand":str(total_demand),
                "served":str(served),"new_shortage":str(shortage),"final_backlog":str(backlog),
                "final_stock":str(stock),"pending_orders":str(sum((amount for _,amount in deliveries),Decimal("0"))),
                "average_stock":str(stock_sum/Decimal(days)),"orders":orders,
                "immediate_service":str((1-shortage/total_demand)*100) if total_demand else None,
                "ordering_cost":str(ordering.quantize(Decimal("0.000001"))),
                "holding_cost":str(holding.quantize(Decimal("0.000001"))),
                "modeled_cost":str((ordering+holding).quantize(Decimal("0.000001")))}}
    return {"scenarios":scenarios,"policies":results,"rules":{
        "engine":f"DAILY_BACKLOG_1 · Python {python_version()} · Random.gauss",
        "demand":"Distribución normal truncada en cero, redondeada al paso HALF_UP",
        "lead":"Días calendario enteros al alza, mínimo uno",
        "sequence":"Recepción, atender pendientes anteriores, demanda nueva, revisión al cierre",
        "shortage":"Demanda pendiente hasta atenderse; servicio mide atención inmediata",
        "holding":"H/365 × suma del stock final diario; sin costo de faltante inventado",
        "sQ":"s=ROP, Q=EOQ; una orden por revisión", "sS":"s=ROP, S=ROP+EOQ"}}


def save_simulation(*, key, user, calibration_id, days, initial_stock, seed):
    key = confirmation_key(key)
    calibration = PolicyCalibration.objects.select_related("policy").get(pk=calibration_id)
    authorize(user.pk,calibration.policy.warehouse_id,[Assignment.Role.CHIEF,Assignment.Role.MANAGER])
    parameters = {"days":days,"initial_stock":str(quantity(initial_stock,Decimal(calibration.calculation["step"]))),
                  "seed":seed,"calendar":"CALENDARIO"}
    # El bloqueo de la calibración serializa reenvíos, sin alterar su contenido.
    with transaction.atomic():
        PolicyCalibration.objects.select_for_update().get(pk=calibration.pk)
        existing = PolicySimulation.objects.filter(key=key).first()
        if existing:
            if existing.created_by_id != user.pk or existing.calibration_id != calibration.pk or existing.parameters != parameters:
                raise ControlError("Esta confirmación ya se usó para otro escenario.")
            return existing
        results = simulate(calibration.calculation,days=days,initial_stock=initial_stock,seed=seed)
        record,created=PolicySimulation.objects.get_or_create(key=key,defaults={"calibration":calibration,
            "parameters":parameters,"results":results,"created_by":user})
        if not created:
            raise ControlError("Esta confirmación ya se usó para otro escenario.")
        return record
