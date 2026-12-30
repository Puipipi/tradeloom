"""Explicit length and roll calculations for purchasing. No default weight or waste."""
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
import re

from django.core.exceptions import ValidationError


METRES_PER_YARD = Decimal("0.9144")


# Fold full-width keyboard input only. Compatibility normalization can turn 10² into 102.
_FULLWIDTH = str.maketrans({c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)})
_METRES = ("米", "公尺", "m", "mtr", "mtrs", "meter", "meters", "metre", "metres")
_YARDS = ("码", "碼", "yd", "yds", "yard", "yards")
_SIZE = r"([0-9]{1,7}(?:\.[0-9]{1,6})?)"
# Case-insensitive matching must accept only the listed aliases, not Unicode lookalikes.
_LENGTH_UNIT = "(?a:(" + "|".join(_METRES + _YARDS) + "))"
_PER_ROLL = r"(?:/\s*(?:卷|roll)|一卷|每卷|\bper\s+roll)"
_ROLL = _SIZE + r"\s*" + _LENGTH_UNIT + r"\s*"


def roll_length(value):
    match = re.fullmatch(_ROLL + _PER_ROLL + "?", value.translate(_FULLWIDTH).strip(), re.I)
    if not match or Decimal(match[1]) <= 0:
        return None
    return Decimal(match[1]), "米" if match[2].lower() in _METRES else "码"


def roll_dimensions(label):
    """Only accept an unambiguous width × length per roll in the item name."""
    label = label.translate(_FULLWIDTH)
    pattern = (r"(?:^|[;,。\n])\s*" + _SIZE + r"\s*(mm|cm|毫米|厘米)\s*[x×*]\s*" +
               _ROLL + _PER_ROLL + r"\s*$")
    match = re.search(pattern, label, re.I)
    if not match:
        return "", ""
    prefix = label[:match.start()].rstrip()
    # A comma inside a number must not turn 1,250 mm into 250 mm.
    if label[match.start()] == "," and prefix[-1:].isdigit():
        return "", ""
    if re.search(_PER_ROLL + r"|[0-9]\s*" + _LENGTH_UNIT + r"(?![a-z])", prefix, re.I):
        return "", ""
    if not Decimal(match[1]) or not Decimal(match[3]):
        return "", ""
    return match[1]+match[2], match[3]+match[4]+"/卷"


def in_metres(quantity, unit):
    return quantity * {"米": Decimal(1), "码": METRES_PER_YARD}[unit]


def split_rolls(length, metres_per_roll):
    full, remainder = divmod(length, metres_per_roll)
    return int(full), remainder


def purchase_unit(value):
    """Identify known units without changing the supplier's original text."""
    name = value.translate(_FULLWIDTH).strip().lower()
    if name in _YARDS:
        return "码"
    if name in _METRES:
        return "米"
    if name in ("公斤", "千克", "kg", "kgs", "kilogram", "kilograms"):
        return "公斤"
    if name in ("卷", "roll", "rolls"):
        return "卷"
    return value


def _comparison_dimensions(row):
    """Recheck stored measurements without turning missing or invalid data into a ratio."""
    fields = ("yards_per_kg", "width_mm", "gsm", "roll_metres")
    values = {}
    try:
        for key in fields:
            raw = row.get(key)
            if raw in (None, ""):
                continue
            value = Decimal(str(raw))
            if not value.is_finite() or value <= 0:
                return None
            values[key] = value
        # Apply the same exclusive choice of measurement basis as on entry.
        if _yard_ratio({"unit": row["unit"], **values}) is None:
            return None
    except (DecimalException, ValidationError):
        return None
    return tuple(values.get(key) for key in fields)


def offer_comparison_issue(basis, offer):
    """Equal counts do not imply equal lengths. Compare evidence before scoring."""
    unit = purchase_unit(basis["unit"])
    if purchase_unit(offer["unit"]) != unit or Decimal(basis["need"]) != Decimal(offer["need"]):
        return "单位或需求量不同"
    if unit in ("卷", "公斤"):
        first, second = (_comparison_dimensions(row) for row in (basis, offer))
        if first is None or second is None:
            return "请补充每卷米数后再比价" if unit == "卷" else "请补充每公斤码数或带宽与克重后再比价"
        if first != second:
            return "每卷米数不同，请按同一卷长询价" if unit == "卷" else "每公斤码数、带宽与克重或换算依据不同"
    return ""


def _yard_ratio(data):
    """Keep numerator and denominator exact until the final unit price division."""
    unit = purchase_unit(data["unit"])
    weight = unit == "公斤"
    roll = unit == "卷"
    measured, width, gsm, length = (data.get(k) for k in ("yards_per_kg", "width_mm", "gsm", "roll_metres"))
    if not weight and any((measured, width, gsm)):
        raise ValidationError("只有按公斤采购时才填写实测每公斤码数或带宽与克重。")
    if not roll and length:
        raise ValidationError("只有按卷采购时才填写每卷米数。")
    if weight:
        if measured and (width or gsm):
            raise ValidationError("每公斤码数与带宽、克重两种依据请只选一种。")
        if bool(width) != bool(gsm):
            raise ValidationError("按面料换算时请同时填写带宽和克重。")
        if measured:
            return measured, Decimal(1)
        if width and gsm:
            return Decimal(1000000), width * gsm * METRES_PER_YARD
    if roll and length:
        return length, METRES_PER_YARD
    if unit in _YARDS:
        return Decimal(1), Decimal(1)
    if unit in _METRES:
        return Decimal(1), METRES_PER_YARD
    return None


def offer_billable(offer):
    """Use only this offer's explicit pack rule. Keep consumption and sales units separate."""
    from .trade_forms import SECTIONS

    fields = SECTIONS["offer"][1]
    try:
        need = fields["need"].clean(offer.get("need"))
        pack = fields["billing_pack"].clean(offer.get("billing_pack"))
        billed = need
        if pack is not None:
            with localcontext() as ctx:
                ctx.prec = 64
                whole, tail = divmod(need, pack)
                billed = (whole + bool(tail)) * pack
        saved = Decimal(str(offer["billed_quantity"])) if "billed_quantity" in offer else billed
    except (ValidationError, DecimalException) as exc:
        raise ValidationError("请核对原供应商报价的整包计费依据与计费量。") from exc
    if not saved.is_finite() or saved != billed:
        raise ValidationError("计费量与原报价的包装依据不符，请重新核对。")
    return billed


def minimum_issue(offer):
    """Recheck stored purchase terms in the supplier's unit, independent of sales packs."""
    from .trade_forms import SECTIONS

    fields = SECTIONS["offer"][1]
    checked = {}
    for key, label in (("unit", "采购单位"), ("need", "询价量"), ("moq", "起订量"), ("extra", "补价"),
                       ("price", "供应商单价")):
        try:
            checked[key] = fields[key].clean(offer.get(key))
        except ValidationError:
            return f"请核对原供应商报价的{label}。"
    try:
        offer_billable(offer)
    except ValidationError as exc:
        return exc.messages[0]
    if checked["need"] < checked["moq"] and checked["extra"] is None:
        return "低于起订量，请先取得补价确认。确认免补价时请填 0。"
    return ""


def arrival_issue(offer):
    """A blank excluded fee is unknown, while an explicit zero confirms no charge."""
    basis = offer.get("tax")
    if not basis or basis == "待确认":
        return "请先确认税费及运费口径。"
    missing = []
    if basis.startswith("不含税") and offer.get("charge_tax") in (None, ""):
        missing.append("另付税费")
    if basis.endswith("不含运") and offer.get("inbound") in (None, ""):
        missing.append("到厂运费")
    if missing:
        return "请补填" + "、".join(missing) + "。请在供应商报价中按整批金额重新登记，确实没有请填 0。"
    return ""


def compare_yard_price(data):
    """Keep the original offer; do not add these optional costs to an order twice."""
    with localcontext() as ctx:
        ctx.prec = 64
        ratio = _yard_ratio(data)
        tax, inbound = data.get("charge_tax"), data.get("inbound")
        basis = data["tax"]
        if (basis.startswith("含税") and tax) or (basis.endswith("含运") and not basis.endswith("不含运") and inbound):
            raise ValidationError("原单价已含税费或运费，请勿重复添加。")
        if not ratio:
            return {"comparison": "缺少长度换算依据，未折算每码价"}
        if arrival_issue(data):
            return {"comparison": "税费或到厂运费待核对，暂不可比"}
        if data["need"] < data["moq"] and data["extra"] is None:
            return {"comparison": "补价待确认，暂不可比"}
        billed = offer_billable(data)
        total = billed * data["price"] + (data["extra"] or 0) + (tax or 0) + (inbound or 0)
        numerator, denominator = ratio
        scaled = data["need"] * numerator
        yards = scaled / denominator
        rate = (total * denominator / scaled).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        label = format(rate.normalize(), "f") if rate else "低于 0.000001"
        basis_label = "按实际需求分摊，" if billed != data["need"] else ""
        return {"comparison": f"{basis_label}含税到厂 {label} 元/码", "landed_total": total,
                "yard_price": rate, "yard_quantity": format(yards.normalize(), "f")}
