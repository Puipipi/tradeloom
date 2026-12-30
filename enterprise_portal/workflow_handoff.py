"""One-time continuation of a server-side workflow in another verified session."""
import re
import secrets
from datetime import timedelta

from django.db.models.functions import Now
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


@never_cache
@require_POST
@csrf_protect
def start(request, workflow_id):
    denied = workflow_access_denial(request)
    if denied is not None:
        return denied

    workflow = get_object_or_404(WorkflowTask.objects.only("id"), pk=workflow_id)
    code = secrets.token_urlsafe(16)
    WorkflowHandoff.objects.update_or_create(user=request.user, defaults={
        "workflow": workflow,
        "code_digest": _code_digest(request.user, code),
        "source_session_digest": _session_digest(request),
        "expires_at": timezone.now() + HANDOFF_LIFETIME,
    })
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
@sensitive_post_parameters("code")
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

    codes = request.POST.getlist("code")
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
