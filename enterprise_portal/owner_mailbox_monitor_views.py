"""Owner-only, CSRF-protected actions for an explicitly checked POP3S mailbox."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from .email_login import is_verified_enterprise_session
from .owner_mailbox_monitor import CheckFailure, bind_and_check, check, disconnect, projection, public_status
from .policy import is_enterprise_owner


def _owner_allowed(request):
    return is_verified_enterprise_session(request) and is_enterprise_owner(request.user)


@login_required
@never_cache
@require_GET
def status(request):
    if not _owner_allowed(request) or request.GET:
        return JsonResponse({"detail": "邮箱检查仅供已验证的企业老板使用。"}, status=403)
    response = JsonResponse({"monitor": public_status(projection(request.user))})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@never_cache
@csrf_protect
@require_POST
@sensitive_post_parameters("password", "username", "host", "port")
def bind(request):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "邮箱检查仅供已验证的企业老板使用。"}, status=403)
    allowed = {"csrfmiddlewaretoken", "host", "port", "username", "password", "confirm_rebind"}
    if (set(request.POST) - allowed or request.FILES
            or any(len(request.POST.getlist(key)) != 1 for key in ("host", "port", "username", "password"))
            or len(request.POST.getlist("csrfmiddlewaretoken")) > 1
            or len(request.POST.getlist("confirm_rebind")) > 1):
        return JsonResponse({"detail": "邮箱绑定请求无效。"}, status=400)
    try:
        bind_and_check(request.user, {"host": request.POST["host"], "port": request.POST["port"],
                                      "username": request.POST["username"], "password": request.POST["password"]},
                       confirm_rebind=request.POST.get("confirm_rebind") == "yes")
    except CheckFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?mailbox_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?mailbox_result=baseline_created")


@login_required
@never_cache
@csrf_protect
@require_POST
def check_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "邮箱检查仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return JsonResponse({"detail": "邮箱检查请求无效。"}, status=400)
    try:
        check(request.user, monitor_id)
    except CheckFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?mailbox_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?mailbox_result=checked")


@login_required
@never_cache
@csrf_protect
@require_POST
def disconnect_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "邮箱检查仅供已验证的企业老板使用。"}, status=403)
    if (set(request.POST) - {"csrfmiddlewaretoken", "expected_revision", "expected_binding_id", "confirm_disconnect"}
            or request.FILES
            or any(len(request.POST.getlist(key)) != 1 for key in
                   ("expected_revision", "expected_binding_id", "confirm_disconnect"))
            or len(request.POST.getlist("csrfmiddlewaretoken")) > 1):
        return JsonResponse({"detail": "断开邮箱请求无效。"}, status=400)
    revision_text = request.POST["expected_revision"]
    if len(revision_text) > 20 or not revision_text or any(char < "0" or char > "9" for char in revision_text):
        return JsonResponse({"detail": "断开邮箱请求无效。"}, status=400)
    try:
        result = disconnect(request.user, monitor_id,
                            expected_revision=int(revision_text),
                            expected_binding_id=request.POST["expected_binding_id"],
                            confirmed=request.POST["confirm_disconnect"] == "yes")
    except CheckFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?mailbox_result={exc.code}")
    return redirect(f"/enterprise/console/panes/operations/?mailbox_result={result['status']}")
