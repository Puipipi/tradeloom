"""Opt-in automation. Only signed-in desktops can claim work for their own owner."""
from copy import copy
import datetime
import re
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse, HttpResponseForbidden
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from . import owner_mailbox_monitor as mailbox
from .email_login import is_verified_enterprise_session
from .local_owner import LOCAL_OWNER
from .models import DotRule, DotRun, EnterpriseOwnerMailboxMonitor, hex_uuid
from .policy import can_view_business_workflows, ui_policy_snapshot

ROLES = {"center": "中心助手", "user-profile": "资料助手", "product": "商品助手",
         "order-production": "订单跟进助手", "delivery": "交付助手"}
ACK_TIMEOUT = datetime.timedelta(minutes=5)
STATES = {"pending": "等待工作台", "sending": "等待确认，请勿重复执行", "queued": "已加入助手队列",
          "not_sent": "未送达，请核对助手后重试", "unconfirmed": "结果不确定，请先核对会话",
          "notified": "已提醒", "cancelled": "已取消"}


def _owner(request):
    return is_verified_enterprise_session(request) and can_view_business_workflows(request.user)


def _binding(user):
    return EnterpriseOwnerMailboxMonitor.objects.filter(owner=user).values_list("binding_id", flat=True).first() or ""


def mail_alert(sender, subject):
    subject = " ".join(subject.split())[:120] or "没有主题"
    match = subject.casefold()
    if any(w in match for w in ("payment", "bank", "iban", "wire transfer", "付款", "收款", "账户", "账号", "汇款")):
        tip = "可能涉及资金。请通过已知渠道独立核实，勿凭邮件更改收款信息。"
    elif any(w in match for w in ("quote", "price", "rfq", "报价", "询价")):
        tip = "可能有新询价，会影响报价时限。先核对规格、数量和交期，再准备报价。"
    elif any(w in match for w in ("delay", "shipping", "shipment", "船期", "交货", "出运", "延期")):
        tip = "可能涉及交期变化。请核对订单、库存和船期，再决定是否调整计划。"
    else:
        tip = "命中了你关注的发件人。请打开原邮件核对需求和回复期限。"
    return f"来信显示为 {sender}，主题《{subject}》。{tip} 仅依据邮件头，身份未核实。"


def record_mail(owner, binding_id, sender, subject, fingerprint):
    if not binding_id or not can_view_business_workflows(owner):
        return
    rules = DotRule.objects.select_for_update().filter(
        owner=owner, kind="mail", binding_id=binding_id, sender__iexact=sender, enabled=True)
    for rule in rules:
        DotRun.objects.get_or_create(rule=rule, event=fingerprint, defaults={"summary": mail_alert(rule.sender, subject)})


def _active_rules(user, binding):
    usable = Q(kind="daily")
    if binding:
        usable |= Q(kind="mail", binding_id=binding)
    return DotRule.objects.filter(usable, owner=user, enabled=True)


def _scheduled_today(rule, local):
    return rule.kind == "daily" and rule.clock is not None and rule.activated <= local.replace(
        hour=rule.clock.hour, minute=rule.clock.minute, second=0, microsecond=0)


def _duplicate(rules, role, clock, prompt):
    return rules.filter(enabled=True, kind="daily", role=role, clock=clock, prompt=prompt).exists()


def _single_command(request, allowed):
    # A receipt must never double as a claim or as permission for a manual retry.
    return (not request.FILES and set(request.POST) <= allowed | {"csrfmiddlewaretoken"}
            and all(len(values) == 1 for _, values in request.POST.lists()))


@transaction.atomic
def _change(request):
    user, data = request.user, request.POST
    # Two signed-in desktops may submit the same rule before either sees it.
    get_user_model().objects.select_for_update().only("pk").get(pk=user.pk)
    rules = DotRule.objects.filter(owner=user)
    binding = _binding(user)
    active = _active_rules(user, binding)
    action = data.get("action")
    if action in ("pause", "resume", "retry", "skip_today", "cancel_once"):
        rule = rules.select_for_update().filter(pk=data.get("id")).first()
        if not rule:
            return "找不到这条规则。"
        if rule.kind == "mail" and action != "pause" and (not binding or rule.binding_id != binding):
            return "邮箱已更换，请新建规则。"
        if action in ("skip_today", "cancel_once"):
            local = timezone.localtime()
            today = local.date().isoformat()
            if not rule.enabled:
                return "规则已暂停，请刷新记录。"
            if action == "skip_today":
                if data.get("day") != today or not _scheduled_today(rule, local):
                    return "日期或计划已变化，请刷新后再操作。"
                run, created = rule.runs.get_or_create(event=today,
                    defaults={"summary": rule.prompt[:180], "status": "cancelled"})
                if created or run.status == "cancelled":
                    return ""
                # An old skip form must not withdraw a newer, explicit retry.
                target = rule.runs.filter(pk=run.pk, retry_receipt__isnull=True)
            else:
                target = rule.runs.filter(pk=data.get("run"), retry_receipt=data.get("attempt") or None)
                if rule.kind == "daily":
                    target = target.filter(event=today)
            if not target.filter(status__in=("pending", "not_sent")).update(status="cancelled"):
                return "任务已被领取、已过期或状态已变，未撤回。请刷新记录核对。"
            return ""
        if action == "retry":
            retry = rule.runs.filter(pk=data.get("run"), status="not_sent", rule__enabled=True,
                                     retry_receipt=data.get("attempt") or None)
            if rule.kind == "daily":
                retry = retry.filter(event=timezone.localdate().isoformat())
            if not retry.update(status="pending", claimed=None, retry_receipt=hex_uuid()):
                return "任务已过期或状态已变，请查看“最近任务与提醒”。"
            return ""
        if rule.enabled == (action == "resume"):
            return ""
        rule.enabled = action == "resume"
        if rule.enabled and active.count() >= 40:
            return "最多同时启用 40 条规则。"
        if rule.enabled and rule.kind == "daily" and _duplicate(rules, rule.role, rule.clock, rule.prompt):
            return "同一助手在这个时间已有相同任务。"
        if rule.enabled and rule.kind == "mail" and active.filter(kind="mail", sender__iexact=rule.sender).exists():
            return "此发件人已在关注中。"
        rule.activated = timezone.now()
        rule.save(update_fields=["enabled", "activated"])
        rule.runs.filter(status="pending").update(status="cancelled")
        return ""
    if active.count() >= 40:
        return "最多同时启用 40 条规则。"
    if action == "daily":
        role, prompt = data.get("role"), data.get("prompt", "").strip()
        try:
            clock = datetime.datetime.strptime(data.get("clock", ""), "%H:%M").time()
        except ValueError:
            return "请选择执行时间。"
        if role not in ROLES or not 1 <= len(prompt) <= 1000:
            return "请选择助手并填写 1 至 1000 字的任务。"
        if _duplicate(rules, role, clock, prompt):
            return "同一助手在这个时间已有相同任务。"
        DotRule.objects.create(owner=user, kind=action, clock=clock, prompt=prompt, role=role)
    elif action == "mail":
        sender = data.get("sender", "").strip().lower()
        try:
            validate_email(sender)
        except ValidationError:
            return "请填写一个完整的发件人邮箱。"
        if not binding or len(sender) > 254:
            return "请先连接邮箱并核对发件人。"
        if active.filter(kind="mail", sender__iexact=sender).exists():
            return "此发件人已在关注中。"
        DotRule.objects.create(owner=user, kind=action, sender=sender, binding_id=binding)
    else:
        return "操作无效。"
    return ""


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def automation(request):
    if not _owner(request):
        return HttpResponseForbidden()
    recent = DotRun.objects.filter(rule__owner=request.user).select_related("rule").order_by("-created", "-pk")
    pages = Paginator(recent, 30)
    number = request.GET.get("runs_page")
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if "retry" in request.POST.getlist("action") and not _single_command(
                request, {"action", "id", "run", "attempt"}):
            error = "重试请求包含重复或多余的字段，未重试。请刷新记录后再操作。"
        else:
            error = _change(request)
        if action in ("retry", "cancel_once", "skip_today"):
            # The row keeps its original creation time on retry. Find it even if the page has shifted.
            key = {"event": request.POST.get("day")} if action == "skip_today" else {"pk": request.POST.get("run")}
            target = recent.filter(rule_id=request.POST.get("id"), **key).values("pk", "created").first()
            if target:
                ahead = recent.filter(Q(created__gt=target["created"]) |
                                      Q(created=target["created"], pk__gt=target["pk"])).count()
                number = ahead // pages.per_page + 1
                if not error:
                    return redirect(f"{reverse('enterprise-dot')}?runs_page={number}#dot-run-{target['pk']}")
        if not error:
            return redirect("enterprise-dot")
    binding = _binding(request.user)
    rules = DotRule.objects.filter(owner=request.user).order_by("-activated")
    run_page = pages.get_page(number)
    local = timezone.localtime()
    today = local.date().isoformat()
    handled = set(DotRun.objects.filter(rule__owner=request.user, rule__kind="daily",
                                        event=today).values_list("rule_id", flat=True))
    history = []
    for run in run_page:
        daily = run.rule.kind == "daily"
        expired = daily and run.event < today and run.status in ("pending", "not_sent")
        state = "已过期，不再补发" if expired else STATES[run.status]
        # With every rule paused no desktop polls. Report the same timeout on
        # refresh without changing delivery state or retrying on a GET.
        timed_out = run.status == "sending" and (not run.claimed or run.claimed < local - ACK_TIMEOUT)
        if timed_out or run.status == "unconfirmed":
            state = STATES["unconfirmed"] if daily else "未确认是否弹出提醒，请核对原邮件"
        elif not daily and run.status == "not_sent":
            state = "系统提醒未送达，请核对系统通知后重试"
        if run.status == "not_sent" and not expired and not run.rule.enabled:
            state = "未送达，规则已暂停"
        title = ROLES.get(run.rule.role) if daily else "来信提醒"
        disconnected = not daily and (not binding or run.rule.binding_id != binding)
        if disconnected and run.status in ("pending", "not_sent"):
            state = "原邮箱已断开，不再提醒"
        # A clock correction can put a recorded event ahead of today's local date.
        # Match the same-day restriction in _change for both daily actions.
        if daily and run.event > today and run.rule.enabled and run.status in ("pending", "not_sent"):
            state = ("未送达" if run.status == "not_sent" else "等待工作台") + "，请核对计划日期和当前日期"
        actionable = run.rule.enabled and not disconnected and (not daily or run.event == today)
        retry = actionable and run.status == "not_sent"
        cancel = actionable and run.status in ("pending", "not_sent")
        history.append((run, state, title, retry, cancel))
    return render(request, "enterprise_portal/dot.html", {
        # _owner already verified the active session. This flag selects help text only.
        "is_local_owner": LOCAL_OWNER in request.session,
        "monitor": EnterpriseOwnerMailboxMonitor.objects.filter(owner=request.user).first(),
        "error": error, "connected": bool(binding), "roles": ROLES.items(),
        "today": today,
        "rules": [(r, ROLES.get(r.role), r.kind == "mail" and r.binding_id != binding,
                   r.enabled and r.pk not in handled and _scheduled_today(r, local)) for r in rules],
        "runs": history, "run_page": run_page,
    })


def check_mail(user, now, *, still_current=None):
    binding = _binding(user)
    if not binding:
        return
    with transaction.atomic():
        rules = DotRule.objects.select_for_update().filter(owner=user, kind="mail", enabled=True, binding_id=binding)
        if not any(not r.next_check or r.next_check <= now for r in rules):
            return
        rules.update(next_check=now + datetime.timedelta(minutes=2))
    monitor = EnterpriseOwnerMailboxMonitor.objects.filter(owner=user, binding_id=binding).first()
    if monitor:
        try:
            mailbox.check(user, monitor.pk, still_current=still_current)
        except mailbox.CheckFailure:
            return "邮箱检查失败，请在运营管理中核对连接。"


def _ready_pending(user, local, binding):
    # A pending row may outlive its mailbox or a backwards wall-clock correction.
    ready = Q(rule__kind="daily", event=local.date().isoformat(), rule__clock__lte=local.time())
    if binding:
        ready |= Q(rule__kind="mail", rule__binding_id=binding)
    return DotRun.objects.filter(ready, rule__owner=user, rule__enabled=True, status="pending")


@transaction.atomic
def claim(user, now):
    local = timezone.localtime(now)
    # If a desktop exits between claiming and acknowledging, do not deliver twice.
    DotRun.objects.filter(rule__owner=user, status="sending",
                          claimed__lt=now - ACK_TIMEOUT).update(status="unconfirmed")
    rules = DotRule.objects.select_for_update().filter(owner=user, enabled=True)
    for rule in rules.filter(kind="daily", clock__lte=local.time()).order_by("pk"):
        if _scheduled_today(rule, local):
            DotRun.objects.get_or_create(rule=rule, event=local.date().isoformat(), defaults={"summary": rule.prompt[:180]})
    binding = _binding(user)
    # Retire stale work independently of the order of equal-timestamp rows.
    stale_mail = Q(rule__kind="mail")
    if binding:
        stale_mail &= ~Q(rule__binding_id=binding)
    stale = Q(rule__kind="daily", event__lt=local.date().isoformat()) | stale_mail
    DotRun.objects.filter(stale, rule__owner=user, rule__enabled=True, status="pending").update(status="cancelled")
    run = _ready_pending(user, local, binding).select_for_update().select_related("rule").order_by("created", "id").first()
    if run is not None:
        rule = run.rule
        run.status, run.claimed = "sending", now
        run.save(update_fields=["status", "claimed"])
        job = {"id": run.retry_receipt or run.pk, "kind": rule.kind, "role": rule.role,
               "text": run.summary if rule.kind == "mail" else rule.prompt}
        if rule.kind == "mail":
            # One local event, even when a Windows notification is retried.
            job["mail_id"] = run.pk
        return job
    return None


@transaction.atomic
def _accept_receipt(user, receipt, status, now):
    # Run IDs and retry tokens are unique separately. Resolve before filtering
    # by state so even a closed run's replay cannot settle a different root.
    try:
        run = (DotRun.objects.select_for_update(of=("self",)).select_related("rule")
               .only("pk", "retry_receipt", "status", "claimed", "rule__kind")
               .get(Q(pk=receipt) | Q(retry_receipt=receipt), rule__owner=user))
    except (DotRun.DoesNotExist, DotRun.MultipleObjectsReturned):
        return False
    if ((run.retry_receipt or run.pk) != receipt or run.status != "sending"
            or not run.claimed or run.claimed < now - ACK_TIMEOUT):
        return False
    if ((status == "queued" and run.rule.kind != "daily")
            or (status == "notified" and run.rule.kind != "mail")):
        return False
    run.status = status
    run.save(update_fields=["status"])
    return True


def _desktop_allowed(request):
    return _owner(request) and request.headers.get("X-TradeLoom-Revision") == ui_policy_snapshot(request.user)["ui_revision"]


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def desktop(request):
    if not _desktop_allowed(request):
        return JsonResponse({"ok": False}, status=403)
    user = request.user
    if request.method == "GET":
        return JsonResponse({"token": get_token(request), "enabled": _active_rules(user, _binding(user)).exists()})
    action = request.POST.get("action")
    fields = {"action", "id", "status"} if action == "ack" else {"action"}
    if request.GET or not _single_command(request, fields):
        return JsonResponse({"ok": False}, status=400)
    if action == "claim":
        # Never hold up a due task on the (potentially slow) mailbox connection.
        now = timezone.now()
        job = claim(user, now)
        if job or not DotRule.objects.filter(owner=user, kind="mail", enabled=True).exists():
            return JsonResponse({"job": job, "warning": None})

        def still_current():
            # The mailbox wait can span a role change. A fresh user also drops
            # Django's permission cache without changing the request principal.
            current = copy(request)
            current.user = get_user_model().objects.filter(pk=user.pk).first()
            return current.user is not None and _desktop_allowed(current)

        warning = check_mail(user, now, still_current=still_current)
        # A timeout can also cross a due time. Do not reserve a job the
        # out-of-date workbench must refuse and can never safely replay.
        if not still_current():
            return JsonResponse({"ok": False}, status=403)
        return JsonResponse({"job": claim(user, timezone.now()), "warning": warning})
    if action == "ack":
        status = request.POST.get("status")
        if status in ("not_sent", "unconfirmed", "queued", "notified"):
            receipt = request.POST.get("id", "")
            if not re.fullmatch(r"[0-9a-f]{32}", receipt):
                return JsonResponse({"ok": False}, status=400)
            now = timezone.now()
            accepted = _accept_receipt(user, receipt, status, now)
            # The next claim still checks dates, mailbox binding and ownership
            # under its own lock. Never reserve a second task with this receipt.
            more = accepted and status in ("queued", "notified") and _ready_pending(
                user, timezone.localtime(now), _binding(user)
            ).exists()
            return JsonResponse({"ok": accepted, "more": more})
    return JsonResponse({"ok": False}, status=400)
