"""Find a representable yard price using the actual roll quotation as the predicate."""
from decimal import Decimal, DecimalException, ROUND_CEILING, localcontext

from django.core.exceptions import ValidationError

from .trade_roll_cost import compute, _fmt
from .trade_units import offer_billable, purchase_unit


def checked_limit(data, target, cost):
    """Maximize supplier ticks under the same two upward roundings as the forward quote."""
    from .trade_forms import SECTIONS
    from .trade_logic import quote_unit

    field = SECTIONS["offer"][1]["price"]
    tick = Decimal(1).scaleb(-field.decimal_places)
    limit = int(field.max_value / tick)

    def forward(index):
        converted = cost(index * tick) / data["exchange"]
        if converted.adjusted() > 18:
            # Keep extreme out-of-range trial values printable without altering feasible forward checks.
            with localcontext() as ctx:
                ctx.prec = 80
                return quote_unit(converted.quantize(Decimal(".00000001"), rounding=ROUND_CEILING), data["margin"])
        return quote_unit(converted.quantize(Decimal(".00000001"), rounding=ROUND_CEILING), data["margin"])

    try:
        lo, hi = 0, limit + 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if forward(mid) <= target:
                lo = mid
            else:
                hi = mid
        checked = forward(lo)
        above = forward(hi) if hi <= limit else None
    except DecimalException:
        raise ValidationError("换算后超出报价精度范围，请核对数量、汇率和金额。") from None
    if (lo and checked > target) or (above is not None and above <= target):
        raise ValidationError("反推边界未通过正向核对，请复核。")
    return lo * tick, checked, above


def reverse_cost(data, currency, offer, per_box, labor, qty, carried, process_fees, use):
    mode = data["roll_reverse"]
    target, old = data.get("target"), data.get("old")
    if mode == "whole" and target and old is None:
        origin = "供应商整卷成品报价"
    elif mode == "history" and old and target is None:
        origin, target = "历史整卷成交价", old
    else:
        raise ValidationError("仅填写与所选依据一致的一项正数整卷价格。")
    # The unquoted case assumes the actual required yardage and only the stated surcharge.
    terms = offer or {"need": format(use, "f"), "unit": data["reverse_unit"], "extra": data["reverse_extra"]}
    if purchase_unit(terms["unit"]) != "码":
        raise ValidationError("按卷反推要求原料采购单位为码。")
    billed = offer_billable(terms)

    def simulation(price):
        return compute(data, dict(terms, price=format(price, "f")), per_box, labor, qty, carried, process_fees)

    ceiling, checked, above = checked_limit(data, target, lambda bid: Decimal(simulation(bid)["cost_cny"]))
    result = simulation(ceiling)
    fixed = Decimal(simulation(Decimal(0))["cost_cny"])
    budget = target * data["exchange"] * (1 - data["margin"]/100)
    trace = result["roll_trace"]
    trace["价格依据"] = f"{origin} {target:f} {currency}/卷，汇率 {data['exchange']:f}"
    trace["每卷可用原料金额（进位前）"] = (
        f"{target:f} × {data['exchange']:f} × (1 − {data['margin']:f}%) − {_fmt(fixed)} = {_fmt(budget - fixed)} 元")
    trace["含损耗与计费"] = f"需求 {use:f} 码，计费 {billed:f} 码，订单 {qty} 卷"
    trace["到厂费用"] = f"本批另计 {carried:f} 元"
    details = dict(qty=qty, roll_trace=trace, breakdown=result["breakdown"], roll_labor_rows=labor,
                   budget=budget * qty, non_material=fixed * qty, material_budget=(budget - fixed) * qty)
    text = f"{origin} {target:f} {currency}/卷，{trace['口径']}。"
    if ceiling:
        rounded = (Decimal(result["cost_cny"]) / data["exchange"]).quantize(Decimal(".00000001"), rounding=ROUND_CEILING)
        details.update(max_price=ceiling, checked_quote=checked)
        text += f"原料采购上限 {ceiling:f} 元/码，正向复核 {checked:f} {currency}/卷。"
        trace["按上限正向复核"] = f"收款币种成本进位 {rounded:f}，含利售价进位 {checked:f} ≤ {target:f}"
        if offer and Decimal(offer["price"]) > ceiling:
            text += "现有原料报价超出上限。"
    else:
        text += "目标不足以支持最小正数原料单价，请复核费用或售价。"
        trace["零原料价试算"] = f"按零元核对固定费用，含利售价进位 {checked:f}，不构成采购价。"
    if above is not None:
        details["next_quote"] = above
        trace["高一档正向复核"] = f"{ceiling + Decimal('.000001'):f} 元/码 → {above:f} {currency}/卷，超过目标。"
    else:
        text += "已达供应商单价录入上限。"
    details["result"] = text + "仅供询价。"
    return details
