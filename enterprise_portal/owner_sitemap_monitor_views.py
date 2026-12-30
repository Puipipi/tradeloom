"""Owner-only opt-in, status, explicit check and rebind routes for sitemaps."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.db import transaction
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from .email_login import is_verified_enterprise_session
from .models import EnterpriseOwnerSitemapChangeEvent, EnterpriseOwnerSitemapReview
from .owner_sitemap_monitor import (SitemapFailure, accept_review_task, check, complete_review_task,
                                    projection, public_status, rebind, register, set_automatic_checks)
from .policy import is_enterprise_owner


def _owner_allowed(request):
    return is_verified_enterprise_session(request) and is_enterprise_owner(request.user)


@login_required
@never_cache
@csrf_protect
@require_POST
def page_review(request):
    if not _owner_allowed(request):
        return JsonResponse({"detail":"仅供已验证的企业老板使用。"}, status=403)
    from .site_page_review import inspect_page
    context = {}
    try:
        if (request.GET or set(request.POST)-{"csrfmiddlewaretoken"} or set(request.FILES)!={"page"}
                or len(request.FILES.getlist("page")) != 1):
            raise ValueError("请一次选择一个网页文件。")
        context["checks"] = inspect_page(request.FILES["page"])
    except ValueError as exc:
        context["error"] = str(exc)
    return render(request,"enterprise_portal/page_review.html",context,status=400 if "error" in context else 200)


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
        return redirect(f"/enterprise/console/panes/operations/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?sitemap_result=registered")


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
        return redirect(f"/enterprise/console/panes/operations/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?sitemap_result=checked")


@login_required
@csrf_protect
@require_POST
def automatic_checks(request, monitor_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图监控仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken", "enabled", "revision"} or request.FILES:
        return JsonResponse({"detail": "自动检查设置无效。"}, status=400)
    enabled = request.POST.get("enabled")
    revision = request.POST.get("revision", "")
    if enabled not in {"yes", "no"} or not revision.isascii() or not revision.isdecimal() or len(revision) > 20:
        return JsonResponse({"detail": "自动检查设置无效。"}, status=400)
    try:
        set_automatic_checks(request.user, monitor_id, enabled == "yes", int(revision))
    except SitemapFailure as exc:
        return redirect(f"/enterprise/console/panes/operations/?sitemap_result={exc.code}")
    result = "automatic_checks_enabled" if enabled == "yes" else "automatic_checks_disabled"
    return redirect(f"/enterprise/console/panes/operations/?sitemap_result={result}")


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
        return redirect(f"/enterprise/console/panes/operations/?sitemap_result={exc.code}")
    return redirect("/enterprise/console/panes/operations/?sitemap_result=rebound")


@login_required
@csrf_protect
@require_POST
def review_change(request, event_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图复核仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken", "disposition"} or request.FILES:
        return JsonResponse({"detail": "站点地图复核请求无效。"}, status=400)
    disposition = request.POST.get("disposition")
    if disposition not in {"reviewed", "dismissed"}:
        return JsonResponse({"detail": "站点地图复核状态无效。"}, status=400)
    with transaction.atomic():
        event = EnterpriseOwnerSitemapChangeEvent.objects.select_for_update().filter(
            owner=request.user, monitor__owner=request.user, pk=event_id,
        ).first()
        if event is None:
            return JsonResponse({"detail": "未找到此账号的站点地图变更。"}, status=404)
        review, _created = EnterpriseOwnerSitemapReview.objects.get_or_create(
            event=event, defaults={"disposition": disposition})
        if review.disposition != disposition:
            return JsonResponse({"detail": "此变更已记录相反的复核状态。"}, status=409)
    return redirect("/enterprise/console/panes/operations/?sitemap_result=review_recorded")


@login_required
@csrf_protect
@require_POST
def accept_change_task(request, event_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图复核任务仅供已验证的企业老板使用。"}, status=403)
    if set(request.POST) - {"csrfmiddlewaretoken"} or request.FILES:
        return HttpResponseBadRequest("站点地图复核任务请求无效。")
    try:
        _task, created = accept_review_task(request.user, event_id)
    except SitemapFailure as exc:
        if exc.code == "sitemap_event_not_found":
            return JsonResponse({"detail": "未找到此账号的站点地图变更。"}, status=404)
        return redirect(f"/enterprise/console/panes/operations/?sitemap_result={exc.code}")
    result = "task_accepted" if created else "task_acceptance_replayed"
    return redirect(f"/enterprise/console/panes/operations/?sitemap_result={result}")


@login_required
@csrf_protect
@require_POST
def complete_change_task(request, task_id):
    if not _owner_allowed(request):
        return JsonResponse({"detail": "站点地图复核任务仅供已验证的企业老板使用。"}, status=403)
    if (set(request.POST) - {"csrfmiddlewaretoken", "completion_note"} or request.FILES
            or len(request.POST.getlist("completion_note")) > 1):
        return HttpResponseBadRequest("站点地图复核完成请求无效。")
    try:
        _task, changed = complete_review_task(request.user, task_id, request.POST.get("completion_note", ""))
    except SitemapFailure as exc:
        if exc.code == "sitemap_task_not_found":
            return JsonResponse({"detail": "未找到此账号的站点地图复核任务。"}, status=404)
        return HttpResponseBadRequest("复核记录无效。")
    result = "task_completed" if changed else "task_completion_replayed"
    return redirect(f"/enterprise/console/panes/operations/?sitemap_result={result}")
