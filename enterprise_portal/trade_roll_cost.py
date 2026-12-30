"""Opt-in 20GP quotation basis. A theoretical container is not a load authorization."""
from decimal import Decimal, DecimalException, localcontext

from django import forms

from .trade_units import offer_billable, purchase_unit

MODES = {"exw": "出厂价（不计出口杂费）", "declared": "FOB · 按申报总额", "lines": "FOB · 按六项合计"}
FEES = {"fob_forwarder": ("货代", 2500), "fob_truck": ("拖车", 850), "fob_weigh": ("过磅", 27),
        "fob_customs": ("报关", 500), "fob_load": ("装柜", 400), "fob_bank": ("银行扣款", 400)}
ROLL_KEYS = {"roll_reverse", "roll_basis", "roll_labor", "disc_count", "box_cbm", "month_rent", "fob_total", *FEES}
LABELS = {"usage": "每卷净用量（码）", "disc": "圆片单价（元/片）", "tube": "每卷一支纸管（元）",
          "carton": "纸箱单价（元/箱）", "bag": "每卷胶袋、条码贴纸和封箱胶合计（元）",
          "other": "另计人工（元/卷，无则填 0）"}
DEFAULTS = {"loss": 3, "disc": "0.30", "tube": "0.12", "bag": "0.03", "margin": 15, "other": 0}


def fields():
    from .trade_forms import count, number

    return {
        "roll_basis": forms.ChoiceField(label="本次每件按一卷报价", choices=[("", "请选择"), *MODES.items()]),
        "disc_count": count("每卷圆片数", 0, initial=2),
        "roll_labor": forms.ChoiceField(label="各工序人工依据", choices=[
            ("measured", "按实测工时"), ("actual", "按登记的实际计件价")]),
        "box_cbm": number("单箱外体积（CBM，长宽高厘米相乘 ÷ 1000000）", "0.000001", max_value=24),
        "month_rent": number("每月房租水电（元）", initial=2200),
        "fob_total": number("单柜申报总额（元）", initial=4700),
        **{key: number(f"单柜{label}（元）", initial=amount) for key, (label, amount) in FEES.items()},
    }


class RollForm(forms.Form):
    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in self.fields):
            raise forms.ValidationError("每个核算字段只填一次。")
        if any(self.data.get(k) not in (None, "") for k in ("rent", "freight", "customs")):
            raise forms.ValidationError("整柜报价不能再叠加手工分摊金额。")
        if self.is_roll_reverse:
            if data.get("source") != "反推估价":
                raise forms.ValidationError("按卷反推只能保存为反推估价。")
            return data
        if any(self.data.get(k) not in (None, "") for k in ("reverse_unit", "reverse_extra", "target")):
            raise forms.ValidationError("请清空反推专用字段或切换到常规测算。")
        if data.get("source") != "供应商实报":
            raise forms.ValidationError("整柜报价需要供应商实报。反推请切换到常规测算。")
        return data


def configure(form):
    form.is_roll = True
    for name in ("rent", "freight", "customs"):
        form.fields.pop(name)
    form.fields.update(fields())
    form.order_fields(["item", "offer", "roll_basis", "usage", "loss", "disc_count", "disc", "tube",
                       "bag", "carton", "roll_labor", "other", "box_cbm", "month_rent", "fob_total", *FEES])
    for name, label in LABELS.items():
        form.fields[name].label = label
    for name, value in DEFAULTS.items():
        form.fields[name].initial = value
    form.is_roll_reverse = "roll_reverse" in (form.data if form.is_bound else form.initial)
    if form.is_roll_reverse:
        form.fields["roll_reverse"] = forms.ChoiceField(label="整卷价格依据", choices=[
            ("", "请选择"), ("whole", "供应商整卷成品报价"), ("history", "历史整卷成交价")])
        form.fields["old"].label = "历史成交单价（收款币种/卷，仅历史价反推时填）"
        form.fields["target"].label = "供应商整卷成品价（收款币种/卷，仅成品价反推时填）"
        form.fields["offer"].label = "原料按码实报（可选，采用其计费量与补价）"
        form.fields["source"].choices = [("反推估价", "反推估价")]
        form.order_fields(["item", "roll_reverse", "old", "offer"])
    else:
        form.fields["source"].choices = [("供应商实报", "供应商实报")]


def labor_rows(labor, method):
    key = "actual" if method == "actual" else "unit_cost"
    rows = []
    for row in labor.values():
        amount = row.details.get(key)
        if amount in ("", None):
            raise forms.ValidationError("每道工序都要有实际计件价，请补录或选择按实测工时。")
        rows.append({"step": row.pk, "process": row.details["process"], "amount": str(amount)})
    return rows


def _fmt(value):
    text = format(value, ".10f").rstrip("0").rstrip(".")
    return text if text != "0" or not value else format(value, "f")


def compute(data, offer, per_box, labor, qty, carried, process_fees):
    if purchase_unit(offer["unit"]) != "码":
        raise forms.ValidationError("整柜公式只接受按码实报，请先核对采购单位。")
    with localcontext() as ctx:
        ctx.prec = 60
        mode = data["roll_basis"]
        pack = int(per_box)
        volume = data["box_cbm"]
        boxes = Decimal(24) / volume
        rolls = boxes * pack
        # Allocate by the reciprocal to avoid rounding a fractional box before multiplication.
        share = volume / (24 * pack)
        total = data["fob_total"]
        lines = sum(data[k] for k in FEES)
        selected = {"exw": Decimal(0), "declared": total, "lines": lines}[mode]
        rent = data["month_rent"] / 2 * share
        export = selected * share
        unit = Decimal(offer["price"])
        billed = offer_billable(offer)
        raw = unit * data["usage"] * (1 + data["loss"]/100)
        adjustment = unit*billed/qty - raw
        tube, bag = data["tube"], data["bag"]
        discs = data["disc_count"] * data["disc"]
        carton = data["carton"] / pack
        wages = sum(Decimal(r["amount"]) for r in labor)
        extra = Decimal(offer.get("extra") or 0)
        parts = {"原料带子": raw, "询价进位与整包差额": adjustment, "圆片": discs, "纸管": tube,
                 "纸箱": carton, "胶袋、条码与封箱胶": bag, "工序人工": wages, "另计人工": data["other"],
                 "房租水电": rent, "出口杂费": export, "供应商补价及其他": extra/qty,
                 "另计到厂税运": carried/qty, "工艺加价": process_fees/qty}
        if not labor or any(not x.is_finite() or x < 0 for x in parts.values()):
            raise forms.ValidationError("请核对原报价、人工和分摊依据。")
        cost = sum(parts.values())
        price = cost / (1 - data["margin"]/100)
        fx = price / data["exchange"]
        full_boxes = int(Decimal(24) // volume)
        trace = {
            "口径": MODES[mode],
            "原料（元/卷）": f"{unit:f} × {data['usage']:f} × (1 + {data['loss']:f}%) = {_fmt(raw)}；整批计费 {billed:f} 码",
            "包装（元/卷）": f"{data['disc_count']} × {data['disc']:f} + 1 × {tube:f} + {data['carton']:f} ÷ {pack} + {bag:f}",
            "工序依据": ("实测工时" if data["roll_labor"] == "measured" else "实际计件价") + " · " +
                        " + ".join(f"#{r['step']} {r['process']} {_fmt(Decimal(r['amount']))}" for r in labor),
            "20GP 报价卷数": f"24 ÷ {volume:f} × {pack} = {_fmt(rolls)} 卷（{_fmt(boxes)} 箱）",
            "体积整箱参考": f"{full_boxes} 箱 · {full_boxes * pack} 卷；未考虑摆放、限重或柜门，不代表可实际装入。",
            "房租水电（元/卷）": f"{data['month_rent']:f} ÷ 2 ÷ {_fmt(rolls)} = {_fmt(rent)}",
            "单柜六项（元）": " + ".join(f"{label} {_fmt(data[k])}" for k, (label, _) in FEES.items()) + f" = {_fmt(lines)}",
            "总额与明细（元）": f"申报 {_fmt(total)} − 六项 {_fmt(lines)} = {_fmt(total-lines)}；不另补差额。",
            "出口杂费（元/卷）": f"{_fmt(selected)} ÷ {_fmt(rolls)} = {_fmt(export)}",
            "含利价（元/卷）": f"{_fmt(cost)} ÷ (1 − {data['margin']:f}%) = {_fmt(price)}",
            "折收款币种（未进位）": f"{_fmt(price)} ÷ {data['exchange']:f} = {_fmt(fx)}",
        }
        # Price trials can vary the listed delivery and declaration lines, never bank deductions.
        freight = (lines - data["fob_bank"] - data["fob_customs"]) * share if mode == "lines" else Decimal(0)
        customs = data["fob_customs"] * share if mode == "lines" else Decimal(0)
        return dict(cost_cny=format(cost, "f"), roll_trace=trace,
                    breakdown={k: _fmt(v) for k, v in parts.items()},
                    rent=str(rent*qty), freight=str(freight*qty), customs=str(customs*qty),
                    fob_selected=str(selected), fob_sum=str(lines), fob_gap=str(total-lines),
                    roll_capacity=str(rolls), roll_labor_rows=labor)


def check_saved(details, offer, design, carried):
    """Rebuild the saved allocation from the referenced product and immutable labor snapshot."""
    from .trade_forms import SECTIONS
    from .trade_process_fees import cost_processes

    try:
        inputs = {k: field.clean(details[k]) for k, field in fields().items()}
        for k in (*LABELS, "loss", "margin", "exchange"):
            inputs[k] = SECTIONS["cost"][1][k].clean(details[k])
        qty = int(design["qty"])
        fees_input = dict(details)
        for k, field in SECTIONS["cost"][1].items():
            if k.startswith("fee_price_"):
                fees_input[k] = field.clean(details.get(k))
        fees = cost_processes(fees_input, design, qty, Decimal(offer["need"]), offer["unit"])
        result = compute(inputs, offer, design["per_box"], details["roll_labor_rows"], qty, carried, fees)
        if any(details.get(key) != value for key, value in result.items()):
            raise ValueError
    except (KeyError, TypeError, ValueError, DecimalException, forms.ValidationError):
        raise forms.ValidationError("整柜测算与原始依据不一致，请重新核算。") from None
