"""Verified, owner-only Enterprise entry to the fixed ERPNext adapter contract."""
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from workbench.erpnext import api as erpnext_api

from .email_login import is_verified_enterprise_session
from .policy import is_enterprise_owner


def _denial(request):
    if not is_verified_enterprise_session(request):
        response = JsonResponse({"ok": False, "error_code": "enterprise_session_required"}, status=401)
    elif not is_enterprise_owner(request.user):
        response = JsonResponse({"ok": False, "error_code": "permission_denied"}, status=403)
    elif request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        response = JsonResponse({"ok": False, "error_code": "cross_site_request"}, status=403)
    else:
        return None
    response["Cache-Control"] = "no-store"
    return response


def _private(response):
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@require_GET
def records(request):
    denied = _denial(request)
    if denied:
        return denied
    if request.GET.get("doctype") != "Stock Entry":
        return _private(JsonResponse({"ok": False, "error_code": "invalid_arguments"}, status=422))
    return _private(erpnext_api.records(request))


@never_cache
@require_GET
def record(request):
    denied = _denial(request)
    if denied:
        return denied
    if request.GET.get("doctype") != "Stock Entry":
        return _private(JsonResponse({"ok": False, "error_code": "invalid_arguments"}, status=422))
    return _private(erpnext_api.record(request))


@never_cache
@require_POST
def po_drafts(request):
    denied = _denial(request)
    if denied:
        return denied
    return _private(erpnext_api.po_drafts(request, owner_id=request.user.pk))


@never_cache
@require_http_methods(["GET", "PUT"])
def po_draft_operation(request, operation_id):
    denied = _denial(request)
    if denied:
        return denied
    return _private(erpnext_api.po_draft_operation(request, operation_id, owner_id=request.user.pk))
