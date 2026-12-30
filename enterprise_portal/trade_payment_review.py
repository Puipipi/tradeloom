"""An explicit human hold is separate from geographic screening prompts."""
import re
from datetime import date
from unicodedata import normalize

from django.core.exceptions import ValidationError
from django.utils import timezone


PARTIES = ("buyer_name", "buyer_country", "paying_bank", "paying_country", "receiving_bank", "receiving_country")


def watch_fields(order, review):
    # One interview example only. Never use absence of a match as clearance.
    fields = [("目的市场", getattr(order, "market", "")), ("买方所在地", review.get("buyer_country")),
              ("付款行所在地", review.get("paying_country")), ("收款行所在地", review.get("receiving_country"))]
    return [label for label, value in fields
            if re.search(r"俄罗斯|俄联邦|(?<![a-z])(?:ru|rus|russia|russian federation)(?![a-z])|росси[яий]",
                         normalize("NFKC", value or "").casefold())]


def _documented(data):
    return all(isinstance(data.get(k), str) and data[k].strip()
               for k in (*PARTIES, "source_version", "bank_note"))


def save_review(data, snapshot):
    if snapshot["released"]:
        raise ValidationError("已登记放单，不能倒填放单前复核记录。")
    if data["checked_on"] and data["checked_on"] > timezone.localdate():
        raise ValidationError("核对日期不能晚于今天。")
    if data["decision"] == "已人工复核":
        if not data["checked_on"] or not _documented(data):
            raise ValidationError("请补齐买方、双方银行及所在地、核对日期、名单版本和银行复核依据。")
        if not data["confirmed_review"]:
            raise ValidationError("请核对主体、所有权关系和银行意见后再确认。")
    data["result"] = "待查，暂停放单" if data["decision"] == "暂缓放单" else "已记录人工复核，仍需核对其他放单条件"


def _held(rows):
    # Only an explicit hold can stop an order. Incomplete history cannot lift it.
    for row in reversed(rows):
        data = row.details
        if data.get("decision") == "暂缓放单":
            return True
        if (data.get("decision") != "已人工复核" or data.get("confirmed_review") is not True
                or not _documented(data)):
            continue
        try:
            checked = date.fromisoformat(data.get("checked_on") or "")
        except (TypeError, ValueError):
            continue
        if checked <= timezone.localdate(getattr(row, "created", None)):
            return False
    return False


def review_state(order, rows):
    latest = rows[-1].details if rows else {}
    hold = _held(rows)
    if hold and latest.get("decision") != "暂缓放单":
        latest = dict(latest, result="原暂停尚未解除，请补齐人工复核依据。")
    hints = watch_fields(order, latest)
    note = ""
    if hints:
        note = "、".join(hints) + "涉及俄罗斯，请向经办银行核实适用限制和最新名单。"
    if hold:
        note = "收款复核尚未完成，已暂停放单。" + note
    return {"hold": hold, "note": note, "latest": latest}
