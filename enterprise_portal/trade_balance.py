"""Owner-only WIP readback and one-shift counterfactual. Never assigns people."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import ceil

from django import forms
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import salted_hmac

from .models import TradeOrder
from .trade_forms import count, number, ExplicitCheck
from .trade_logic import assigned_machine, state
from .trade_support import blocked, stopped_resources


class Trial(forms.Form):
    origin = forms.ChoiceField(label="调出工序（原班至少两人）")
    target = forms.ChoiceField(label="支援工序（本单已有积压）")
    people = count("今天临时调出人数")
    max_workers = count("支援工位现场核定安全总人数")
    source_rate = number("调出后原工序全天总产能（件）", "0.000001")
    target_rate = number("增援后支援工序全天总产能（件）", "0.000001")
    checked = forms.BooleanField(widget=ExplicitCheck, label="已核对在岗、技能、工位空间、设备、物料与可交接实物，仅试算今天余班")

    def clean(self):
        d = super().clean()
        if any(len(self.data.getlist(k)) != 1 for k in self.fields):
            raise forms.ValidationError("请逐项核对，每项仅填一次。")
        return d


def _rows(order, snapshot, today, stops):
    if snapshot["released"] or snapshot["shipment"] in ("已出运", "已交提单副本"):
        return
    by_item = defaultdict(list)
    for plan in snapshot["plans"].values():
        by_item[plan.details["item"]].append(plan)
    for item, stages in by_item.items():
        stages.sort(key=lambda p: int(p.details["sequence"]))
        issued = min((int(m.issued / Decimal(m.details["usage"])) for m in snapshot["materials"].values()
                      if m.details["item"] == item), default=0)
        previous = None
        for p in stages:
            d = p.details
            rate = int(d["machines"]) * Decimal(d["rate"])
            reason = ""
            if not p.left:
                reason = "已完成"
            elif blocked(p, stops):
                reason = "设备或工位停机"
            elif not p.calendar.allows(today) or date.fromisoformat(d["start"]) > today:
                reason = "今日不在排期"
            elif not snapshot["approved"]:
                reason = "指令待复核"
            yield dict(order=order, plan=p, previous=previous, rate=rate, workers=int(d["workers"]),
                       input=max(0, min(p.left, p.waiting if previous else issued - p.done)),
                       reason=reason, label=f'{order.number} · {item} · {d["sequence"]} {d["process"]} · '
                                           f'{d["station"]} · {d["workers"]} 人 · 日产 {rate}')
            previous = p


def _project(rows, today, rates):
    result = {}
    for key, row in rows.items():
        p, prev = row["plan"], row["previous"]
        rate = rates.get(key, row["rate"])
        output = 0 if row["reason"] else max(0, min(row["input"], int(rate - p.done_today)))
        waiting = p.waiting + result[str(prev.pk)]["output"] - output if prev else None
        remaining = p.left - output
        # Independent process capacity only, assuming verified supply from tomorrow.
        finish = None
        if not row["reason"]:
            finish = p.calendar.nth(today + timedelta(days=1), ceil(remaining / row["rate"])) if remaining else today
        result[key] = dict(output=output, waiting=waiting, remaining=remaining, finish=finish,
                           late=bool(finish and finish > row["order"].due))
    return result


def _preview(form, rows, today):
    d = form.cleaned_data.copy()
    a, b = d["origin"], d["target"]
    source, target = rows[a], rows[b]
    machine = assigned_machine(source["plan"])
    if (a == b or machine and machine == assigned_machine(target["plan"])
            or source["plan"].details["station"].strip().casefold() ==
            target["plan"].details["station"].strip().casefold()):
        form.add_error(None, "同一工序、设备或工位不能作为两处独立产能。")
    if d["people"] >= source["workers"]:
        form.add_error("people", "原工序至少留一人。")
    if d["people"] + target["workers"] > d["max_workers"]:
        form.add_error("max_workers", "支援后将超过现场安全人数，请减少人数。")
    if not source["plan"].done_today <= d["source_rate"] <= source["rate"]:
        form.add_error("source_rate", "调出后全天产能不能低于今日已报合格数或高于原产能。")
    if d["target_rate"] <= max(target["rate"], target["plan"].done_today):
        form.add_error("target_rate", "请核对增援后的全天产能，须高于原产能和今日已报合格数。")
    if form.errors:
        return None
    before = _project(rows, today, {})
    after = _project(rows, today, {a: d["source_rate"], b: d["target_rate"]})
    affected = []
    for key, row in rows.items():
        if key in (a, b) or before[key] != after[key]:
            affected.append(dict(row=row, before=before[key], after=after[key],
                                 more=(after[key]["waiting"] or 0) > (before[key]["waiting"] or 0)))
    return dict(origin=after[a], target=after[b], changes=affected,
                origin_workers=source["workers"]-d["people"], target_workers=target["workers"]+d["people"],
                lost=before[a]["output"]-after[a]["output"], gain=after[b]["output"]-before[b]["output"],
                new_delay=after[a]["late"] and not before[a]["late"])


def balance(request, order, today):
    scope = salted_hmac("trade.balance", f"{order.owner_id}:{order.pk}", algorithm="sha256").hexdigest()
    if request.headers.get("X-Balance-Scope", scope) != scope:
        raise PermissionDenied
    stops = stopped_resources(order.owner_id)
    orders = (TradeOrder.objects.filter(owner_id=order.owner_id, steps__kind="plan")
              .exclude(steps__kind="release").distinct().prefetch_related("steps").order_by("due", "pk"))
    rows, monitor, versions = {}, [], []
    for current in orders.iterator(chunk_size=40):
        versions.append((str(current.pk), current.revision))
        for row in _rows(current, state(current), today, stops):
            rows[str(row["plan"].pk)] = row
            if current.pk == order.pk:
                monitor.append(row)
    fingerprint = (scope, today.isoformat(), versions, sorted(stops[0]), sorted(stops[1]))
    snapshot = salted_hmac("trade.balance.snapshot", repr(fingerprint), algorithm="sha256").hexdigest()
    form = Trial(request.POST if request.method == "POST" else None)
    for name in ("origin", "target"):
        options = [("", "请选择工序")]
        for key, row in rows.items():
            if row["reason"]:
                continue
            if (name == "origin" and row["workers"] >= 2) or (
                    name == "target" and row["order"].pk == order.pk and row["plan"].waiting):
                options.append((key, row["label"]))
        form.fields[name].choices = options
    trial = None
    if form.is_bound and (request.POST.getlist("snapshot") != [snapshot] or
                          request.POST.getlist("revision") != [str(order.revision)]):
        form.add_error(None, "报工、停机或排期已变化，请重新核对后再试算。")
    elif form.is_valid():
        trial = _preview(form, rows, today)
    response = render(request, "enterprise_portal/trade_balance.html", dict(
        order=order, monitor=monitor, scope=scope, snapshot=snapshot, form=form, trial=trial, today=today))
    add_never_cache_headers(response)
    return response
