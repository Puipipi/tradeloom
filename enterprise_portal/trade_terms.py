"""Local reading aid for confirmed ribbon phrases. Never use it as approval to produce."""
from collections import defaultdict
from decimal import Decimal
import re
from unicodedata import normalize

from .trade_units import in_metres, roll_dimensions, roll_length


_NUMBER = r"[0-9]{1,6}(?:\.[0-9]{1,6})?"
_RIBBON = re.compile(
    rf"(ORGANZA|SATIN) WIRE EDGE RIBBON ({_NUMBER}) *(M|YD) ([A-Z]+(?: [A-Z]+){{0,4}}) */ *({_NUMBER}) *MM")
# The free-text shade can otherwise absorb "NO WIRE" or "WIDTH TBD".
# Match whole words so ordinary shades such as ORANGE keep working.
_SHADE_QUALIFIERS = frozenset((
    "NO NOT WITHOUT REMOVE EXCLUDE SKIP OR WIRE WIRED UNWIRED WIRELESS "
    "EXCEPT INSTEAD OMIT CHANGE REPLACE CANCEL CANCELLED CANCELED ONLY POSSIBLE IF UNLESS "
    "ALTERNATE ALTERNATIVE MIXED REVISED PLUS MINUS EITHER NOR NEITHER PROPOSED UNDECIDED "
    "APPROX APPROXIMATELY ABOUT AROUND MAYBE OPTIONAL PENDING TBD TBC CONFIRM CONFIRMED UNCONFIRMED "
    "WIDTH LENGTH MM CM M YD YDS INCH INCHES METRE METRES METER METERS YARD YARDS"
).split())
_COLOURS = {"WHT": "白色", "WHITE": "白色", "BLK": "黑色", "BLACK": "黑色", "RED": "红色",
            "BLUE": "蓝色", "GREEN": "绿色", "PINK": "粉色", "YELLOW": "黄色", "ORANGE": "橙色"}
_KEYBOARD = str.maketrans({**{c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}, "㎜": "mm"})


def normalized(text):
    return " ".join(normalize("NFKC", text).upper().split())


def _quantity_text(text):
    # NFKC would silently turn exponents, subscripts and circled values into ordinary digits.
    plain = " ".join(text.translate(_KEYBOARD).split())
    return plain.upper() if plain.isascii() else ""


def _read_description(text):
    match = _RIBBON.fullmatch(_quantity_text(text))
    if not match or not Decimal(match[2]) or not Decimal(match[5]):
        return None, None
    if not _SHADE_QUALIFIERS.isdisjoint(match[4].split()):
        return None, f"“{match[4]}”可能含有色名以外的要求。请核对原文中的工艺和尺寸，确认后手填做法。"
    fabric = "雪纱" if match[1] == "ORGANZA" else "色丁"
    length = "米" if match[3] == "M" else "码"
    return dict(fabric=fabric, shade=match[4], width=Decimal(match[5]), metres=in_metres(Decimal(match[2]), length),
                spec=f"{fabric}布拷边+加铁线边，带宽 {match[5]} 毫米，每卷 {match[2]} {length}"), None


def describe(text):
    return _read_description(text)[0]


def check_rows(rows):
    translations = defaultdict(set)
    readings = []
    for record in rows:
        fields = record["values"]
        reading, warning = _read_description(fields.get("request", ""))
        if warning:
            record["context"] += " · " + warning
        if not reading:
            continue
        raw, _, local = fields.get("color","").partition(" · ")
        if local:
            translations[reading["shade"]].add(local)
        readings.append((record, reading, raw, local))
    for record, reading, raw, local in readings:
        fields = record["values"]
        notes = []
        name = fields.get("name", "")
        width, length = roll_dimensions(name)
        if length:
            size = re.fullmatch(r"([0-9]{1,7}(?:\.[0-9]{1,6})?)(mm|cm|毫米|厘米)", width, re.I)
            if (not size or Decimal(size[1]) * (10 if width.lower().endswith(("cm","厘米")) else 1)
                    != reading["width"] or in_metres(*roll_length(length)) != reading["metres"]):
                notes.append("英文和中文尺寸不同，请先核实")
        if reading["fabric"] not in name:
            notes.append("中文底布与英文未能对应")
        shade = reading["shade"]
        labelled = re.sub(r"^\d+\s*", "", normalized(raw))
        if labelled and labelled != shade:
            notes.append(f"英文色名 {shade} 与色号栏 {labelled} 写法不同")
        if len(translations[shade]) > 1:
            notes.append(f"{shade} 对应多个中文色名，按本款色号对样")
        if not local:
            notes.append("请核对 " + shade + " 的实际色样")
        if notes:
            record["context"] += " · " + " · ".join(notes)
        record["context"] += " · 英文试译（待核对）" + reading["spec"]


def carton(packing):
    match = re.fullmatch(r"(ONE|[1-9][0-9]{0,5}) (PIECES?|PCS?|ROLLS?) PER CARTON\.?", _quantity_text(packing))
    if match:
        return (1 if match[1] == "ONE" else int(match[1])), ("卷" if match[2].startswith("ROLL") else "件")


def part_shade(part):
    match = re.fullmatch(r"[A-Z0-9][A-Z0-9._-]*[\\/]([A-Z]+)", _quantity_text(part))
    return _COLOURS.get(match[1]) if match else None


def draft(description, part, packing):
    initial = {"request": "\n".join(filter(None,(description,packing))), "customer_part": part}
    notes = []
    reading, warning = _read_description(description)
    code = re.split(r"[\\/]", normalized(part))[-1].strip()
    if reading:
        initial["spec"] = reading["spec"]
        notes.append("工艺是按现有词表试译的，请核对布料、边线和计量单位。")
        shade = reading["shade"]
        if code in _COLOURS and shade in _COLOURS and _COLOURS[code] != _COLOURS[shade]:
            notes.append("货号颜色与描述不一致，请向客户核实。")
        elif shade in _COLOURS:
            notes.append(f"{shade} 可译为{_COLOURS[shade]}，请对照色号和确认样填写。")
        else:
            notes.append(f"颜色 {shade} 无法只凭英文确认，请对样。")
    else:
        notes.append(warning or "未读到单一的雪纱或色丁铁线边规格，已保留原话，请手填做法。")
    if packing:
        match = carton(packing)
        if match:
            qty, unit = match
            notes.append(f"包装试译为每箱 {qty} {unit}，请核实一件是否就是一卷，再填写每箱件数。")
        else:
            notes.append("包装要求已保留，请人工核对箱规。")
    return initial, notes
