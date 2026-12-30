"""One explicitly reviewed PO line, kept separate from workbook or manual entries."""
import re

from django.core import signing
from django.core.exceptions import ValidationError

from .trade_terms import _COLOURS, carton, describe, draft, part_shade

SALT = "trade.design.terms.v1"
LABELS = {"description": 0, "item description": 0, "customer part": 1, "customer part number": 1,
          "part code": 1, "style": 1, "packing": 2, "packaging": 2}
FIELDS = ("description", "part_code", "packing")
SUGGESTIONS = {"request": "客户原话", "customer_part": "客户货号", "spec": "做法",
               "color": "色号", "per_box": "每箱件数"}


def split_block(values):
    """Read a single fully labelled block. Never discard a second line or choose between styles."""
    text, part, packing = values
    if ":" not in text and "：" not in text:
        if not packing and carton(text):
            return ["", part, text]
        if not part and len(text) <= 180 and part_shade(text):
            return ["", text, packing]
        return values
    result = ["", part, packing]
    for line in text.splitlines():
        if not line.strip():
            continue
        row = re.fullmatch(r"\s*([A-Za-z ]+?)\s*[:：]\s*(.+)", line)
        key = LABELS.get(row[1].strip().lower()) if row else None
        if key is None or result[key] or not row[2].strip():
            return None
        result[key] = row[2].strip()
    return result if result[0] and len(result[1]) <= 180 and len(result[2]) <= 360 else None


def preview(request, order, ctx):
    post = request.POST
    values = ctx["term_source"] = [post.get(k, "").strip() for k in FIELDS]
    flags = ("piece_is_roll", "shade_checked")
    if post.get("revision") != str(order.revision):
        ctx["term_notes"] = ["本单已更新，请核对后重新试译。"]
        return {}
    if (not any(values) or any(len(v) > size for v, size in zip(values, (800, 180, 360))) or
            any(len(post.getlist(k)) > 1 for k in (*FIELDS, *flags)) or
            any(post.get(k, "") not in ("", "yes") for k in flags) or
            any(ord(c) < 32 and c not in "\r\n\t" for value in values for c in value)):
        ctx["term_notes"] = ["请只填一款英文要求，核对各栏长度、内容和选项。"]
        return {}
    split = split_block(values)
    if split is None:
        ctx["term_notes"] = ["检测到重复、未识别或不完整的字段。请拆分为单一款式并逐项核对原文。"]
        return {}
    description, part, packing = split
    initial, notes = draft(description, part, packing)
    initial["request"] = "\n".join(filter(None, (values[0], values[2])))
    reading = describe(description)
    shade = _COLOURS.get(reading["shade"]) if reading else None
    code = part_shade(part)
    if code:
        notes.append(f"货号 {part} 的颜色后缀可译为{code}。货号数字不用于推断带宽。")
    elif part:
        notes.append("客户货号的颜色后缀未能唯一对应，请手工核对色样。")
    if shade and (not part or code == shade) and post.get("shade_checked") == "yes":
        initial["color"] = shade
    pack = carton(packing)
    if pack:
        count, unit = pack
        if post.get("piece_is_roll") == "yes" and reading:
            notes.append(f"按本次确认的一件一卷，{count}卷一箱。请在下方核对每箱件数。")
            initial["per_box"] = count
        elif unit == "件":
            notes.append(f"若核实每件就是一卷，则为{count}卷一箱。未核实不带入箱规。")
    ctx["term_notes"] = notes
    ctx["term_token"] = signing.dumps(dict(order=str(order.pk), actor=str(request.user.pk), revision=order.revision,
        original=dict(zip(FIELDS, values)), suggested=initial, notes=notes,
        checked=[key for key in flags if post.get(key) == "yes"]), salt=SALT)
    return initial


def review(request, order, data):
    post = request.POST
    if (post.getlist("term_reviewed") != ["yes"] or len(post.getlist("term_token")) != 1 or
            any(len(post.getlist(k)) > 1 for k in SUGGESTIONS)):
        raise ValidationError("请逐项核对客户原话、样板、工厂做法和装箱单位后确认。")
    if len(post["term_token"]) > 32000:
        raise ValidationError("试译凭据失效，请重新试译。")
    try:
        proof = signing.loads(post["term_token"], salt=SALT)
    except signing.BadSignature:
        raise ValidationError("试译凭据失效，请重新试译。") from None
    if (proof["order"], proof["actor"], proof["revision"]) != (str(order.pk), str(request.user.pk), order.revision):
        raise ValidationError("订单、经手人或版本已变化，请重新试译。")
    proof["changes"] = [{"name": SUGGESTIONS[key], "before": str(old), "after": str(data.get(key, ""))}
                        for key, old in proof["suggested"].items()
                        if str(old).replace("\r\n", "\n") != str(data.get(key, "")).replace("\r\n", "\n")]
    proof["reviewed"] = True
    return proof
