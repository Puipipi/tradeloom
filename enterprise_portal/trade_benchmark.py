"""One-order, read-only comparison using only explicitly reconciled reports."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP, localcontext

from django import forms

from .trade_forms import date as date_field, number


class BenchmarkForm(forms.Form):
    scope = forms.ChoiceField(label="已核对人员 · 款号 · 工序")
    start = date_field("生产日期从", required=False)
    end = date_field("至（含当天）", required=False)
    target = number("人工标杆（合格件／人时）", "0.000001")
    individual = forms.BooleanField(error_messages={"required": "请先核对个人归属。"},
                                    label="已核对所选日报属于同一人，未混入班组、同名人员或重复工时")
    bonus = number("超出标杆每整件奖励（元）", "0.000001", required=False)
    approved_bonus = forms.BooleanField(required=False, label="试算奖励时，已人工批准本次试算的标杆、范围和奖励单价")

    def clean(self):
        d = super().clean()
        if any(len(self.data.getlist(key)) > 1 for key in self.fields):
            raise forms.ValidationError("每项只能选择或填写一次。")
        if d.get("start") and d.get("end") and d["end"] < d["start"]:
            self.add_error("end", "结束日期不能早于开始日期。")
        if d.get("bonus") and self.data.getlist("approved_bonus") != ["on"]:
            self.add_error("approved_bonus", "请先核准试算规则，或留空奖励单价。")
        if d.get("individual") and self.data.getlist("individual") != ["on"]:
            self.add_error("individual", "请先核对个人归属。")
        return d


def benchmark(lines, data, revision):
    groups = {}
    for key, row in lines.items():
        if "current" not in row:
            continue
        payee, plan = row["current"]["payee"], row["report"]["plan"]
        label = f'{payee} · {row["item"]} · {row["process"]}（工序 #{plan}）'
        groups.setdefault((payee, plan), (key, label, []))[2].append(row)
    options = {key: (label, rows) for key, label, rows in groups.values()}
    form = BenchmarkForm(data, auto_id="benchmark_%s")
    form.fields["scope"].choices = [("", "请选择个人与工序")] + [
        (key, f"{label} · {len(rows)} 条") for key, (label, rows) in options.items()]
    if not form.is_valid():
        return form, None
    if data.getlist("revision") != [str(revision)]:
        form.add_error(None, "本单有更新，请刷新后重新选取日报。")
        return form, None
    d = form.cleaned_data
    label, rows = options[d["scope"]]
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
        ctx.prec = 48
        hours = sum(h for _, h, _, _ in selected)
        good = sum(g for _, _, g, _ in selected)
        threshold = (hours * d["target"]).to_integral_value(rounding=ROUND_CEILING)
        extra = max(good - threshold, 0)
        reward = None if d["bonus"] is None else (extra * d["bonus"]).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        days = [day for day, _, _, _ in selected]
        return form, dict(label=label, first=min(days), last=max(days), rows=[s[3] for s in selected],
                          hours=hours, good=good, speed=good / hours, target=d["target"],
                          threshold=threshold, extra=extra, bonus=d["bonus"], reward=reward)
