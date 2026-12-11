"""Owner-only opt-in, status, explicit check and rebind routes for sitemaps."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from .email_login import is_verified_enterprise_session
from .owner_sitemap_monitor import SitemapFailure, check, projection, public_status, rebind, register
from .policy import is_enterprise_owner


def _owner_allowed(request):
    return is_verified_enterprise_session(request) and is_enterprise_owner(request.user)


@login_required
@never_cache
@require_GET
def monitors(request):
    if not _owner_allowed(request) or request.GET:
        return JsonResponse({"detail": "站点地图监控仅供已验证的企业老板使用。"}, status=403)
    monitor, events = projection(request.user)
    response = JsonResponse({"monitors": [] if monitor is None else [{
        **public_status(monitor), "events": [{"revision": event.revision, "summary": event.summary,
                                              "observed_at": event.observed_at} for event in events]}]})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@csrf_protect
@require_POST
def register_monitor(request):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken", "site_origin"} or request.FILES:
        return JsonResponse({"detail": "站点注册请求无效。"}, status=400)
    try:
        register(request.user, request.POST.get("site_origin", ""))
    except SitemapFailure as exc:
        return redirect(f"/enterprise/console/panes/assistant/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/assistant/?sitemap_result=registered")


@login_required
@csrf_protect
@require_POST
def check_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return JsonResponse({"detail": "站点检查请求无效。"}, status=400)
    try:
        check(request.user, monitor_id)
    except SitemapFailure as exc:
        return redirect(f"/enterprise/console/panes/assistant/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/assistant/?sitemap_result=checked")


@login_required
@csrf_protect
@require_POST
def rebind_monitor(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图监控仅供已验证的企业老板使用。"}, status=403)
    if (set(request.POST) - {"csrfmiddlewaretoken", "site_origin", "confirm"} or request.FILES
            or request.POST.get("confirm") != "yes"):
        return JsonResponse({"detail": "重绑必须由企业老板明确确认。"}, status=400)
    try:
        rebind(request.user, monitor_id, request.POST.get("site_origin", ""))
    except SitemapFailure as exc:
        return redirect(f"/enterprise/console/panes/assistant/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/assistant/?sitemap_result=rebound")
