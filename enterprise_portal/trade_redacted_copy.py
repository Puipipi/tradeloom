"""Owner-requested local text copies. Only fixed labels and presence flags leave this view."""
import re
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_display import SECTIONS


_FIELDS = {
    "order": {"selected_order", "revision", "redacted_copy"},
    "overview": {"redacted_copy"},
}
_STAGES = tuple(item for _, items in SECTIONS for item in items)
_HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, noarchive",
}


def _summary(steps, scope):
    # Never serialize models, request fields, identifiers, timestamps or user-provided labels.
    kinds = set(steps.filter(kind__in=[key for key, _ in _STAGES])
                .order_by().values_list("kind", flat=True).distinct())
    overview = scope == "overview"
    lines = [
        "工作总览（脱敏副本）" if overview else "订单进度（脱敏副本）",
        ("各环节可能来自不同订单。" if overview else "") + "登记记录可能已修改或撤回，不代表完工、验收或结清。",
    ]
    lines.extend(label + "　" + ("有记录" if key in kinds else "暂无记录") for key, label in _STAGES)
    response = HttpResponse(("\r\n".join(lines) + "\r\n").encode("utf-8-sig"),
                            content_type="text/plain; charset=utf-8", headers=_HEADERS)
    response["Content-Disposition"] = f'attachment; filename="summary-{scope}.txt"'
    return response


def redacted_copy(request, part):
    """Called behind trade_page's verified-session, origin and CSRF checks."""
    scope = request.GET.get("redacted")
    if (request.method != "POST" or part not in ("operations", "shipping")
            or "X-TradeLoom-Panel" in request.headers or request.FILES
            or set(request.GET) != {"report", "redacted"} or request.GET.getlist("report") != ["display"]
            or scope not in _FIELDS or request.GET.getlist("redacted") != [scope]
            or set(request.POST) - {"csrfmiddlewaretoken"} != _FIELDS[scope]
            or any(len(values) != 1 for _, values in request.POST.lists())
            or request.POST["redacted_copy"] != scope or not can_view_business_workflows(request.user)):
        raise PermissionDenied
    if scope == "overview":
        if part != "operations":
            raise PermissionDenied
        return _summary(TradeStep.objects.filter(order__owner=request.user), scope)

    revision = request.POST["revision"]
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", revision):
        raise PermissionDenied
    try:
        key = UUID(request.POST["selected_order"])
    except ValueError:
        raise Http404 from None

    # Use the same order lock as step writers so a stale tab cannot export a newer state.
    with transaction.atomic():
        try:
            current = (TradeOrder.objects.select_for_update().values_list("revision", flat=True)
                       .get(pk=key, owner=request.user))
        except TradeOrder.DoesNotExist:
            raise Http404 from None
        if str(current) != revision:
            return HttpResponse("本单已更新，未生成副本。请返回订单并刷新，核对后重新下载。",
                                status=409, content_type="text/plain; charset=utf-8", headers=_HEADERS)
        return _summary(TradeStep.objects.filter(order_id=key), scope)
