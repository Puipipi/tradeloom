"""Owner-only registration, projection and explicit check actions for DNS monitoring."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from .email_login import is_verified_enterprise_session
from .owner_dns_monitor import CheckFailure, check, owner_projection, public_status, rebind, register
from .policy import is_enterprise_owner


def _owner_allowed(request):
    return is_verified_enterprise_session(request) and is_enterprise_owner(request.user)


@login_required
@never_cache
@require_GET
def monitors(request):
    if not _owner_allowed(request) or request.GET:
        return JsonResponse({"detail": "DNS 监控仅供已验证的企业老板使用。"}, status=403)
    monitor, events = owner_projection(request.user)
    response = JsonResponse({"monitors": [] if monitor is None else [{
        **public_status(monitor), "events": [{"revision": event.revision,
            "summary": event.summary, "observed_at": event.observed_at}
            for event in events]}]})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@csrf_protect
@require_POST
def register_monitor(request):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "DNS 监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return JsonResponse({"detail": "注册请求无效。"}, status=400)
    register(request.user)
    return redirect("/enterprise/console/panes/operations/?dns_monitor_result=registered")


@login_required
@csrf_protect
@require_POST
def check_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "DNS 监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return JsonResponse({"detail": "检查请求无效。"}, status=400)
    try:
        check(request.user, monitor_id)
    except CheckFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?dns_monitor_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?dns_monitor_result=checked")


@login_required
@csrf_protect
@require_POST
def rebind_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "DNS 监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return JsonResponse({"detail": "重绑请求无效。"}, status=400)
    try:
        rebind(request.user, monitor_id)
    except CheckFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?dns_monitor_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?dns_monitor_result=rebound")
