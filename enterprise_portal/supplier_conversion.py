"""Owner-entered conversion evidence. Prices and quantities scale in opposite directions."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
import unicodedata

from django import forms
from django.utils import timezone

from .owner_quotes import OwnerQuoteError
from .trade_units import METRES_PER_YARD

YIELD_FIELDS = {"yards_per_kg", "yield_width_mm", "yield_date", "yield_source", "yield_confirmed"}
PACK_FIELDS = {"rolls_per_box", "boxes_20gp", "boxes_40hq", "packing_date", "packing_source", "packing_confirmed"}
LENGTH = {"yd": "码", "m": "米", "kg": "公斤"}
PACK = {"roll": "卷", "box": "箱", "20GP": "20GP", "40HQ": "40HQ"}
UNITS = [*LENGTH.items(), *PACK.items()]
NUMBER = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,8})?")


def _positive(raw, label):
    if not isinstance(raw, str) or not NUMBER.fullmatch(raw.strip()) or Decimal(raw.strip()) <= 0:
        raise OwnerQuoteError(f"请填写正数{label}，最多 8 位小数。")
    return Decimal(raw.strip())


def _proof(data, key):
    stamp = data.get(key + "_date", "")
    source = data.get(key + "_source", "")
    if data.get(key + "_confirmed") != "yes":
        raise OwnerQuoteError("请明确确认换算依据适用于本款规格。")
    if not isinstance(source, str) or not 0 < len(source.strip()) <= 200 or any(ord(c) < 32 for c in source):
        raise OwnerQuoteError("请填写单行换算来源或实测记录编号。")
    try:
        day = date.fromisoformat(stamp)
        if day > timezone.localdate() or day.isoformat() != stamp:
            raise ValueError
    except (ValueError, TypeError):
        raise OwnerQuoteError("请输入有效的换算依据日期，不能晚于今天。") from None
    return {key + "_confirmed": "yes", key + "_date": stamp, key + "_source": source.strip()}


def yield_proof(req, data):
    proof = _proof(data, "yield")
    rate = _positive(data.get("yards_per_kg"), "每公斤码数")
    width = _positive(data.get("yield_width_mm"), "带宽（毫米）")
    for label in ("specification", "item_label"):
        text = unicodedata.normalize("NFKC", req.get(label, "")).lower()
        for digits, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*(mm|毫米|cm|厘米)", text):
            if Decimal(digits) * (10 if unit in ("cm", "厘米") else 1) != width:
                raise OwnerQuoteError("带宽与当前商品或已确认规格不一致，请按单一带宽分别登记。")
    return dict(proof, yards_per_kg=format(rate, "f"), yield_width_mm=format(width, "f"),
                yield_specification=req["specification"], yield_item=req["item_label"])


def scales(source, target, req, terms):
    """Return metres per unit. Keep ratios as pairs until after pricing and MOQ checks."""
    if source == target:
        return Decimal(1), Decimal(1)
    metres = {"m": Decimal(1), "yd": METRES_PER_YARD}
    if "kg" in (source, target):
        proof = yield_proof(req, terms)
        if any(terms.get(k) != v for k, v in proof.items()) or terms.get("specification") != req["specification"]:
            raise OwnerQuoteError("实测码数与本款规格或来源不一致。")
        metres["kg"] = Decimal(proof["yards_per_kg"]) * METRES_PER_YARD
    if source not in metres or target not in metres:
        raise OwnerQuoteError("件数与长度之间缺少换算依据。")
    return metres[source], metres[target]


def _display(value):
    text = format(value, ".12f").rstrip("0").rstrip(".")
    return text if text != "0" or not value else format(value, "f")


def direct_preview(req, terms):
    """Physical equivalents of the bare supplier price. No tax, fee or margin assumptions."""
    source, target = terms["unit"], req["quote_unit"]
    with localcontext() as ctx:
        ctx.prec = 90
        a, b = scales(source, target, req, terms)
        price = _positive(terms.get("unit_price"), "供应商单价") * b / a
        return {"price": _display(price), "approx": format(price.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f"),
                "unit": target, "quantities": [(v, _display(Decimal(v)*b/a)) for v in terms["applies_to"]]}


class ConversionForm(forms.Form):
    from_unit = forms.ChoiceField(label="原单位", choices=UNITS)
    to_unit = forms.ChoiceField(label="目标单位", choices=UNITS, initial="m")
    amount = forms.CharField(label="原数量", max_length=21)
    price = forms.CharField(label="原单位单价（原币）", max_length=21)
    yard_factor = forms.CharField(label="仅米码试算 · 每米码数，留空用实际长度", required=False, max_length=10)
    yards_per_kg = forms.CharField(label="每公斤实测码数", required=False, max_length=21)
    yield_width_mm = forms.CharField(label="对应带宽（毫米）", required=False, max_length=21)
    yield_source = forms.CharField(label="码数依据", required=False, max_length=200)
    yield_date = forms.CharField(label="码数核实日", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    yield_confirmed = forms.ChoiceField(label="重量换算", required=False,
                                       choices=[("", "不使用"), ("yes", "已核实本款带宽和码数")])
    rolls_per_box = forms.IntegerField(label="每箱卷数", min_value=1, max_value=99999999, required=False)
    boxes_20gp = forms.IntegerField(label="20GP 每柜确认箱数", min_value=1, max_value=99999999, required=False)
    boxes_40hq = forms.IntegerField(label="40HQ 每柜确认箱数", min_value=1, max_value=99999999, required=False)
    packing_source = forms.CharField(label="装箱、装柜依据", required=False, max_length=200)
    packing_date = forms.CharField(label="包装核实日", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    packing_confirmed = forms.ChoiceField(label="包装换算", required=False,
                                         choices=[("", "不使用"), ("yes", "已核对本款整箱包装及所选柜型容量")])

    def __init__(self, req, *args, **kwargs):
        super().__init__(*args, auto_id="conversion_%s", **kwargs)
        self.req = req

    def clean(self):
        data = super().clean()
        if not self.errors:
            try:
                with localcontext() as ctx:
                    ctx.prec = 90
                    self.result = self.compute(data)
            except OwnerQuoteError as exc:
                raise forms.ValidationError(str(exc)) from None
        return data

    def compute(self, data):
        from .owner_supplier_quotes import _yard_budget
        source, target = data["from_unit"], data["to_unit"]
        amount = _positive(data["amount"], "原数量")
        price = _positive(data["price"], "原单价")
        pair = {source, target}
        if len(pair) != 2 or not (pair <= PACK.keys() or pair <= LENGTH.keys()):
            raise OwnerQuoteError("请选择不同单位。重量和长度不能直接换算成包装数量。")
        if "kg" not in pair and any(data[k] for k in YIELD_FIELDS):
            raise OwnerQuoteError("本次不涉及公斤，请清空重量依据。")
        if pair <= LENGTH.keys() and any(data[k] for k in PACK_FIELDS):
            raise OwnerQuoteError("本次不涉及包装，请清空装箱、装柜依据。")
        if data["yard_factor"] and pair != {"m", "yd"}:
            raise OwnerQuoteError("码/米系数仅适用于米和码互转。")
        if pair <= PACK.keys():
            _proof(data, "packing")
            factors = {"roll": Decimal(1)}
            if not data["rolls_per_box"] or amount != amount.to_integral_value():
                raise OwnerQuoteError("请填写每箱卷数并使用整数原包装数量。")
            factors["box"] = Decimal(data["rolls_per_box"])
            basis = f"每箱 {factors['box']} 卷"
            for code in ("20GP", "40HQ"):
                boxes = data["boxes_" + code.lower()]
                if code in pair and not boxes:
                    raise OwnerQuoteError(f"请填写 {code} 已核实的每柜箱数。")
                if code in pair:
                    factors[code] = factors["box"] * boxes
                    basis += f"，{code} 每柜 {boxes} 箱"
            a, b = factors[source], factors[target]
        elif "kg" in pair:
            proof = yield_proof(self.req, data)
            a, b = scales(source, target, self.req, dict(proof, specification=self.req["specification"]))
            basis = f"{proof['yield_width_mm']} mm · {proof['yards_per_kg']} 码/公斤"
        elif data["yard_factor"]:
            table = data["yard_factor"] == "1.0936"
            factor = Decimal("1.0936") if table else _yard_budget(data["yard_factor"])
            basis = ("表内近似" if table else "安全余量") + f" · {factor} 码/米（仅估算）"
            a, b = (factor, Decimal(1)) if source == "m" else (Decimal(1), factor)
        else:
            a, b = scales(source, target, self.req, {})
            basis = "实际长度 · 1 码 = 0.9144 米"
        return dict(basis=basis, amount=_display(amount*a/b), price=_display(price*b/a), target=target,
                    total=_display(amount*price), ratio=f"{a:f} ÷ {b:f}", packaging=source in PACK)
