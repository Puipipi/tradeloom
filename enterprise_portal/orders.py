"""Read-only enterprise portal entry to the existing order follow-up contract."""
from urllib.parse import urlencode

from django.contrib.auth import REDIRECT_FIELD_NAME
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from workbench import orders_api

from .email_login import is_verified_enterprise_session
from .models import TradeOrder
from .policy import can_view_business_workflows, capability_policy, is_enterprise_owner
from . import owner_po_drafts


@require_GET
@never_cache
def order_search(request, *, embedded=False):
    if not is_verified_enterprise_session(request):
        target = reverse("login")
        next_url = urlencode({REDIRECT_FIELD_NAME: request.get_full_path()})
        return redirect(f"{target}?{next_url}")
    caps = capability_policy(request.user)
    if not caps["order_followup"]:
        raise PermissionDenied
    if embedded:
        return render(request, "workbench/orders.html", {
            "business_embed": True,
            "enterprise_business_pane": True,
            "show_trade": caps["workbook_requirement_read"],
            "order_api_url": reverse("enterprise-orders-api"),
            "order_history_path": reverse("enterprise-workbench-orders"),
        })
    return render(request, "enterprise_portal/orders.html", {"caps": caps})


@require_GET
@never_cache
def order_api(request):
    if not is_verified_enterprise_session(request):
        response = JsonResponse({"ok": False, "error_code": "enterprise_session_required"}, status=401)
        response["Cache-Control"] = "no-store"
        return response
    if not capability_policy(request.user)["order_followup"]:
        response = JsonResponse({"ok": False, "error_code": "permission_denied"}, status=403)
        response["Cache-Control"] = "no-store"
        return response

    def local_order_url(number):
        # Match the operations pane's access and owner scope. Its order-only
        # GET resolves the current workflow phase and never opens a new form.
        if (request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}
                or not can_view_business_workflows(request.user)):
            return None
        pk = (TradeOrder.objects.filter(owner=request.user, number=number)
              .values_list("pk", flat=True).first())
        if pk is not None:
            return reverse("enterprise-trade-operations") + "?" + urlencode({"order": pk})
        return None

    response = orders_api.order_followup(request, local_order_url=local_order_url)
    response["Cache-Control"] = "no-store"
    return response


@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
def erpnext_status(request):
    if not is_verified_enterprise_session(request):
        return HttpResponse(status=401)
    if not is_enterprise_owner(request.user):
        return HttpResponse(status=403)
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        return HttpResponse(status=403)
    if request.GET:
        return HttpResponse(status=400)
    if request.method == "POST":
        return owner_po_drafts.status_post(request)
    return owner_po_drafts.status_get(request)
