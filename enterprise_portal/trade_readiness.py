"""Cross-order production priorities, calculated on request without changing schedules."""
from collections import defaultdict
from datetime import date

from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from .trade_inspection import accepted_quantity
from .trade_calendar import share_shift
from .trade_logic import assigned_machine, state


MACHINE_CONFLICT = "多单占用同一指定设备，排期或今日建议任务重叠，请核对生产时段和交期。"


class MachineWindows:
    """Compare open work in one owner scan, without retaining orders or querying per plan."""

    def __init__(self):
        self.windows = defaultdict(list)
        self.suggested = defaultdict(set)

    def collect(self, order, snapshot):
        if snapshot["released"] or snapshot["shipment"] in ("已出运", "已交提单副本"):
            return
        for plan in snapshot["plans"].values():
            machine = assigned_machine(plan)
            if not machine or not plan.left:
                continue
            # Match schedule_collisions even when the rolling forecasts start on different days.
            if plan.next_count > 0 and not plan.work_note:
                self.suggested[machine].add(order.pk)
            self.windows[machine].append((order.pk, plan.begin, plan.finish, plan.calendar))

    def conflicts(self):
        from types import SimpleNamespace
        affected = set()
        for orders in self.suggested.values():
            if len(orders) > 1:
                affected.update(orders)
        for jobs in self.windows.values():
            active = []
            for pk, begin, finish, calendar in sorted(jobs, key=lambda job: job[1]):
                active = [p for p in active if p.finish >= begin]
                current = SimpleNamespace(pk=pk, begin=begin, finish=finish, calendar=calendar)
                for previous in active:
                    if pk != previous.pk and share_shift(current, previous):
                        affected.update((pk, previous.pk))
                active.append(current)
        return affected


def receipt_conflicts(snapshot):
    """Keep the source IDs and quantities when one physical lot has incompatible credits."""
    lots = defaultdict(list)
    for row in snapshot.get("groups", {}).get("stock", ()):
        d = row.details
        if d["movement"] != "到货验收" or not d.get("lot"):
            continue
        amount = accepted_quantity(d)
        if amount > 0:
            lots[d["material"], d["lot"].casefold()].append((row.pk, amount))
    return [dict(material=code, lot=lot, receipts=rows,
                 note=f"{code} · 批号 {lot} 合格数量不一致，请核对验收记录。")
            for (code, lot), rows in lots.items() if any(amount != rows[0][1] for _, amount in rows[1:])]


def readiness(order, snapshot, today, *, stoppages=None, conflicts=None):
    if snapshot["shipment"] in ("已出运", "已交提单副本") or not snapshot["items"]:
        return None
    disputed = defaultdict(list)
    for conflict in receipt_conflicts(snapshot) if conflicts is None else conflicts:
        disputed[conflict["material"]].append(conflict["note"])
    materials, stages = defaultdict(list), defaultdict(list)
    for row in snapshot["materials"].values():
        materials[row.details["item"]].append(row)
    for row in snapshot["plans"].values():
        stages[row.details["item"]].append(row)
    ready, finished, unplanned, missing = [], [], [], []
    urgent = order.due <= today
    dates, blockers = [], []
    for code in snapshot["items"]:
        # The material list and the schedule are independent. A missing list
        # must not hide that this style has no completion estimate.
        if not stages[code]:
            unplanned.append(code)
        elif not any(r.left for r in stages[code]):
            finished.append(code)
        dates.extend(r.finish for r in stages[code] if r.left)
        if not materials[code]:
            missing.append(f"{code} · 缺物料清单")
            blockers.append((order.due, False, missing[-1], "material"))
            continue
        gaps = [m for m in materials[code] if m.shortage or m.details.get("material") in disputed]
        if not gaps:
            ready.append(code)
        for m in gaps:
            d = m.details
            if d["material"] in disputed:
                urgent = True
                missing.extend(disputed[d["material"]])
                continue
            eta = date.fromisoformat(d["arrival"])
            delayed = eta <= today or eta >= order.due
            urgent |= delayed
            status = "到期未齐" if eta <= today else "到料不早于交期" if eta >= order.due else "待到料"
            # Percentage spares can leave a positive gap below six decimal places.
            note = f'{code} · {d["material"]} {d.get("name","")} 缺 {m.shortage.normalize():f} {d["unit"]}'
            missing.append(f'{note} · {eta} {status}')
            blockers.append((eta, delayed, f"{status} · {note}", "stock"))
    if len(finished) == len(snapshot["items"]) and not missing:
        return None
    # Review a mixed shipment early without inferring a missed deadline.
    mixed_unplanned = bool(ready and set(unplanned).difference(ready))
    open_plans = [p for p in snapshot["plans"].values() if p.left and assigned_machine(p)]
    unknown_fit = any(p.details["machine_snapshot"].get("fit") != "supported" for p in open_plans)
    faults = []
    if stoppages and not snapshot["released"]:
        stations = {plan.details["station"].strip().casefold() for plan in snapshot["plans"].values()
                    if plan.left > 0}
        machines = {assigned_machine(p) for p in open_plans}
        # An explicitly chosen machine may have changed stations since the plan was saved.
        faults = [item for station in sorted(stoppages) for item in stoppages[station]
                  if station in stations or item.machine_id in machines]
    urgent |= mixed_unplanned or bool(faults)
    latest = max(dates, default=None)
    late = latest is not None and latest > order.due
    if not snapshot["contract"] or not snapshot["approved"]:
        label, tab = ("待登记合同", "contract") if not snapshot["contract"] else ("待核对指令", "review")
    elif missing:
        label, tab = ("部分齐套，整单仍缺料" if ready else "等待齐套"), "stock"
    elif unplanned:
        label, tab = "已齐套，待排工序", "plan"
    else:
        label, tab = ("物料已齐，设备待核对" if faults or unknown_fit else "已齐套，已排工序"), "report"
    return dict(pk=order.pk, number=order.number, customer=order.customer, due=order.due, label=label, tab=tab,
                ready=ready, count=len(snapshot["items"]), missing=missing, blockers=blockers, unplanned=unplanned, finish=latest,
                mixed_unplanned=mixed_unplanned, stoppages=faults, unknown_fit=unknown_fit,
                late=late, urgent=urgent or late, approved=snapshot["approved"], contracted=bool(snapshot["contract"]))


def _arrivals(snapshot):
    from .trade_inspection import credited_quantity
    history = defaultdict(list)
    credited = set()
    for step in snapshot["groups"]["stock"]:
        d = step.details
        if d["movement"] not in ("到货验收", "整批退回", "余料转入"):
            continue
        qty = credited_quantity(d, credited) if d["movement"] == "到货验收" else None
        history[d["material"]].append(dict(
            day=d.get("day"), movement=d["movement"], lot=d.get("lot"), amount=d.get("amount"),
            status=d.get("inspection") or ("待复检" if d.get("lot") and qty == 0 else ""),
            credited=format(qty.normalize(), "f") if qty is not None else None))
    return [dict(material=m, events=sorted(history[code], key=lambda e: e["day"] or ""))
            for code, m in snapshot["materials"].items()]


def production_queue(owner, today, *, stoppages=None, arrivals=False):
    from .bridge_effective import report_orders, report_state
    from .models import TradeOrder, TradeStep
    active = TradeStep.objects.filter(order__owner=owner, kind__in=("contract", "material")).values("order_id")
    # Use the latest shipment, as state() and the owner dashboard do.
    shipped = (TradeStep.objects.filter(order_id=OuterRef("pk"), kind="ship").order_by("-pk")
               .values(sailed=Q(details__stage__in=("已出运", "已交提单副本")))[:1])
    orders = (TradeOrder.objects.filter(~Coalesce(Subquery(shipped), False), owner=owner, pk__in=active)
              .prefetch_related("steps").order_by("due", "number"))
    rows = []
    windows = MachineWindows()
    for order in report_orders(orders).iterator(chunk_size=40):
        snapshot = report_state(order)
        windows.collect(order, snapshot)
        line = readiness(order, snapshot, today, stoppages=stoppages)
        if line:
            if arrivals:
                line["arrivals"] = _arrivals(snapshot)
            rows.append(line)
    affected = windows.conflicts()
    for row in rows:
        if row["pk"] in affected:
            row["machine_overlap"] = MACHINE_CONFLICT
            row["urgent"] = True
            if row["tab"] == "report":
                row["label"] = "物料已齐，设备待核对"
    rows.sort(key=lambda r: (not r["urgent"], r["due"], bool(r["missing"]) or not r["approved"]
                             or not r["contracted"], r["number"]))
    return dict(rows=rows, urgent=sum(r["urgent"] for r in rows))


def watch_context(request, ctx, *, summary):
    from django.core.exceptions import PermissionDenied
    from django.core.paginator import Paginator
    from django.utils.crypto import salted_hmac
    from .trade_equipment import stopped_stations

    # The marker only binds refreshes to the original owner. Normal authentication
    # and workflow permissions are required on every request.
    scope = salted_hmac("trade.readiness", str(request.user.pk), algorithm="sha256").hexdigest()
    supplied = request.headers.get("X-Readiness-Scope")
    if ((supplied is not None and supplied != scope) or
            (summary and supplied is None and request.GET)):
        raise PermissionDenied
    result = production_queue(request.user, ctx["today"], stoppages=stopped_stations(request.user),
                              arrivals=not summary)
    risks = [(i, row) for i, row in enumerate(result["rows"])
             if row["ready"] and row["missing"] and row["urgent"]]
    ctx.update(readiness_scope=scope, ready_summary=summary, joint_count=len(risks))
    if risks:
        i, ctx["joint_first"] = risks[0]
        ctx["joint_page"] = 1 + i // 20
    if not summary:
        ctx.update(title="齐套与排产", readiness_page=Paginator(result["rows"], 20).get_page(request.GET.get("page")),
                   urgent_count=result["urgent"])
