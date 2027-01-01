"""Process fee hints are not price facts until confirmed by the owner."""
import re
from decimal import Decimal

from django.core.exceptions import ValidationError

from .trade_units import _FULLWIDTH


PROCESSES = ("定位印", "烫金", "植绒", "多色丝印", "丝印", "加铁丝边", "数码印", "拷边", "压边", "切边")
_ALIASES = {
    "加铁线边": "加铁丝边", "wire edge": "加铁丝边", "wired edge": "加铁丝边",
    "screen print": "丝印", "screen printing": "丝印", "silk screen printing": "丝印",
    "multi-color screen printing": "多色丝印", "multicolor screen printing": "多色丝印",
    "digital print": "数码印", "digital printing": "数码印", "flocking": "植绒",
    "hot foil stamping": "烫金", "foil stamping": "烫金", "placement print": "定位印",
}
_NAMES = "|".join(map(re.escape, (*PROCESSES, *_ALIASES)))
MARKUP = re.compile(r"(" + _NAMES + r")\s*\+\s*([0-9]{1,9}(?:\.[0-9]{1,6})?)(?![0-9.]|,[0-9])")
_NEGATIVE = re.compile(r"(?:不|未|无|非|免|仿|取消|去掉|不要|不需要|无需|没有|不含|不做|不用|不加|免做|"
                       r"\b(?:no|not|non|without|exclude|excluding|remove|skip)\b)[\s-]*$")
_COMBINED = re.compile(r"(?:" + _NAMES + r")\s*(?:[+&/、]|和|与|或|and|or)\s*$")
_NOT_AMOUNT = re.compile(r"\s*(?:[%‰]|e[-+]?[0-9]|[-–—~/至到×x+]\s*[0-9]|"
                         r"毫米|厘米|米|码|碼|公斤|克|卷|件|箱|(?:mm|cm|m|yds?|yards?|kg|pcs?|rolls?)(?![a-z]))")


def fee_hints(description):
    # Fold keyboard characters only. Compatibility folding changes 10² into 102.
    text = " ".join(description.translate(_FULLWIDTH).lower().split())
    hints = {}
    for match in MARKUP.finditer(text):
        name, amount = match.groups()
        before, after = text[:match.start()], text[match.end():]
        if name.isascii() and before and (before[-1].isalnum() or before[-1] == "_"):
            continue
        if _NEGATIVE.search(before) or _COMBINED.search(before):
            continue
        if after[:1].isnumeric() or _NOT_AMOUNT.match(after) or not Decimal(amount):
            continue
        hints[_ALIASES.get(name, name), amount] = None
    return list(hints)


def sheet_fees(val, result):
    if not result:
        return
    hints = [(n, val(n,2), name, amount) for n in range(4,513) if val(n,2)
             for name, amount in fee_hints(val(n,4))]
    if hints:
        result[0]["process_hints"] = hints


SLOTS = range(1, len(PROCESSES) + 1)
BASES = ("每件", "每采购单位", "整批", "已含或不另计")


def cost_processes(data, design, qty, use, unit):
    hints = {name for name, _ in fee_hints(design.get("name", ""))}
    seen = set()
    lines = []
    total = Decimal(0)
    for i in SLOTS:
        name = data.get(f"fee_name_{i}")
        rate = data.get(f"fee_price_{i}")
        basis = data.get(f"fee_basis_{i}")
        if not (name or basis) and rate is None:
            continue
        if not name or not basis:
            raise ValidationError(f"请补齐第 {i} 项工艺名称和计费方式。")
        if name in seen:
            raise ValidationError(f"{name} 重复，请合并核实后只计一次。")
        seen.add(name)
        if basis == "已含或不另计":
            if rate is not None:
                raise ValidationError(f"{name} 不另计，请清空加价金额。")
            lines.append(f"{name} 已含或不另计")
            continue
        if rate is None or rate <= 0:
            raise ValidationError(f"请填写{name}的加价金额，已含在原价时选不另计。")
        multiple, label = {"每件": (qty, "件"), "每采购单位": (use, unit), "整批": (1, "批")}[basis]
        subtotal = rate * multiple
        total += subtotal
        lines.append(f"{name} {rate:f} 元 × {multiple} {label} = {subtotal:f} 元")
    pending = sorted(hints - seen)
    if pending:
        raise ValidationError("品名中有待核实的加价：" + "、".join(pending) +
                              "。请在工艺加价里逐项核实，原价已含时选不另计。")
    if lines:
        data["fee_total"] = total
        data["fee_note"] = "，".join(lines)
    return total
