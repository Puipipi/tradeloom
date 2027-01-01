"""One-order, read-only comparison using only explicitly reconciled reports."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP, localcontext

from django import forms

from .trade_forms import date as date_field, number


class BenchmarkForm(forms.Form):
    scope = forms.ChoiceField(label="已核对人员 · 款号 · 工序")
    start = date_field("生产日期从", required=False)
    end = date_field("至（含当天）", required=False)
    target = number("人工标杆（合格件／人时）", "0.000001", required=False)
    measurement = forms.ChoiceField(label="或选本单实测标准（同款同工序）", required=False)
    factor = forms.ChoiceField(label="实测标准的有效作业时间", required=False, choices=[
        ("", "人工标杆不选"), ("100", "100%"), ("80", "8 折"), ("60", "6 折"), ("50", "5 折")])
    individual = forms.BooleanField(error_messages={"required": "请先核对个人归属。"},
                                    label="已核对所选日报属于同一人，未混入班组、同名人员或重复工时")
    bonus = number("超出标杆每整件奖励（元）", "0.000001", required=False)
    approved_bonus = forms.BooleanField(required=False, label="试算奖励时，已人工批准本次试算的标杆、范围和奖励单价")

    gap_points = number("未达标每差一件扣绩效分", "0.000001", required=False)
    approved_points = forms.BooleanField(required=False, label="已复核缺料、停机和实际投入，批准本次试算扣分（不扣工资）")

    def clean(self):
        d = super().clean()
        if any(len(self.data.getlist(key)) > 1 for key in self.fields):
            raise forms.ValidationError("每项只能选择或填写一次。")
        if d.get("start") and d.get("end") and d["end"] < d["start"]:
            self.add_error("end", "结束日期不能早于开始日期。")
        if bool(d.get("measurement")) == bool(d.get("target")):
            raise forms.ValidationError("请在人工标杆和实测标准中选择一种。")
        if bool(d.get("measurement")) != bool(d.get("factor")):
            self.add_error("factor", "实测标准须选择折损档位，人工标杆不再打折。")
        if d.get("gap_points") and self.data.getlist("approved_points") != ["on"]:
            self.add_error("approved_points", "请先核准试算扣分依据，或留空扣分值。")
        if d.get("bonus") and self.data.getlist("approved_bonus") != ["on"]:
            self.add_error("approved_bonus", "请先核准试算规则，或留空奖励单价。")
        if d.get("individual") and self.data.getlist("individual") != ["on"]:
            self.add_error("individual", "请先核对个人归属。")
        return d


def _standards(measurements):
    latest = {}
    for step in measurements:
        d = step.details
        latest[d.get("item"), d.get("process")] = step
    standards = {}
    for (item, process), step in latest.items():
        d = step.details
        try:
            seconds, pieces, wage = (Decimal(str(d[k])) for k in ("seconds", "pieces", "wage"))
            if (not all(v.is_finite() and Decimal("0.000001") <= v <= 999999999 for v in (seconds, pieces, wage))
                    or pieces != pieces.to_integral_value() or pieces > 99999999):
                continue
        except (KeyError, InvalidOperation):
            continue
        standards[str(step.pk)] = dict(item=item, process=process, seconds=seconds, pieces=pieces, wage=wage,
                                       label=f"#{step.pk} · {item} · {process} · {seconds} 秒 / {pieces} 件")
    return standards


def _periods(selected, numerator, denominator):
    buckets = defaultdict(list)
    for day, hours, good, row in selected:
        for period, first in (("日报", day), ("周报", day - timedelta(days=day.weekday()))):
            buckets[period, first].append((hours, good, Decimal(row["current"]["amount"])))
    for (period, first), entries in sorted(buckets.items(), reverse=True):
        hours, good, amount = map(sum, zip(*entries))
        yield dict(period=period, first=first, hours=hours, good=good, amount=amount, speed=good/hours,
                   attainment=100 * good * denominator / (hours * numerator))


def benchmark(lines, data, revision, measurements=()):
    groups = {}
    for key, row in lines.items():
        if "current" not in row:
            continue
        payee, plan = row["current"]["payee"], row["report"]["plan"]
        label = f'{payee} · {row["item"]} · {row["process"]}（工序 #{plan}）'
        groups.setdefault((payee, plan), (key, label, []))[2].append(row)
    options = {key: (label, rows) for key, label, rows in groups.values()}
    form = BenchmarkForm(data, auto_id="benchmark_%s")
    standards = _standards(measurements)
    form.fields["measurement"].choices = [("", "采用人工标杆")] + [
        (key, standard["label"]) for key, standard in standards.items()]
    form.fields["scope"].choices = [("", "请选择个人与工序")] + [
        (key, f"{label} · {len(rows)} 条") for key, (label, rows) in options.items()]
    if not form.is_valid():
        return form, None
    if data.getlist("revision") != [str(revision)] or data.getlist("action") != ["wage_benchmark"]:
        form.add_error(None, "本单有更新，请刷新后重新选取日报。")
        return form, None
    d = form.cleaned_data
    label, rows = options[d["scope"]]
    standard = standards.get(d["measurement"])
    if standard and (standard["item"], standard["process"]) != (rows[0]["item"], rows[0]["operation"]):
        form.add_error("measurement", "实测标准必须与所选日报的款号、工序完全一致。")
        return form, None
    selected = []
    try:
        for row in rows:
            report = row["report"]
            day = date.fromisoformat(report["day"])
            if (d["start"] and day < d["start"]) or (d["end"] and day > d["end"]):
                continue
            hours, good = Decimal(str(report["hours"])), Decimal(str(report["good"]))
            if not (hours.is_finite() and good.is_finite() and 0 < hours <= 999999999
                    and 0 <= good <= 99999999 and good == good.to_integral_value()):
                raise ValueError
            selected.append((day, hours, good, row))
    except (InvalidOperation, ValueError, TypeError, KeyError):
        form.add_error(None, "请先核对原日报的日期、合格件数和投入人时。")
        return form, None
    if not selected:
        form.add_error(None, "所选日期内没有该人员和工序的已核算日报。")
        return form, None

    with localcontext() as ctx:
        ctx.prec = 72
        hours = sum(h for _, h, _, _ in selected)
        good = sum(g for _, _, g, _ in selected)
        numerator, denominator = d["target"], Decimal(1)
        if standard:
            numerator = 3600 * standard["pieces"] * Decimal(d["factor"])
            denominator = 100 * standard["seconds"]
            standard.update(factor=d["factor"], unit_seconds=standard["seconds"]/standard["pieces"],
                            unit_cost=standard["wage"]*denominator/numerator)
        # Apply the ceiling once after scaling total person-hours, never to the displayed speed.
        threshold = (hours * numerator / denominator).to_integral_value(rounding=ROUND_CEILING)
        gap = max(threshold - good, 0)
        penalty = None if d["gap_points"] is None else gap * d["gap_points"]
        amount = sum(Decimal(row["current"]["amount"]) for _, _, _, row in selected)
        extra = max(good - threshold, 0)
        reward = None if d["bonus"] is None else (extra * d["bonus"]).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        days = [day for day, _, _, _ in selected]
        return form, dict(label=label, first=min(days), last=max(days), rows=[s[3] for s in selected],
                          hours=hours, good=good, speed=good / hours, target=numerator/denominator,
                          standard=standard, amount=amount, hourly_pay=amount/hours,
                          piece_cost=amount/good if good else None,
                          attainment=100 * good * denominator / (hours * numerator),
                          gap=gap, gap_points=d["gap_points"], penalty_points=penalty,
                          periods=list(_periods(selected, numerator, denominator)),
                          threshold=threshold, extra=extra, bonus=d["bonus"], reward=reward)
