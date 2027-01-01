"""Order-bound human delivery review. Never send, schedule, change the due date or release goods."""
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .email_login import is_verified_enterprise_session
from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_buyer import buyer_boundary
from .trade_logic import state
from .trade_quote import linked_source

KIND = "delivery_decision"
SALT = "enterprise.trade.delivery-decision.v1"
LABELS = {
    "proposed": "仅有预计日期，未记录人工确认",
    "confirmed": "负责人已确认交期方案",
    "withdrawn": "负责人已撤回交期方案",
    "review": "原决定与当前资料不符，待重新核对",
}


def _basis(order, groups):
    return {
        "due": order.due.isoformat(),
        "buyer_change": buyer_boundary(groups, include_first=True),
        "quote_revision": str(order.quote_revision_id or ""),
        "tier": order.quote_tier,
    }


def delivery_status(order, groups):
    """Only a recorded owner decision on the schedule. It never attests delivery."""
    records = groups.get(KIND, ())
    if not records:
        return "proposed"
    row = records[-1]
    data = row.details
    previous = records[-2] if len(records) > 1 else None
    if (row.order_id == order.pk and row.actor_id == order.owner_id and row.kind == KIND
            and isinstance(data, dict) and type(data.get("reviewed_revision")) is int
            and 0 <= data["reviewed_revision"] < order.revision
            and "prior" in data and data["prior"] == (previous.pk if previous else None)
            and (previous is None or (type(data["prior"]) is int and previous.order_id == order.pk
                                      and previous.kind == KIND and previous.pk < row.pk))
            and (data.get("decision") != "withdrawn" or (previous and previous.actor_id == order.owner_id
                 and isinstance(previous.details, dict) and previous.details.get("decision") == "confirmed"
                 and previous.details.get("basis") == data.get("basis")))
            and data.get("basis") == _basis(order, groups)
            and data.get("decision") in ("confirmed", "withdrawn")):
        return data["decision"]
    return "review"


def _authorize(request):
    if (not is_verified_enterprise_session(request) or not can_view_business_workflows(request.user)
            or request.headers.get("Sec-Fetch-Site") in {"same-site", "cross-site"}):
        raise PermissionDenied


def _page(request, order, snapshot, *, error="", status=200):
    groups = snapshot["groups"]
    current = delivery_status(order, groups)
    history = groups.get(KIND, ())
    release = groups.get("release", ())
    data = {
        "order": order, "source": linked_source(order), "release": release[-1] if release else None,
        "state_label": LABELS[current], "history": reversed(history), "error": error,
        "withdraw": current == "confirmed", "previous": history[-1] if history else None,
    }
    if not release and not error:
        data["ticket"] = signing.dumps(_review(order, groups), salt=SALT)
    return render(request, "enterprise_portal/trade_decisions.html", data, status=status)


def _review(order, groups):
    history = groups.get(KIND, ())
    return {
        "owner": str(order.owner_id), "order": str(order.pk), "revision": order.revision,
        "basis": _basis(order, groups), "prior": history[-1].pk if history else None,
        "decision": "withdrawn" if delivery_status(order, groups) == "confirmed" else "confirmed",
    }


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def delivery_decision(request, order_id):
    _authorize(request)
    if request.GET or request.FILES:
        return HttpResponseBadRequest("请从当前业务单打开交期决定。")
    own = TradeOrder.objects.filter(owner=request.user)
    if request.method == "GET":
        order = get_object_or_404(own, pk=order_id)
        return _page(request, order, state(order))

    post = request.POST
    if (set(post) - {"csrfmiddlewaretoken", "ticket", "confirm"} or len(post.getlist("ticket")) != 1
            or post.getlist("confirm") != ["on"]):
        return HttpResponseBadRequest("本次未保存。请返回业务单，重新核对并勾选本人确认。")
    try:
        reviewed = signing.loads(post["ticket"], salt=SALT)
    except signing.BadSignature:
        return HttpResponseBadRequest("本次未保存。请从业务单重新打开交期决定。")
    with transaction.atomic():
        order = get_object_or_404(own.select_for_update(), pk=order_id)
        _authorize(request)
        snapshot = state(order)
        expected = _review(order, snapshot["groups"])
        if snapshot["released"] or reviewed != expected:
            return _page(request, order, snapshot, status=409,
                         error="单据或决定已变更，或本次确认不适用于该单。本次未保存，请核对最新记录。")
        TradeStep.objects.create(order=order, actor=request.user, kind=KIND, details={
            "decision": expected["decision"], "basis": expected["basis"],
            "reviewed_revision": expected["revision"], "prior": expected["prior"],
        })
        order.revision += 1
        order.save(update_fields=["revision", "updated"])
    return redirect(reverse("enterprise-trade-delivery-decision", args=[order.pk]))
