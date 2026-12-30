"""Read-only day-shift estimates from the current order and existing owner scan."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import ceil

from .models import MachineOutage, TradeStep
from .trade_logic import assigned_machine, show

DAY = timedelta(days=1)


def _days(calendar, start, end):
    if end < start:
        return 0
    weeks, tail = divmod((end - start).days + 1, 7)
    total = weeks * calendar.week + sum(
        (start.weekday() + i) % 7 < calendar.week for i in range(tail))
    total -= sum(start <= d <= end and d.weekday() < calendar.week for d in calendar.rest)
    total += sum(start <= d <= end and d.weekday() >= calendar.week for d in calendar.extra)
    return total


def _active(snapshot):
    return not snapshot["released"] and snapshot["shipment"] not in ("已出运", "已交提单副本")


def _quantity(plan, day, today):
    if not plan.begin <= day <= plan.finish or not plan.calendar.allows(day):
        return 0
    rate = int(plan.details["machines"]) * Decimal(plan.details["rate"])
    used = plan.done_today if plan.begin == today else 0
    # The rolling plan fills each production day, except today's consumed
    # portion and the final remainder. Do not rescan exceptions for every day.
    if day == plan.finish:
        return plan.left + used - (plan.days - 1) * rate - (used if day == today else 0)
    return rate - (used if day == today else 0)


class Backplan:
    def __init__(self, order, snapshot, today, restart):
        self.order, self.today = order, today
        self.jobs = defaultdict(list)
        self.devices = defaultdict(list)
        self.stops = set()
        self.restart = None
        self.invalid = False
        if not _active(snapshot):
            return
        for plan in snapshot["plans"].values():
            if plan.left:
                self.jobs[plan.details["item"]].append(plan)
                device = assigned_machine(plan)
                if device:
                    self.devices[device] = []
        if self.devices:
            self.stops = set(MachineOutage.objects.filter(
                machine__owner_id=order.owner_id, machine_id__in=self.devices,
                resumed=None).values_list("machine_id", flat=True))
            self.reserve(snapshot)
        if restart and self.stops:
            try:
                first, = restart
                start = date.fromisoformat(first)
                if start.isoformat() != first or not today < start <= date(2100, 12, 31):
                    raise ValueError
                self.restart = start
            except ValueError:
                self.invalid = True

    def reserve(self, snapshot):
        if self.devices and _active(snapshot):
            for plan in snapshot["plans"].values():
                device = assigned_machine(plan)
                if device in self.devices and plan.left:
                    self.devices[device].append(plan)

    def actuals(self):
        # Include today's good output even from already completed/released plans.
        outputs = defaultdict(int)
        for key, good in TradeStep.objects.filter(
                order__owner_id=self.order.owner_id, kind="report",
                details__day=self.today.isoformat()).values_list("details__plan", "details__good"):
            outputs[str(key)] += int(good)
        for plan in TradeStep.objects.filter(order__owner_id=self.order.owner_id,
                                             kind="plan", pk__in=outputs):
            device = assigned_machine(plan)
            if device in self.devices and outputs[str(plan.pk)]:
                self.actual[device].append((plan, outputs[str(plan.pk)]))

    def shared(self, plan, device):
        if not device:
            return None
        peers = [p for p in self.devices[device] if p.pk != plan.pk and
                 p.begin <= plan.finish and p.finish >= plan.begin]
        reports = self.actual[device] if plan.begin == self.today else []
        if not peers and not any(p.pk != plan.pk for p, _ in reports):
            return None
        rate = Decimal(plan.details["rate"])
        peak = None
        day = plan.begin
        while day <= plan.finish:
            if plan.calendar.allows(day):
                rows = [(p, n) for p in [plan, *peers] if (n := _quantity(p, day, self.today))]
                if day == self.today:
                    rows += reports
                # A device tag on a parallel group does not specify its individual output.
                if len({p.pk for p, _ in rows}) > 1:
                    if any(int(p.details["machines"]) != 1 or Decimal(p.details["rate"]) != rate
                           for p, _ in rows):
                        return {"mixed": True, "day": day}
                    demand = sum(n for _, n in rows)
                    if peak is None or demand > peak[0]:
                        peak = demand, day
            day += DAY
        if peak:
            return dict(day=peak[1], demand=show(peak[0]), rate=show(rate),
                        short=show(peak[0]-rate) if peak[0] > rate else "")

    def summary(self):
        self.actual = defaultdict(list)
        if self.devices:
            self.actuals()
        rows = []
        for stages in self.jobs.values():
            stages.sort(key=lambda p: int(p.details["sequence"]))
            end = self.order.due
            limits = {}
            for p in reversed(stages):
                limits[p.pk] = end
                end = p.latest - DAY
            blocked = False
            contention = False
            next_day = self.today
            for p in stages:
                d = p.details
                daily = int(d["machines"]) * Decimal(d["rate"])
                device = assigned_machine(p)
                stopped = device in self.stops
                blocked |= stopped
                start = max(next_day, p.begin)
                if stopped and self.restart:
                    start = max(start, self.restart)
                begin = p.calendar.nth(start, 1)
                used = p.done_today if begin == self.today else 0
                finish = p.calendar.nth(begin, ceil((p.left + used) / daily))
                next_day = finish + DAY
                available = _days(p.calendar, begin, limits[p.pk])
                slots = max(0, int(daily * available - used))
                shared = self.shared(p, device)
                contention |= bool(shared and (shared.get("short") or shared.get("mixed")))
                rows.append(dict(plan=p, deadline=limits[p.pk], daily=show(daily), slots=slots,
                                 available=available, short=max(0, p.left - slots),
                                 begin=begin, finish=finish, stopped=stopped, blocked=blocked,
                                 shared=shared, contention=contention))
        if rows:
            return dict(rows=rows, stopped=bool(self.stops), restart=self.restart, invalid=self.invalid,
                        overload=any(r["short"] for r in rows),
                        contention=any(r["contention"] for r in rows),
                        tomorrow=self.today + DAY, span=(self.order.due-self.today).days)
