"""Owner-only preview and confirmation for a single submitted ERPNext Sales Order."""
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.db import IntegrityError
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from workbench.erpnext.client import ErpNextError

from . import bridge_inbound, bridge_remote
from .bridge_mapping import LABELS
from .bridge_models import ErpConnection
from .email_login import is_verified_enterprise_session
from .policy import can_view_business_workflows
from .trade_domains import for_owner
from .trade_forms import order_currency_issue


def _connection(user):
    return ErpConnection.objects.filter(owner=user).only("company", "currency", "enabled", "revision").first()


def _active_fields(form):
    # Show ERP-sourced values once in the read-only summary. Never mirror them
    # into editable fields or hidden inputs in the confirmation request.
    fields = []
    for field in form.visible_fields():
        if field.field.disabled:
            continue
        if isinstance(field.field.widget, forms.Textarea):
            field.field.widget.attrs["rows"] = 3
        fields.append(field)
    return fields


def _review_context(review):
    review["order_fields"] = _active_fields(review["order_form"])
    review["contract_fields"] = _active_fields(review["contract_form"])
    for line in review["designs"]:
        line["main_fields"], line["options"] = [], []
        for field in _active_fields(line["form"]):
            primary = field.field.required or field.name == "critical_process"
            line["main_fields" if primary else "options"].append(field)
    for addition in review["mapping_additions"]:
        addition["label"] = LABELS[addition["key"]]
    return review


def _check_size(review):
    # Even empty text inputs and collapsed optional sections submit values.
    # Do not invite users to fill a form Django cannot parse on confirmation.
    limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    if limit is None:
        return
    # CSRF, action, name, revision, approval and explicit owner confirmation.
    count = 6 + bool(review["mapping_additions"]) + (len(review["payment_schedule"]) == 2)
    for form in (review["order_form"], review["contract_form"], *(r["form"] for r in review["designs"])):
        count += sum(not f.disabled and not isinstance(f.widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple))
                     for f in form.fields.values())
    if count > limit:
        raise bridge_remote.Problem("这张原单的填写项超过一次提交的字段上限，请联系管理员核对。尚未建立订单。")


def _post(request, conn):
    data = request.POST
    if not conn or not conn.enabled:
        raise bridge_remote.Problem("请先绑定并启用 ERPNext 公司。")
    if order_currency_issue(conn.currency):
        raise bridge_remote.Problem("请核对当前公司的本位币。")
    if data.getlist("revision") != [str(conn.revision)]:
        raise bridge_remote.Problem("连接或映射已更新，请重新读取销售订单。")
    # Native multiple-choice attributes (e.g. finishes) may repeat. The
    # service checks scalar native fields against its own prefixed forms.
    controls = {"action", "revision", "name", "csrfmiddlewaretoken"}
    if any(len(data.getlist(k)) > 1 for k in controls | {"approval", "confirm", "confirm_mappings", "confirm_deposit"}):
        raise bridge_remote.Problem("操作或确认信息重复，请刷新后再核对。")
    action = data.get("action")
    name = data.get("name", "")
    if not name or len(name) > 80 or name.strip() != name:
        raise bridge_remote.Problem("请填写完整的 ERPNext 销售订单号，不含首尾空格。")
    if action == "preview" and not set(data).difference(controls):
        review = bridge_inbound.preview(request, name, conn.revision)
        _check_size(review)
        return review, None
    if action == "adopt":
        order = bridge_inbound.adopt(request, name, conn.revision, data.get("approval", ""))
        return None, order
    raise bridge_remote.Problem("请先读取原单，再核对并确认。")


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@csrf_protect
def inbound(request):
    if not is_verified_enterprise_session(request) or not can_view_business_workflows(request.user):
        return HttpResponseForbidden("仅限已验证的企业业务负责人。")
    if not for_owner(request.user.pk).sales:
        return HttpResponseForbidden("销售业务已暂停，暂不能带入订单。")
    conn = _connection(request.user)
    review, error = None, ""
    if request.method == "POST":
        try:
            review, order = _post(request, conn)
            if order is not None:
                query = urlencode({"tab": "orders", "order": order.pk, "done": "link"})
                return redirect(reverse("enterprise-erp-bridge") + "?" + query)
        except bridge_inbound.Incomplete as exc:
            review, error = exc.review, str(exc)
        except bridge_remote.Problem as exc:
            error = str(exc)
        except ErpNextError as exc:
            error = bridge_remote.safe_error(exc)
        except IntegrityError:
            error = "订单或原单关联已变化，请返回订单列表核对，勿重复建立。"
        if error and not review:
            conn = _connection(request.user)
    context = {
        "company": conn.company if conn else "",
        "currency_issue": order_currency_issue(conn.currency) if conn and conn.enabled else "",
        "enabled": bool(conn and conn.enabled),
        "revision": conn.revision if conn else None,
        "error": error,
        "review": _review_context(review) if review else None,
    }
    return render(request, "enterprise_portal/bridge_inbound.html", context, status=400 if error else 200)
