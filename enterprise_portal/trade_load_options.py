"""Read-only comparison of packing records. No default rates or route allowances."""
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext

from django import forms
from django.core.exceptions import ValidationError

from .trade_forms import CURRENCIES, ContainerCheck, number
from .trade_packing import carton_marks, carton_range_issue, container_check


# Hapag-Lloyd equipment examples (20' Standard, 40' Standard, 40' Standard High Cube).
# Published volume, max payload, internal and door dimensions. Never mix with overrides.
SPEC = ("capacity", "payload", "inside_length", "inside_width", "inside_height", "door_width", "door_height")
EXAMPLES = {
    "20GP": "33.2 28130 590 235.2 239.5 234 229.2",
    "40GP": "67.7 28750 1203.2 235.2 239.5 234 229.2",
    "40HQ": "76.3 28600 1203.2 235 270 234 259.7",
}


class Pricing(forms.Form):
    currency = forms.ChoiceField(label="本次试算统一报价币种", required=False,
                                 choices=[("", "未选币种")] + [(c, c) for c in CURRENCIES])


class FullLoad(ContainerCheck):
    freight_total = share_by = None
    rate = number("每柜报价", .000001, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("capacity", "payload"):
            self.fields[name].required = False

    def clean(self):
        data = super().clean()
        if any(data.get(k) for k in SPEC) and not (data.get("capacity") and data.get("payload")):
            raise forms.ValidationError("自填柜型请同时填写可用体积和载重，不用样柜补缺。")
        return data


class LooseLoad(forms.Form):
    rate = number("拼箱每计费吨报价（W/M）", .000001, required=False)
    factor = number("报价约定每计费吨折合公斤数", .000001, required=False)
    minimum = number("最低计费吨（明确无最低量填 0）", required=False)
    max_length = number("单件底面长边上限（厘米）", .01, required=False)
    max_width = number("单件底面短边上限（厘米）", .01, required=False)
    max_height = number("单件直立高度上限（厘米）", .01, required=False)
    max_gross = number("单件毛重上限（公斤）", .000001, required=False)
    max_volume = number("整票体积上限（立方米）", .000001, required=False)
    max_weight = number("整票毛重上限（公斤）", .000001, required=False)

    def clean(self):
        data = super().clean()
        sides = [data.get(k) for k in ("max_length", "max_width", "max_height")]
        if any(sides) and (not all(sides) or sides[0] < sides[1]):
            raise forms.ValidationError("请填齐单件长边、短边和高度上限，长边上限不能小于短边。")
        if any(data.get(k) is not None for k in ("rate", "minimum")) and (
                not data.get("factor") or data.get("minimum") is None):
            raise forms.ValidationError("请按拼箱报价填写折算公斤数与最低计费吨。")
        return data


def checked_cargo(state):
    """Both freight tools must use the same verified carton weights."""
    if issue := carton_range_issue(state["packs"]):
        raise ValidationError(issue)
    with localcontext() as ctx:
        ctx.prec = 64
        try:
            return _cargo(state)
        except (KeyError, TypeError, ValueError, ArithmeticError, ValidationError) as exc:
            raise ValidationError("装箱清单的尺寸、箱数或毛重不完整或不一致，请核对后重试。") from exc


def _cargo(state):
    packs = []
    maxima = (0, 0, 0, 0)
    boxes = volume = weight = 0
    for item, record in state["packs"].items():
        pack = record.details
        length, width, height, cbm, gross = (Decimal(pack[k]) for k in ("length", "width", "height", "cbm", "sum_gross"))
        count = int(pack["boxes"])
        marks = carton_marks(state["items"][item].details, pack)
        if pack.get("mark_rows") and pack["mark_rows"] != marks:
            raise ValidationError("箱唛与当前装箱数据不一致。")
        loads = [(int(row["last"]) - int(row["first"]) + 1, Decimal(row["gross"])) for row in marks]
        if (count <= 0 or not all(x.is_finite() and x > 0 for x in (length, width, height, cbm, gross)) or
                any(n <= 0 or kg <= 0 for n, kg in loads) or sum(n for n, kg in loads) != count or
                sum(n * kg for n, kg in loads) != gross or length * width * height * count / 1000000 != cbm):
            raise ValidationError("箱规与实箱合计不符，请核对装箱清单。")
        large, small = sorted((length, width), reverse=True)
        maxima = tuple(map(max, maxima, (large, small, height, max(kg for n, kg in loads))))
        boxes += count
        volume += cbm
        weight += gross
        packs.append(dict(pack, mark_rows=marks))
    return packs, dict(boxes=boxes, volume=volume, weight=weight, maxima=maxima)


def _fee(rate, units, blocked, divisor=1):
    if blocked or rate is None or units is None:
        return None
    amount = (rate * units / divisor).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return str(amount) if amount else "不足 0.01"


def _full(form, packs, partial):
    data = form.cleaned_data
    custom = bool(data["capacity"])
    spec = data if custom else dict(zip(SPEC, map(Decimal, EXAMPLES[form.prefix].split())))
    load = container_check(packs, spec)
    if load["warnings"]:
        load["minimum"] = None
    return dict(load, code=form.prefix, custom=custom, spec=spec, rate=data["rate"],
                fee=_fee(data["rate"], load["minimum"], partial))


def _loose(data, cargo, partial):
    warnings, missing = [], []
    long_edge, short_edge, height, gross = cargo["maxima"]
    if not data["max_length"]:
        missing.append("未核对单件尺寸")
    elif long_edge > data["max_length"] or short_edge > data["max_width"] or height > data["max_height"]:
        warnings.append("超过单件尺寸上限")
    for key, actual, label in (("max_gross", gross, "单件毛重"), ("max_volume", cargo["volume"], "整票体积"),
                               ("max_weight", cargo["weight"], "整票毛重")):
        if not data[key]:
            missing.append("未核对" + label)
        elif actual > data[key]:
            warnings.append("超过" + label + "上限")
    factor = data["factor"]
    units = fee = None
    if factor and data["minimum"] is not None:
        # Multiply before dividing so a repeating W/M ratio cannot change a half-cent tie.
        basis = max(cargo["volume"] * factor, cargo["weight"], data["minimum"] * factor)
        units = basis / factor
        fee = _fee(data["rate"], basis, partial or warnings, factor)
    return dict(code="LCL", warnings=warnings, missing=missing, rate=data["rate"], units=units, fee=fee,
                tiny=units is not None and units < Decimal(".000001"))


def load_options(state, revision, data=None, *, current=True):
    pricing = Pricing(data, prefix="load")
    full = [FullLoad(data, prefix=code) for code in EXAMPLES]
    loose = LooseLoad(data, prefix="LCL")
    result = dict(pricing=pricing, full=full, loose=loose)
    if data is None:
        return result
    if not current or data.get("revision") != str(revision):
        pricing.add_error(None, "本单已更新，请核对装箱清单后重新比较。")
        return result
    with localcontext() as ctx:
        ctx.prec = 64
        forms_to_check = (pricing, *full, loose)
        if any(len(data.getlist(field.html_name)) > 1 for form in forms_to_check for field in form):
            pricing.add_error(None, "请勿重复提交同一规格、报价或币种。")
            return result
        if not all([form.is_valid() for form in forms_to_check]):
            return result
        if not pricing.cleaned_data["currency"] and any(f.cleaned_data["rate"] for f in (*full, loose)):
            pricing.add_error("currency", "填写报价后请选择统一币种，请勿混用不同币种。")
            return result
        partial = bool(state["items"].keys() - state["packs"].keys())
        try:
            packs, cargo = checked_cargo(state)
            rows = [_full(form, packs, partial) for form in full]
            rows.append(_loose(loose.cleaned_data, cargo, partial))
        except ValidationError as exc:
            pricing.add_error(None, exc)
            return result
        except (KeyError, TypeError, ValueError, DecimalException):
            pricing.add_error(None, "装箱清单的尺寸、箱数或毛重不完整或不一致，请核对后重试。")
            return result
        result.update(cargo, rows=rows, currency=pricing.cleaned_data["currency"])
    return result
