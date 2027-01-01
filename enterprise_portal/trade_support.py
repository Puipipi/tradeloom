"""Owner-only staffing review. A free production day is not proof of attendance."""
from collections import Counter, defaultdict
from datetime import timedelta
import re

from .models import MachineOutage, TradeContact, TradeStep


def _key(value):
    return value.strip().casefold()


def _preview(plan):
    length = min(14, (plan.finish - plan.begin).days + 1)
    days = (plan.begin + timedelta(days=i) for i in range(length))
    return [day for day in days if plan.calendar.allows(day)]


def _intervals(days):
    spans = []
    for day in days:
        if spans and day - spans[-1][1] == timedelta(days=1):
            spans[-1] = (spans[-1][0], day)
        else:
            spans.append((day, day))
    return spans


def stopped_resources(owner_id):
    faults = list(MachineOutage.objects.filter(
        machine__owner_id=owner_id, resumed=None).values_list("station", "machine_id"))
    return {_key(s) for s, _ in faults}, {pk for _, pk in faults}


def blocked(plan, resources):
    from .trade_logic import assigned_machine
    stations, machines = resources
    return _key(plan.details["station"]) in stations or assigned_machine(plan) in machines


class SupportReview:
    def __init__(self, order, snapshot, today):
        self.owner_id = order.owner_id
        self.today = today
        self.targets = [p for p in snapshot["plans"].values() if p.left and p.queue_days > 1]
        self.people = defaultdict(set)
        self.stations = defaultdict(set)
        self.dates = {p.pk: _preview(p) for p in self.targets}
        self.days = {day for days in self.dates.values() for day in days}
        self.reserve(snapshot)

    def _busy(self, operator, days):
        # Plans allow free text, including multiple named operators.
        name = _key(operator)
        for label in {name, *re.split(r"[,，、;；/+]", name)}:
            self.people[label.strip()].update(days)

    def reserve(self, snapshot):
        """Reuse the existing same-owner open-order scan, including this order."""
        if not self.days:
            return
        for plan in snapshot["plans"].values():
            if not plan.left:
                continue
            days = {d for d in self.days if plan.begin <= d <= plan.finish and plan.calendar.allows(d)}
            if self.today in self.days and plan.next_count and not plan.work_note:
                days.add(self.today)
            self._busy(plan.details["operator"], days)
            for day in days:
                self.stations[_key(plan.details["station"]), day].add(plan.pk)

    def _reported_today(self):
        # A completed or released job no longer has a projected interval.
        reports = TradeStep.objects.filter(order__owner_id=self.owner_id, kind="report",
                                           details__day=self.today.isoformat())
        ids = set()
        for name, key in reports.values_list("details__operator", "details__plan"):
            self._busy(name, [self.today])
            ids.add(key)
        plans = TradeStep.objects.filter(order__owner_id=self.owner_id, kind="plan", pk__in=ids)
        for pk, name, station in plans.values_list("pk", "details__operator", "details__station"):
            self._busy(name, [self.today])
            self.stations[_key(station), self.today].add(pk)

    def windows(self):
        if not self.days:
            return []
        if self.today in self.days:
            self._reported_today()
        stopped = stopped_resources(self.owner_id)
        cards = TradeContact.objects.filter(owner_id=self.owner_id, kind="staff").order_by("label").values_list(
            "label", "status", "specialty", "period__employment", "period__first_day", "period__last_day")
        counts = Counter(_key(row[0]) for row in cards)
        skilled = defaultdict(list)
        for name, status, skills, kind, first, last in cards:
            if status != "在岗" or kind not in {"长期", "临时", "暑期"} or not first or not last:
                continue
            if counts[_key(name)] != 1:
                continue
            for skill in {_key(s) for s in re.split(r"[,，、;；\n]", skills)}:
                skilled[skill].append((name, first, last))

        result = []
        for plan in self.targets:
            station = _key(plan.details["station"])
            days = [d for d in self.dates[plan.pk] if self.stations[station, d] == {plan.pk}]
            candidates = []
            if not blocked(plan, stopped) and days:
                for name, first, last in skilled[_key(plan.details["process"])]:
                    free = _intervals(d for d in days if first <= d <= last and d not in self.people[_key(name)])
                    if free:
                        candidates.append((name, free))
            result.append((plan, candidates))
        return result
