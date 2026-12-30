"""Ranges confirmed for one customer. Calendar dates belong to that customer's zone."""
from datetime import date, timedelta
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError


_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_RANGE = re.compile(rf"({_DATE})(?:[ \t]*(?:\.\.|至|~|～)[ \t]*({_DATE}))?")
_FORMAT = "请按当地日期填写，例如 2027-01-01 或 2027-07-10 至 2027-07-31。多段请换行。"


def break_periods(text):
    if not isinstance(text, str) or len(text) > 1000:
        raise ValidationError(_FORMAT)
    periods = []
    for item in re.split(r"[\r\n,，、;；]+", text):
        if not item.strip():
            continue
        match = _RANGE.fullmatch(item.strip())
        if not match:
            raise ValidationError(_FORMAT)
        try:
            start = date.fromisoformat(match[1])
            end = date.fromisoformat(match[2]) if match[2] else start
        except ValueError:
            raise ValidationError("休假日期不存在，请核对年月日。") from None
        if end < start:
            raise ValidationError("休假结束日期不能早于开始日期。")
        periods.append((start, end))

    merged = []
    for start, end in sorted(periods):
        if merged and (start - merged[-1][1]).days <= 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def normalize_breaks(text):
    result = "\n".join(str(a) if a == b else f"{a}..{b}" for a, b in break_periods(text))
    if len(result) > 1000:
        raise ValidationError("休假日期过多，请先移除已过期的日期。")
    return result


def customer_zone(name):
    if not isinstance(name, str) or (name != "UTC" and not re.fullmatch(
            r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+", name)):
        raise ValueError
    return ZoneInfo(name)


def upcoming_break(details, now):
    """Show a seven-day heads-up or an active closure, not an instruction to send."""
    if not details.get("contact_breaks"):
        return None
    try:
        today = now.astimezone(customer_zone(details.get("timezone"))).date()
        periods = break_periods(details["contact_breaks"])
    except (ValidationError, ValueError, ZoneInfoNotFoundError, OSError):
        return None
    for start, end in periods:
        if end >= today:
            days = (start - today).days
            if days <= 7:
                return {"start": str(start), "end": str(end), "remaining": max(0, days)}
            break
    return None


def review_label(details, now):
    """A manual due date remains useful even when outreach is deferred."""
    leave = upcoming_break(details, now)
    if leave and leave["remaining"] == 0:
        return "原计划回访 · 客户正在休假，请先核对交期"
    return "客户回访"


def candidate_days(start, periods):
    """Skip whole breaks, even multi-month ones. Allow four weeks after each interruption."""
    day = start
    for first, last in periods:
        if last < day:
            continue
        for offset in range(min(32, (first - day).days)):
            yield day + timedelta(days=offset)
        if last.year == date.max.year:
            return
        day = last + timedelta(days=1)
    for offset in range(32):
        if day.year == date.max.year:
            break
        yield day
        day += timedelta(days=1)
