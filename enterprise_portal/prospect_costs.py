"""Owner workspace estimates. Reading configuration never checks the network or activates a service."""
import os
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.csrf import csrf_protect

from workbench.erpnext import api as erp
from workbench.models import ProspectPass
from workbench.prospecting import local_model

from . import customer_draft_choice, prospect_provider
from .email_login import is_verified_enterprise_session
from .models import OwnerProspectBudget
from .policy import capability_policy
from .prospect_budget import MODES


MONTHLY = (
    ("license", "软件与订阅"),
    ("hosting", "托管与存储"),
    ("maintenance", "维护与人工复核"),
    ("compute", "模型与算力（含电费）"),
)
CATEGORIES = (("setup", "一次性部署与设备"), *MONTHLY)
SCENARIOS = {**MODES, "baseline": "现用系统（仅作对照）"}
UNIT = Decimal("0.01")


def number(label, pattern, message, decimal=False):
    return forms.RegexField(
        regex=pattern, label=label, required=False, strip=False,
        widget=forms.TextInput(attrs={"inputmode": "decimal" if decimal else "numeric",
                                      "maxlength": 16, "placeholder": "未知"}),
        error_messages={"invalid": message},
    )


class CostForm(forms.Form):
    mode = forms.ChoiceField(label="搜客方式", choices=MODES.items(), widget=forms.RadioSelect, required=False)
    months = number("比较周期（月）", r"\A(?:[1-9]|[1-9][0-9]|1[01][0-9]|120)\Z", "请填 1 到 120 的整数。")
    volume = number("每月业务单量（单）", r"\A[1-9][0-9]{0,7}\Z", "请填不超过 8 位的正整数。")
    requests = number("每月计费检索次数", r"\A[0-9]{1,8}\Z", "请填不超过 8 位的非负整数。")
    rate = number("平均每次检索费（元）", r"\A[0-9]{1,8}(?:\.[0-9]{1,4})?\Z", "请填非负金额，最多 4 位小数。", True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for mode in SCENARIOS:
            for key, label in CATEGORIES:
                self.fields[f"{mode}_{key}"] = number(
                    label, r"\A[0-9]{1,9}(?:\.[0-9]{1,2})?\Z", "请填非负金额，整数最多 9 位，小数最多 2 位。", True,
                )


def comparison(values):
    """Compare one workload, retaining unknowns. Round only the displayed results."""
    def amount(key):
        return Decimal(values[key]) if values.get(key) else None

    def money(value):
        if 0 < value < UNIT:
            return "不足 0.01"
        return format(value.quantize(UNIT, rounding=ROUND_HALF_UP), "f")

    months, volume = amount("months"), amount("volume")
    rows = []
    raw_totals = {}
    for mode, label in SCENARIOS.items():
        setup = amount(mode+"_setup")
        costs = [amount(mode+"_"+field) for field, _ in MONTHLY]
        item = {"mode": mode, "name": label}
        if mode == "metered":
            count, rate = amount("requests"), amount("rate")
            fees = count * rate if count is not None and rate is not None else None
            costs.append(fees)
            if fees is not None:
                item["fees"] = money(fees)
        if None not in costs:
            monthly = sum(costs)
            item["monthly"] = money(monthly)
            if setup is not None and months:
                total = setup + monthly * months
                raw_totals[mode] = total
                item["total"] = money(total)
                if volume:
                    item["average"] = money(total / (months * volume))
        rows.append(item)
    if "baseline" in raw_totals:
        for item in rows:
            mode = item["mode"]
            if mode in MODES and mode in raw_totals:
                difference = raw_totals["baseline"] - raw_totals[mode]
                if difference:
                    item["change"] = ("少支出" if difference > 0 else "多支出") + money(abs(difference)) + " 元"
                else:
                    item["change"] = "支出相同"
    return rows


def dependency_status():
    try:
        configured = erp._client_from_settings() is not None
        integration = "配置完整，连接待检查" if configured else "未配置，可先用织贸业务单与客户档案"
    except erp.ErpNextError:
        integration = "配置无效，请联系服务端管理员"
    model = os.environ.get("TRADELOOM_PROSPECT_LOCAL_MODEL", "").strip()
    return {
        "erp": integration,
        "model": local_model.configuration_issue(model) or "已指定模型，运行时再核对本机 GGUF 权重和服务",
        "search": bool(prospect_provider._key()),
        "draft": bool(customer_draft_choice._key()),
    }


def _stamp(request, row):
    # A stale tab or a different login must not overwrite the current worksheet.
    return salted_hmac("prospect-costs-v1", f"{request.user.pk}:{request.session.session_key}:{row.revision if row else 0}").hexdigest()


@transaction.atomic
def _store(request, values):
    # Also serializes the first save when no budget row exists.
    owner = get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()
    if owner is None:
        raise PermissionDenied
    request.user = owner
    if not is_verified_enterprise_session(request) or not capability_policy(owner)["customer_insights"]:
        raise PermissionDenied
    row = OwnerProspectBudget.objects.select_for_update().filter(owner=owner).first()
    if not constant_time_compare(request.POST["stamp"], _stamp(request, row)):
        return False
    if row is None:
        row = OwnerProspectBudget(owner=owner)
    else:
        row.revision += 1
    row.mode = values["mode"]
    row.estimates = {k: v for k, v in values.items() if k != "mode" and v}
    row.save()
    return True


@csrf_protect
def worksheet(request, selected):
    """Called only after discovery checks the verified session, owner scope and selected search."""
    base = reverse("enterprise-prospect-discovery")
    suffix = "search=" + selected.criteria if selected else ""
    here = base + "?costs=1" + ("&" + suffix if suffix else "")
    back = base + ("?" + suffix if suffix else "")
    row = OwnerProspectBudget.objects.filter(owner=request.user).first()
    initial = {**row.estimates, "mode": row.mode} if row else {}
    form = CostForm(request.POST if request.method == "POST" else None, initial=initial)
    values, status = initial, 200
    if form.is_bound:
        data = request.POST
        if (request.FILES or set(data) - {"csrfmiddlewaretoken", "action", "stamp", *form.fields}
                or any(len(v) != 1 for _, v in data.lists()) or "stamp" not in data
                or (set(form.fields) - {"mode"}) - set(data) or data.get("action") not in {"compare", "save"}):
            return HttpResponseBadRequest("请从搜客成本页完整提交。")
        if not constant_time_compare(data["stamp"], _stamp(request, row)):
            status = 409
        elif form.is_valid():
            values = form.cleaned_data
            if data["action"] == "save":
                if not values["mode"]:
                    form.add_error("mode", "请选择要保存的搜客方式。")
                elif _store(request, values):
                    messages.success(request, "搜客方式和估算已保存。后续批次按新设置处理，已生成的付费清单需重新核对。")
                    return redirect(here)
                else:
                    status = 409
        if status == 409:
            return render(request, "enterprise_portal/prospect_cost_conflict.html", {
                "business_embed": True, "enterprise_business_pane": True, "here": here,
            }, status=409)
        if form.errors:
            status = 400
    groups = [(mode, label, [form[mode+"_"+key] for key, _ in CATEGORIES]) for mode, label in SCENARIOS.items()]
    last = ProspectPass.objects.filter(search__owner_key=str(request.user.pk)).order_by("-created", "-pk").first()
    return render(request, "enterprise_portal/prospect_costs.html", {
        "business_embed": True, "enterprise_business_pane": True, "here": here, "back": back,
        "current": MODES.get(row.mode, MODES["rules"]) if row else None,
        "updated": row.updated if row else None, "stamp": _stamp(request, row), "form": form,
        "groups": groups, "comparison": comparison(values) if not form.errors else [],
        "dependencies": dependency_status(), "last": last,
    }, status=status)
