"""Order-scoped, independent reconciliation. No change to the cash, PO or release records."""
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows, trade_member
from .trade_forms import SECTIONS, number
from .trade_reconciliation import LABELS, REVIEW, _order_ledger, effective_ledger


def payment_feedback(order, snapshot, user, limited):
    """Return only status and a deliberately shared correction note to the original recorder."""
    groups = snapshot["groups"]
    if not groups.get(REVIEW):
        return
    rows = {r.pk: r for r in groups["payment"] if not limited or r.actor_id == user.pk}
    for entry in _order_ledger(order, rows=snapshot["rows"])["payments"]:
        row = rows.get(entry["id"])
        if row and entry["history"]:
            row.business_status = entry["status"]
            if entry["status"] == LABELS["return"]:
                row.business_note = entry["history"][-1]["reason"]


def _authorize(order, user, limited):
    if limited:
        if not trade_member(user) or not order.assignments.filter(member=user, duty="reconcile").exists():
            raise PermissionDenied
    elif order.owner_id != user.pk or not can_view_business_workflows(user):
        raise PermissionDenied


def _allowed(row, user, limited):
    if row["verified"]:
        return ("withdraw",) if not limited or row["history"][-1]["actor_id"] == user.pk else ()
    if not row["eligible"] or row["actor_id"] == user.pk:
        return ()
    return ("verify",) if row["status"] == LABELS["return"] else ("verify", "return")


@transaction.atomic
def _save(request, order, limited):
    current = TradeOrder.objects.select_for_update().get(pk=order.pk)
    _authorize(current, request.user, limited)
    data = request.POST
    fields = {"action", "revision", "payment_id", "decision", "reason", "confirmed",
              "checked_amount", "csrfmiddlewaretoken"}
    if (request.FILES or set(data) - fields or any(len(v) != 1 for _, v in data.lists())
            or data.get("action") != REVIEW or data.get("confirmed") != "on"):
        raise PermissionDenied
    if data.get("revision") != str(current.revision):
        raise ValidationError("本单已更新，请重新核对原流水、分配及当前状态。")
    item = next((p for p in _order_ledger(current)["payments"] if str(p["id"]) == data.get("payment_id")), None)
    decision = data.get("decision")
    if not item or decision not in _allowed(item, request.user, limited):
        raise PermissionDenied
    reason = forms.CharField(max_length=180, error_messages={"required": "请填写核对依据或原因。"}).clean(data.get("reason"))
    if decision == "verify":
        checked = number("凭证金额", .000001).clean(data.get("checked_amount"))
        if checked != item["amount"]:
            raise ValidationError("核对金额与本单流水不符，请核实订单币种、分配额和原凭证。")
    elif data.get("checked_amount"):
        raise ValidationError("退回或撤销时请清空核对金额。")
    TradeStep.objects.create(order=current, actor=request.user, kind=REVIEW, details={
        "payment_id": item["id"], "decision": decision, "reason": reason,
        "basis": item["basis"], "revision": current.revision,
        "checked_amount": str(item["amount"]) if decision == "verify" else None,
    })
    current.revision += 1
    current.save(update_fields=["revision", "updated"])
    return item["id"]


def reconciliation(request, order, limited, tabs):
    """Called after trade_page has verified session, CSRF, order visibility and duty."""
    if (set(request.GET) - {"order", "tab", "list_q", "list_page", "erp_return"}
            or any(len(v) != 1 for _, v in request.GET.lists())):
        raise PermissionDenied
    _authorize(order, request.user, limited)
    from .erp_context import queue_navigation
    navigation = {"limited": limited}
    queue_navigation(request, navigation)
    target = f"{request.path}?order={order.pk}&tab=reconcile" + navigation.get("erp_suffix", "")
    warning = ""
    if request.method == "POST":
        if request.GET.get("tab") != "reconcile":
            raise PermissionDenied
        try:
            ref = _save(request, order, limited)
        except ValidationError as exc:
            warning = " ".join(exc.messages)
            order.refresh_from_db()
            _authorize(order, request.user, limited)
        else:
            return redirect(f"{target}#payment-{ref}")
    ledger = effective_ledger(order)
    today = timezone.localdate()
    for p in ledger["payments"]:
        p["allowed"] = _allowed(p, request.user, limited)
        p["own"] = p["actor_id"] == request.user.pk
        p["carried"] = p["eligible"] and not p["verified"] and p["day"] < today.replace(day=1)
    ledger["payments"].sort(key=lambda p: (p["verified"], not p["eligible"], p["day"] or today, p["id"]))
    return render(request, "enterprise_portal/trade_reconciliation.html", {
        "ledger": ledger, "ar": ledger["ar"], "today": today, "warning": warning, "limited": limited,
        **navigation, "number": order.number, "order_id": order.pk, "target": target,
        "tabs": [(k, "应收应付核销" if k == "reconcile" else SECTIONS[k][0]) for k in tabs],
    }, status=409 if warning else 200)
