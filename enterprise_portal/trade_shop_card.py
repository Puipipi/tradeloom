"""One dated workshop reference. No source documents or private seal details."""
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils.crypto import salted_hmac

from .models import TradeOrder
from .trade_logic import show, state
from .trade_samples import proof_points
from .trade_support import blocked, stopped_resources
from .trade_workshop_images import image_context


def shop_card(request, order, limited, today):
    query = request.GET
    if (query["card_day"] != today.isoformat() or query["card_revision"] != str(order.revision)):
        return HttpResponse("任务日期或版本已变，请返回日报重新打开。", status=409)
    snapshot = state(order)
    if not snapshot["approved"] or snapshot["released"] or snapshot["shipment"] in ("已出运", "已交提单副本"):
        return HttpResponse("本版生产任务不可用，请向负责人核对。", status=409)
    key = query["shop_card"]
    plan = snapshot["plans"].get(key)
    if not plan:
        raise Http404
    image_context(order, snapshot, False)
    image = getattr(plan, "workshop_image", None)
    d = plan.details
    proof = snapshot["proofs"].get(d["item"])
    checks = [text for _, text in proof_points(proof)] if proof else []
    daily = int(d["machines"]) * Decimal(d["rate"])
    stopped = blocked(plan, stopped_resources(order.owner_id))
    current = TradeOrder.objects.filter(pk=order.pk, revision=order.revision)
    if limited:
        current = current.filter(assignments__member=request.user, assignments__duty="report")
    else:
        current = current.filter(owner=request.user)
    if not current.exists():
        raise PermissionDenied
    marker = salted_hmac("workshop.card", repr((request.user.pk, order.pk, order.revision, key,
                                                today, image, stopped)), algorithm="sha256").hexdigest()
    response = render(request, "enterprise_portal/trade_shop_card.html", {
        "number": order.number, "order_id": str(order.pk), "revision": order.revision,
        "tab": query["tab"], "today": today, "key": key, "marker": marker, "d": d,
        "plan": plan, "image": image, "checks": checks, "stopped": stopped,
        "daily": show(daily), "low": show(daily * Decimal("0.9")), "high": show(daily * Decimal("1.1")),
        "gap": max(0, plan.target_today - plan.done_today),
    })
    response["X-Shop-Card"] = marker
    response["Cache-Control"] = "private, no-store"
    return response
