"""Pure unit-cost preview calculations. Rates are explicit trial inputs."""
from decimal import Decimal


def calculate_unit_cost(*, price, cost_cny, freight_cny, commission,
                        duty_rate, fx_rate, export_rebate_basis_cny=None,
                        export_rebate_rate=None):
    """Return a CNY unit-cost preview; callers must validate and label inputs."""
    if (export_rebate_basis_cny is None) != (export_rebate_rate is None):
        raise ValueError("export rebate basis and rate must be supplied together")
    price, cost, freight, commission, duty, fx = map(
        lambda value: Decimal(str(value)),
        (price, cost_cny, freight_cny, commission, duty_rate, fx_rate),
    )
    price_cny = price * fx
    unit_cost = cost
    duty_base = cost + freight
    duty_cny = duty_base * duty
    landed = duty_base + duty_cny
    rebate = (Decimal(str(export_rebate_basis_cny)) * Decimal(str(export_rebate_rate))
              if export_rebate_basis_cny is not None else Decimal("0"))
    commission_cny = price_cny * commission
    net_operating_cost = landed - rebate
    profit = price_cny - landed - commission_cny + rebate
    margin = profit / price_cny if price_cny else None
    roi = profit / landed if landed else None
    bep_cny = (max(Decimal("0"), net_operating_cost) / (Decimal("1") - commission)
               if commission != Decimal("1") else None)
    bep = bep_cny / fx if bep_cny is not None and fx else None
    return {
        "price_cny": price_cny, "unit_cost": unit_cost, "duty_base": duty_base,
        "duty_cny": duty_cny, "estimated_export_rebate_cny": rebate,
        "net_operating_cost": net_operating_cost,
        "landed_cost": landed, "commission_cny": commission_cny,
        "profit": profit, "margin": margin, "roi": roi, "bep_price": bep,
        "bep_price_cny": bep_cny,
    }
