"""Comparable ribbon dimensions alongside the customer's original specification."""
from decimal import Decimal
import re
from unicodedata import normalize

from django import forms
from django.core.exceptions import ValidationError

from .trade_units import in_metres, roll_length


FABRICS = ("仿麻", "雪纱", "色丁", "丝绒", "金葱", "针织", "提花", "格子网", "塑胶", "其他")
FINISHES = ("拷边", "加铁丝边", "切边", "压边", "丝印", "数码印", "满版印", "定位印", "烫金", "植绒", "亮片", "贴合", "其他")
THEMES = ("圣诞", "万圣节", "秋季", "复活节", "情人节", "日常", "其他")


def attribute_fields():
    def options(label, values):
        return forms.ChoiceField(label=label, required=False, choices=[("", "未核实")]+[(v,v) for v in values])
    return dict(
        fabric=options("主要底布", FABRICS),
        theme=options("主题", THEMES),
        motif=forms.CharField(label="图案（如枫叶、条纹）", required=False, max_length=80),
        width_mm=forms.DecimalField(label="带宽（毫米）", min_value=Decimal("0.001"), max_digits=8,
                                    decimal_places=3, required=False),
        roll_size=forms.DecimalField(label="每卷长度", min_value=Decimal("0.000001"), max_digits=12,
                                     decimal_places=6, required=False),
        roll_unit=options("每卷长度单位", ("米","码")),
        finishes=forms.MultipleChoiceField(label="工艺（可多选）", choices=[(f,f) for f in FINISHES],
                                           widget=forms.CheckboxSelectMultiple, required=False),
    )


def explicit_width_mm(value):
    """Read a complete width with units, never digits embedded in a style or spec."""
    raw = normalize("NFKC", value or "").strip()
    match = re.fullmatch(r"(\d{1,7}(?:\.\d{1,6})?)\s*(mm|毫米|cm|厘米)", raw, re.I)
    if match:
        return Decimal(match[1]) * (10 if match[2].lower() in ("cm", "厘米") else 1)
    return None


def confirm_attributes(data):
    width, size, unit = (data.get(k) for k in ("width_mm", "roll_size", "roll_unit"))
    if bool(size) != bool(unit):
        raise ValidationError("请同时填写每卷长度和单位。只知道原始描述时，可将两项留空。")
    if width:
        raw = (data.get("width") or "").strip()
        stated = explicit_width_mm(raw)
        if stated is not None and stated != width:
            raise ValidationError("带宽与原规格不符，请核实毫米和厘米。")
        if not raw:
            data["width"] = f"{width:f}mm"
    if size:
        original = roll_length(data.get("length") or "")
        length = in_metres(size,unit)
        if original and length != in_metres(*original):
            raise ValidationError("每卷长度与原规格不符，请核实米和码。")
        if not data.get("length"):
            data["length"] = f"{size:f}{unit}/卷"
        data["length_metres"] = format(length, "f")
    if data.get("finishes"):
        data["finishes"] = list(dict.fromkeys(data["finishes"]))
