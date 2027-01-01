from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
import uuid

from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.db import connection
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from workbench.models import Product, Task, WorkflowTask
from workbench.views import overview_context

from .models import EnterpriseEntry
from .trade_domains import active_assignments
from .save_confirmation import confirmed_redirect, consume_confirmation
from .website_notice import current as current_website_notice


from .email_login import is_verified_enterprise_session
from .policy import can_view_business_workflows, capability_policy, is_enterprise_owner, policy_payload, trade_member, visible_entries


def _can_view_all(user):
    return is_enterprise_owner(user)


def _visible_entries(user):
    return visible_entries(user)


def _registration_context(request, caps, tasks):
    groups = Group.objects.all() if caps["records_all_factories"] else request.user.groups.all()
    return {
        "website_notice": current_website_notice(),
        "tasks": tasks,
        "entries": _visible_entries(request.user)[:100],
        "can_add": caps["records_create"],
        "entry_submission_id": uuid.uuid4().hex if caps["records_create"] else None,
        "can_view_business": caps["business_data"],
        "factory_groups": groups.filter(name__startswith="工厂:"),
    }


@login_required
@require_GET
def capabilities(request):
    from .policy import ui_policy_snapshot
    if request.GET and (set(request.GET) != {"ui"} or request.GET.getlist("ui") != ["1"]):
        return JsonResponse({"detail": "能力查询参数无效。"}, status=400)
    payload = ui_policy_snapshot(request.user) if request.GET else policy_payload(request.user)
    from .email_login import VERIFIED, fingerprint
    from django.utils.crypto import constant_time_compare
    payload["authentication"] = {"email_verified": constant_time_compare(str(request.session.get(VERIFIED, "")), fingerprint(request.user))}
    from . import local_owner
    if local_owner.verified(request):
        payload["authentication"] = {"email_verified": False, "windows_local_owner": True}
    response = JsonResponse(payload)
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@require_GET
def assistant_scope(request):
    from django.utils.crypto import salted_hmac

    from .policy import ui_policy_snapshot

    if request.GET or not is_verified_enterprise_session(request) or not is_enterprise_owner(request.user):
        return JsonResponse({"detail": "助手授权不可用。"}, status=403)
    user = request.user
    scope = salted_hmac(
        "tradeloom-enterprise-assistant-v1", f"{user.pk}:{user.date_joined.isoformat()}", algorithm="sha256"
    ).hexdigest()
    return JsonResponse({"scope": scope, "revision": ui_policy_snapshot(user)["ui_revision"]})


@require_GET
def health(request: HttpRequest) -> JsonResponse:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        database_ok = cursor.fetchone()[0] == 1
    payload = {"status": "ok", "database": "postgresql", "database_ok": database_ok}
    challenges = request.GET.getlist("activation_challenge")
    key = os.environ.get("TRADELOOM_HTTPS_ACTIVATION_KEY", "")
    deadline = os.environ.get("TRADELOOM_HTTPS_ACTIVATION_DEADLINE", "")
    if (database_ok and request.is_secure() and len(challenges) == 1
            and set(request.GET) == {"activation_challenge"}
            and re.fullmatch(r"[0-9a-f]{32}", challenges[0])
            and re.fullmatch(r"[0-9a-f]{64}", key)
            and deadline.isascii() and deadline.isdecimal() and len(deadline) < 12
            and time.time() < int(deadline)):
        message = f"TradeLoom HTTPS activation v1:{challenges[0]}".encode("ascii")
        payload["activation_proof"] = hmac.new(key.encode("ascii"), message, hashlib.sha256).hexdigest()
    response = JsonResponse(payload)
    if challenges:
        response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def home(request: HttpRequest, *, desktop_overview=False) -> HttpResponse:
    caps = capability_policy(request.user)
    verified = is_verified_enterprise_session(request)
    can_view_business = caps["business_data"]
    tasks = Task.objects.all()[:20] if can_view_business else Task.objects.none()
    products = Product.objects.select_related("task")[:50] if can_view_business else Product.objects.none()
    return render(request, "enterprise_portal/home.html", {
        **_registration_context(request, caps, tasks),
        "caps": caps,
        "products": products,
        "can_view_customers": caps["customer_data"],
        "can_view_quotations": caps["quotation_data"],
        "can_view_orders": caps["order_followup"],
        "can_view_workflows": verified and can_view_business_workflows(request.user),
        "can_view_trade_tasks": (
            not desktop_overview and verified and trade_member(request.user)
            and request.headers.get("Sec-Fetch-Site") not in {"cross-site", "same-site"}
            and active_assignments(request.user).exists()
        ),
        "can_view_deliveries": is_enterprise_owner(request.user),
        "desktop_overview": desktop_overview,
        "can_use_console": not desktop_overview and (caps["server_ops"] or (
            not request.user.groups.filter(name="工厂登记员").exists()
            and request.user.is_staff and request.user.has_perm("auth.view_user")
        )),
    })


@require_http_methods(["GET", "POST"])
@never_cache
def workbench_overview(request: HttpRequest) -> HttpResponse:
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path())
    if request.method == "POST":
        return create_entry(request, desktop_overview=True)
    caps = capability_policy(request.user)
    # batch_detail combines business_data and workflow access from this same role lookup.
    if caps["batch_detail"]:
        pending = Task.objects.filter(status="awaiting_confirmation").values(
            "id", "title", "status", "updated_at",
        ).annotate(
            product_count=Count("products"),
            # Match _batch_pending_error: only an empty list clears a product for review.
            missing_count=Count("products", filter=~Q(products__missing_fields=[])),
        ).order_by("-created_at")
        context = overview_context(
            pending.iterator(),
            batch_count=Task.objects.count(),
            product_count=Product.objects.count(),
            workflow_count=WorkflowTask.objects.count(),
        )
        # The notice and registration controls live outside the refreshed fragment.
        if "X-TradeLoom-Panel" not in request.headers:
            tasks = Task.objects.values("id", "title")[:20]
            context.update(_registration_context(request, caps, tasks))
        from .panel_snapshot import render_snapshot
        from .home_overview import owner_overview
        return render_snapshot(request, "workbench/home.html", "workbench/overview_snapshot.html", {
            **context,
            "business_embed": True,
            "enterprise_business_pane": True,
            "caps": caps,
            "desktop_overview": True,
            "entry_saved": (
                caps["records_read"] and caps["records_create"]
                and "X-TradeLoom-Panel" not in request.headers
                and consume_confirmation(request, key="overview-entry")
            ),
            "journey": owner_overview(request.user) if caps["workbook_requirement_read"] else None,
        })
    return home(request, desktop_overview=True)


@login_required
@require_GET
def records_api(request: HttpRequest) -> JsonResponse:
    caps = capability_policy(request.user)
    if not caps["records_read"]:
        return JsonResponse({"detail": "无权读取登记记录。"}, status=403)
    fields = ["id", "created_by__username", "factory_group__name", "body", "created_at"]
    if caps["business_data"]:
        fields.extend(["task_id", "task__title"])
    entries = _visible_entries(request.user).values(*fields)
    return JsonResponse({"results": list(entries[:100])})


@login_required
@permission_required("enterprise_portal.add_enterpriseentry", raise_exception=True)
@csrf_protect
@require_POST
def create_entry(request: HttpRequest, *, desktop_overview=False) -> HttpResponse:
    body = request.POST.get("body", "").strip()
    if not body or len(body) > 500:
        return JsonResponse({"detail": "内容须为 1 至 500 个字符。"}, status=400)
    task_id = request.POST.get("task_id", "").strip()
    task = None
    if task_id and not capability_policy(request.user)["business_data"]:
        return JsonResponse({"detail": "无权关联业务批次。"}, status=403)
    if task_id:
        task = Task.objects.filter(pk=task_id).first()
        if task is None:
            return JsonResponse({"detail": "所选业务记录不存在。"}, status=404)
    group_id = request.POST.get("factory_group", "").strip()
    factory_group = None
    if group_id:
        allowed = Group.objects.filter(pk=group_id, name__startswith="工厂:")
        if not _can_view_all(request.user):
            allowed = allowed.filter(pk__in=request.user.groups.values("pk"))
        factory_group = allowed.first()
        if factory_group is None:
            return JsonResponse({"detail": "无权将记录分配到该工厂组。"}, status=403)
    keys = request.POST.getlist("submission_id")
    values = {"task": task, "factory_group": factory_group, "body": body}
    if not keys:  # Older forms have no submission identity. Equal text can be intentional.
        EnterpriseEntry.objects.create(created_by=request.user, **values)
    else:
        if len(keys) != 1 or not re.fullmatch(r"[0-9a-f]{32}", keys[0]):
            return JsonResponse({"detail": "登记表单无效，请重新打开登记页。"}, status=400)
        entry, created = EnterpriseEntry.objects.get_or_create(
            created_by=request.user, submission_id=keys[0], defaults=values,
        )
        if not created and (entry.body != body or entry.task_id != getattr(task, "pk", None)
                            or entry.factory_group_id != getattr(factory_group, "pk", None)):
            return JsonResponse({"detail": "此表单已保存过不同的登记。请核对记录后重新打开登记页。"}, status=409)
    if desktop_overview and can_view_business_workflows(request.user):
        caps = capability_policy(request.user)
        if caps["business_data"] and caps["records_read"] and caps["records_create"]:
            return confirmed_redirect(request, request.path + "#record-log", key="overview-entry")
    return redirect("enterprise-workbench-overview" if desktop_overview else "enterprise-home")
