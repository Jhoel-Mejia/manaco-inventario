"""Cálculos reproducibles; ninguna consulta ni escritura de inventario."""
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP, localcontext


class ControlError(Exception):
    pass


PARAMETERS = ("daily_demand", "lead_time", "daily_deviation", "lead_deviation", "z",
              "annual_demand", "order_cost", "holding_cost")


def decimal_value(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ControlError("Indique valores decimales finitos.") from exc


def quantity(value, step):
    result = decimal_value(value)
    if result < 0 or result >= Decimal("10000000000") or result % step:
        raise ControlError("La cantidad debe respetar el paso del producto y su precisión.")
    return result


def calculate(parameters, *, step, unit):
    step = decimal_value(step)
    if step <= 0 or step != step.quantize(Decimal("0.0001")):
        raise ControlError("El paso del producto debe ser positivo y tener hasta cuatro decimales.")
    values = {name: decimal_value(parameters[name]) for name in PARAMETERS}
    if any(value < 0 or value >= Decimal("10000000000") for value in values.values()):
        raise ControlError("Los parámetros deben ser no negativos y menores que 10.000.000.000.")
    if any(values[name] <= 0 for name in ("annual_demand", "order_cost", "holding_cost")):
        raise ControlError("Demanda anual, costo por pedido y tenencia H deben ser mayores que cero.")
    with localcontext() as context:
        context.prec = 40
        d, lead = values["daily_demand"], values["lead_time"]
        ss = values["z"] * (lead * values["daily_deviation"] ** 2 + d ** 2 * values["lead_deviation"] ** 2).sqrt()
        rop = d * lead + ss
        eoq = (2 * values["annual_demand"] * values["order_cost"] / values["holding_cost"]).sqrt()
        raw = {"ss": ss, "rop": rop, "eoq": eoq}
        operational = {name: (value / step).to_integral_value(
            rounding=ROUND_HALF_UP if name == "eoq" else ROUND_CEILING) * step for name, value in raw.items()}
        operational["eoq"] = max(step, operational["eoq"])
        for value in operational.values():
            quantity(value, step)
    return {"inputs": {name: str(value) for name, value in values.items()},
            "raw": {name: str(value) for name, value in raw.items()},
            "operational": {name: str(value) for name, value in operational.items()},
            "step": str(step), "unit": unit, "calendar": "CALENDARIO", "source": "ESTIMADO",
            "rule": "SS_ROP_EOQ_1", "precision": 40,
            "rounding": "SS/ROP al alza al paso; EOQ al más cercano HALF_UP, mínimo un paso"}


def stock_level(available, calibration):
    limits = calibration["operational"]
    if available <= Decimal(limits["ss"]):
        return "ROJO"
    if available <= Decimal(limits["rop"]):
        return "AMARILLO"
    return "VERDE"
