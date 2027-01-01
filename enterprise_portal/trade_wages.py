"""Owner-only report reconciliation. An estimate never posts a payment."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from django import forms
from django.db import transaction
from django.shortcuts import get_object_or_404, render

from .models import TradeOrder, TradeStep
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_benchmark import benchmark
from .trade_forms import ExplicitCheck, choices, number, text
from .trade_logic import require


class WageForm(forms.Form):
    report_id = forms.ChoiceField(label="日报")
    payee = text("核对过的个人或班组")
    shift = text("班次或时段")
    method = choices("方式", "按人时 按合格件")
    wage_rate = number("单价（元／人时或元／合格件）", "0.000001")
    evidence = text("工价依据或改价原因", long=True)
    confirm = forms.BooleanField(widget=ExplicitCheck, label="已核对人员、时段、计价数量及单价。同一日报重新登记会保留旧版，只计最新版")


def rate_values(rate):
    # An incomplete correction supersedes earlier rates but cannot establish a wage.
    if (rate.get("method") not in ("按人时", "按合格件")
            or any(not str(rate.get(k) or "").strip() for k in ("payee", "shift"))):
        return None
    try:
        values = tuple(Decimal(str(rate.get(k))) for k in ("quantity", "wage_rate", "amount"))
    except InvalidOperation:
        return None
    if not all(v.is_finite() and v >= 0 for v in values) or not values[1]:
        return None
    return values


def wage_lines(order):
    plans = {}
    reports = {}
    for step in order.steps.filter(kind__in=("plan", "report", "work_rate")).order_by("pk"):
        d = step.details
        if step.kind == "plan":
            plans[str(step.pk)] = d
        elif step.kind == "report":
            plan = plans[d["plan"]]
            # Same process names may have different rates at separate stations.
            process = plan["process"]
            if plan.get("sequence") is not None:
                process = f'{plan["sequence"]} {process}'
            if plan.get("station"):
                process += f' · {plan["station"]}'
            label = f'#{step.pk} · {d["day"]} · {plan["item"]} {process} · {d["operator"]}'
            reports[str(step.pk)] = dict(label=label, report=d, versions=[], item=plan["item"], process=process,
                                         operation=plan["process"])
        else:
            report = reports[str(d["report_id"])]
            report["versions"].append(d)
    for report in reports.values():
        versions = report["versions"]
        if versions and rate_values(versions[-1]) is not None:
            report["current"] = versions[-1]
    return reports


@transaction.atomic
def record_wage(owner, order_id, revision, data):
    order = get_object_or_404(TradeOrder.objects.select_for_update(), owner=owner, pk=order_id)
    require(str(order.revision) == revision, "本单有更新，请刷新后重新确认。")
    report = get_object_or_404(order.steps, pk=data["report_id"], kind="report")
    quantity = report.details["hours" if data["method"] == "按人时" else "good"]
    with localcontext() as ctx:
        ctx.prec = 48
        amount = (Decimal(quantity)*data["wage_rate"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    details = {k: str(v) for k,v in data.items() if k != "confirm"}
    details.update(day=report.details["day"], quantity=str(quantity), amount=str(amount))
    TradeStep.objects.create(order=order, actor=owner, kind="work_rate", details=details)
    order.revision += 1
    order.save(update_fields=["revision", "updated"])


def totals(lines):
    daily, weekly = defaultdict(Decimal), defaultdict(Decimal)
    remaining = 0
    for row in lines.values():
        if "current" not in row:
            remaining += 1
            continue
        d = row["current"]
        day = date.fromisoformat(row["report"]["day"])
        daily[(day, d["payee"], d["shift"], d["method"])] += Decimal(d["amount"])
        weekly[(day-timedelta(days=day.weekday()), d["payee"])] += Decimal(d["amount"])
    return dict(daily=sorted(daily.items()), weekly=sorted(weekly.items()), remaining=remaining,
                subtotal=sum(weekly.values(), Decimal("0.00")))


def wage_review(request, order):
    lines = wage_lines(order)
    comparing = request.POST.get("action") == "wage_benchmark"
    measurements = order.steps.filter(kind="labor").order_by("pk")
    benchmark_form, comparison = benchmark(lines, request.POST if comparing else None,
                                           order.revision, measurements)
    form = WageForm(request.POST if request.method == "POST" and not comparing else None)
    form.fields["report_id"].choices = [("", "请选择日报")] + [
        (key, row["label"] + f' · {row["report"]["hours"]} 人时 · {row["report"]["good"]} 合格件'
         + ("（已核算）" if "current" in row else "")) for key, row in lines.items()]
    if form.is_valid():
        from django.core.exceptions import ValidationError
        try:
            record_wage(request.user, order.pk, request.POST.get("revision"), form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            url = f"{request.path}?order={order.pk}&tab=report&wages=1&saved=1"
            revision = int(request.POST["revision"]) + 1
            return confirmed_redirect(request, f"{url}&save_revision={revision}", key="trade_wages")
    saved = (consume_confirmation(request, key="trade_wages")
             and request.GET.get("save_revision") == str(order.revision))
    return render(request, "enterprise_portal/trade_wages.html",
                  dict(order=order, saved=saved, form=form, lines=lines.values(), benchmark_form=benchmark_form,
                       comparison=comparison, **totals(lines)))
