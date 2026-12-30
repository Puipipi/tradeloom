"""Explicit working-day exceptions. No country or holiday is presumed."""
from datetime import date, timedelta
import re

from django.core.exceptions import ValidationError


def dates(text):
    values = set()
    for token in re.split(r"[\s,，、;；]+", text.strip()):
        if not token:
            continue
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", token):
                raise ValueError
            values.add(date.fromisoformat(token))
        except ValueError:
            raise ValidationError(f"请核对日期 {token[:30]}，每个日期用年-月-日，如 2026-05-01。")
    return values


def exceptions(closed, opened):
    rest, extra = dates(closed), dates(opened)
    overlap = rest & extra
    if overlap:
        raise ValidationError(f"{min(overlap)} 不能既休息又补班。")
    return rest, extra


def working(day, rest, extra):
    return day in extra or (day.weekday() < 5 and day not in rest)


class ShiftCalendar:
    """Count the first available production day as day one, forwards or backwards."""

    def __init__(self, plan):
        self.week = {"双休": 5, "周日休": 6}.get(plan.get("week"), 7)
        self.rest, self.extra = exceptions(plan.get("rest_days", ""), plan.get("extra_days", ""))

    def allows(self, day):
        return day in self.extra or (day.weekday() < self.week and day not in self.rest)

    def nth(self, start, days, direction=1):
        step = timedelta(days=direction)
        while not self.allows(start):
            start += step
        left = days - 1
        if not self.rest and not self.extra:
            weeks, left = divmod(left, self.week)
            start += weeks * 7 * step
        while left:
            start += step
            if self.allows(start):
                left -= 1
        return start


def share_shift(first, second):
    day = max(first.begin, second.begin)
    end = min(first.finish, second.finish)
    while day <= end:
        if first.calendar.allows(day) and second.calendar.allows(day):
            return True
        day += timedelta(days=1)
    return False
