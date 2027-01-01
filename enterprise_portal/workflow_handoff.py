"""One-time continuation of a server-side workflow in another verified session."""
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models.functions import Now
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from workbench.models import WorkflowTask

from .business_workflows import workflow_access_denial
from .email_login import fingerprint
from .models import WorkflowHandoff


HANDOFF_LIFETIME = timedelta(minutes=5)
CODE_PATTERN = re.compile(r"[A-Za-z0-9_-]{22}")


def _code_digest(user, code):
    return salted_hmac("enterprise-workflow-handoff", f"{fingerprint(user)}:{code}").hexdigest()


def _session_digest(request):
    return salted_hmac("enterprise-workflow-handoff-origin", request.session.session_key).hexdigest()


def _handoff_form(request, *fields):
    # Neither action submits a draft, chooses a second target or records a decision.
    if request.content_type not in ("application/x-www-form-urlencoded", "multipart/form-data"):
        return not request.content_type and not request.body
    return not request.FILES and set(request.POST) <= {"csrfmiddlewaretoken", *fields}


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
def start(request, workflow_id):
    denied = workflow_access_denial(request)
    if denied is not None:
        return denied

    if not _handoff_form(request):
        return HttpResponseBadRequest("请从原工作流单独生成接力码。")

    # Replace only the handoff this request observed. A concurrent issue or
    # receipt wins over a delayed sender, even for two plans with the same title.
    slot = WorkflowHandoff.objects.filter(user=request.user)
    state = slot.values("pk", "workflow_id", "code_digest", "source_session_digest", "expires_at")
    observed = state.first()
    code = secrets.token_urlsafe(16)
    with transaction.atomic():
        workflow = get_object_or_404(WorkflowTask.objects.select_for_update().only("id"), pk=workflow_id)
        values = {
            "workflow": workflow,
            "code_digest": _code_digest(request.user, code),
            "source_session_digest": _session_digest(request),
            "expires_at": timezone.now() + HANDOFF_LIFETIME,
        }
        if observed is None:
            _, saved = WorkflowHandoff.objects.get_or_create(user=request.user, defaults=values)
        else:
            # Compare timestamps as datetimes. The database clock used on
            # receipt need not have the same precision as the issuing clock.
            saved = state.select_for_update().first() == observed
            if saved:
                slot.update(**values)
        if not saved:
            return HttpResponse("接力状态已变化。请返回原工作流核对后再生成接力码。", status=409)
        # A failure to render the new code must not invalidate the old one.
        return render(request, "enterprise_portal/workflow_handoff.html", {
            "code": code, "workflow_id": workflow.pk,
        })


def _is_html_receiver_form(request):
    # The receiver uses the default form encoding. A wildcard alone also matches API clients.
    if request.content_type != "application/x-www-form-urlencoded" or not request.accepted_types:
        return False
    preferred = request.accepted_types[0]
    return (preferred.main_type, preferred.sub_type) == ("text", "html")


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
@sensitive_post_parameters()
def receive(request):
    denied = workflow_access_denial(request)
    if denied is not None:
        if denied.status_code == 403 and (request.method == "GET" or _is_html_receiver_form(request)):
            return render(request, "enterprise_portal/portal_access_denied.html", {
                "reason": "无权读取业务工作流。",
            }, status=403)
        return denied

    template = "enterprise_portal/workflow_handoff.html"
    if request.method == "GET":
        return render(request, template)

    codes = request.POST.getlist("code") if _handoff_form(request, "code") else []
    code = codes[0].strip() if len(codes) == 1 else ""
    if CODE_PATTERN.fullmatch(code):
        pending = WorkflowHandoff.objects.filter(
            user=request.user, code_digest=_code_digest(request.user, code),
        ).exclude(source_session_digest=_session_digest(request))
        workflow_id = pending.values_list("workflow_id", flat=True).first()
        # A delayed request can have an earlier clock than the winner. Retire
        # the matching code in the same write instead of relying on time alone.
        if workflow_id is not None and pending.filter(
            workflow_id=workflow_id, expires_at__gt=Now(),
        ).update(expires_at=Now(), code_digest=""):
            return redirect("enterprise-workflow-detail", workflow_id=workflow_id)

    return render(request, template, {"invalid": True}, status=400)
