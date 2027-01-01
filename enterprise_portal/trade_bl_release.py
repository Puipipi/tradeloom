"""Owner B/L handoff. Record human actions only, never initiate collection or release."""
from datetime import date
from decimal import Decimal, DecimalException

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone


UNAVAILABLE = "暂时无法核实本单的银行到账核销记录，请重新读取并核对后再放单。"
PENDING = "请先逐笔核销银行到账和退款，再核对合同余额。"
HOLD = "销售红字依据或退款分配待核对，暂不可按余额催收或放单。"


def _basis(snapshot):
    """Read the verified reduction once. The snapshot balance is already net."""
    from .trade_logic import contract_total

    if "adjustments" not in snapshot:  # Legacy snapshots have no credit authority.
        return None
    effects = snapshot["adjustments"]
    credit = effects.get("ar") if isinstance(effects, dict) else None
    if (not isinstance(credit, Decimal) or not credit.is_finite() or credit < 0
            or effects.get("ar_hold") is not False):
        raise ValidationError(HOLD)
    if not credit:
        return None
    gross = contract_total(snapshot.get("contract"))
    if (gross is None or credit > gross or snapshot.get("payment_issue")
            or not all(isinstance(snapshot.get(k), Decimal) and snapshot[k].is_finite() for k in ("paid", "balance"))
            or snapshot["balance"] != gross - credit - snapshot["paid"]):
        raise ValidationError(HOLD)
    return dict(gross=format(gross, "f"), credit=format(credit, "f"), collectible=format(gross - credit, "f"))


def collection_for(snapshot):
    if snapshot["copy_record"]:
        groups = snapshot["groups"]
        copy_id = groups["ship"][-1].pk
        return next((row for row in reversed(groups.get("bl_collection", ()))
                     if row.details.get("copy_id") == copy_id), None)


def collection_details(order, snapshot, values):
    _basis(snapshot)
    copy = snapshot["copy_record"]
    if not copy or snapshot["released"] or snapshot["balance"] is None or snapshot["balance"] <= 0:
        raise ValidationError("请先核对提单副本和本单待收金额。已放单或没有待收款时不能登记催收。")
    if collection_for(snapshot):
        raise ValidationError("本次提单副本已登记催收，请核对记录，不要重复登记。")
    copy_id = snapshot["groups"]["ship"][-1].pk
    if values["copy_id"] != copy_id:
        raise ValidationError("交单记录已变化，请重新核对副本。")
    when = values["requested_on"]
    if not date.fromisoformat(copy["day"]) <= when <= timezone.localdate():
        raise ValidationError("催收日不能早于交副本日期或晚于今天。")
    return dict(values, requested_on=when.isoformat(), copy_id=copy_id, copy_ref=copy["ref"],
                copy_day=copy["day"], outstanding=str(snapshot["balance"]), currency=order.currency,
                result=f'提单副本 {copy["ref"]} · 登记时待收 {snapshot["balance"]} {order.currency}')


def check_request(request, order, kind, limited):
    from .trade_forms import SECTIONS
    allowed = {"csrfmiddlewaretoken", "revision", *SECTIONS[kind][1]}
    if kind == "bl_collection":
        allowed.add("action")
    if (limited or request.FILES or request.GET.getlist("order") != [str(order.pk)]
            or request.GET.getlist("tab") != ["release"] or set(request.POST) - allowed):
        raise PermissionDenied


def _finance(order, user):
    from .trade_reconciliation import finance_state
    return finance_state(order, user=user)


def bill_conflict(groups):
    """The latest acquired bill must agree with the recorded copy if both exist."""
    bills = (r for r in reversed(groups.get("export_event", ()))
             if r.details.get("event") == "bill")
    bill = next(bills, None)
    ship = groups.get("ship")
    if not bill or not ship or ship[-1].details.get("stage") != "已交提单副本":
        return False
    ref = bill.details.get("reference")
    return not ref or ref != ship[-1].details.get("ref")


def pending_phase(order, rows, groups):
    """Read the native ledger for these rows. The final POST rechecks under lock."""
    if bill_conflict(groups):
        return "提单号待核对"
    try:
        from .trade_reconciliation import effective_ledger
        ar = effective_ledger(order, rows=rows)["ar"]
        cleared = (ar["cleared"] is True and not ar["issue"] and ar["open"] == 0
                   and ar["total"] == ar["net"] == ar["verified_net"])
    except (ImportError, DatabaseError, ValidationError, KeyError, TypeError, AttributeError,
            ValueError, DecimalException, OverflowError):
        cleared = False
    return "待放单" if cleared else "待逐笔核销"


def bank_evidence(order, user, snapshot):
    """Require the current, independently verified M8-01 view of this exact receipt set."""
    if bill_conflict(snapshot["groups"]):
        return None, "取得的提单号与交副本记录不一致，请核对原件与副本，核清前不可放单。"
    if snapshot["payment_issue"]:
        return None, snapshot["payment_issue"]
    try:
        basis = _basis(snapshot)
    except ValidationError:
        return None, HOLD
    try:
        # Keep a read failure from invalidating the surrounding save transaction.
        with transaction.atomic():
            ledger = _finance(order, user)
        if (ledger["order_id"] != str(order.pk) or ledger["revision"] != order.revision
                or ledger["currency"] != order.currency):
            return None, UNAVAILABLE
        ar = ledger["ar"]
        if ar["issue"]:
            return None, PENDING
        if (snapshot["balance"] != 0 or ar["cleared"] is not True or ar["open"] != 0 or ar["total"] != snapshot["paid"]
                or ar["verified_net"] != ar["total"] or ar["net"] != ar["total"]):
            return None, PENDING
        # A stale page or a gross-only finance provider cannot attest a reduction.
        if basis:
            if ar["gross_total"] != Decimal(basis["gross"]) or ar["total"] != Decimal(basis["collectible"]):
                return None, HOLD
        elif ar.get("gross_total", ar["total"]) != ar["total"]:
            return None, HOLD
        sales = [p for p in ledger["payments"] if p["direction"] != "实际支出"]
        movements = [row for row in snapshot["groups"]["payment"] if row.details["direction"] != "实际支出"]
        if not sales or len(movements) != len(sales):
            return None, UNAVAILABLE
        reviews = {str(row.details.get("payment_id")): row.pk
                   for row in snapshot["groups"].get("finance_review", ())}
        evidence = []
        refunded = Decimal(0)
        for row, payment in zip(movements, sales):
            details = row.details
            if (payment["verified"] is not True or payment["issue"] or not payment["verified_on"]
                    or payment["id"] != row.pk or payment["currency"] != order.currency
                    or payment["direction"] != details["direction"] or payment["ref"] != details["ref"]
                    or payment["day"].isoformat() != details["day"]
                    or payment["amount"] != Decimal(str(details["amount"]))):
                return None, UNAVAILABLE
            if payment["direction"] == "客户退款":
                refunded += payment["amount"]
            evidence.append(dict(payment_id=row.pk, review_id=reviews[str(row.pk)],
                                 verified_on=payment["verified_on"].isoformat()))
        if basis and refunded < Decimal(basis["credit"]):
            return None, HOLD
        return evidence, ""
    except (ImportError, DatabaseError, ValidationError, KeyError, TypeError, AttributeError,
            ValueError, DecimalException, OverflowError):
        return None, UNAVAILABLE


def locked_evidence(order, user, snapshot):
    """Called only after the ordinary shipment, release and bank hold guards under the order lock."""
    evidence, issue = bank_evidence(order, user, snapshot)
    if issue:
        raise ValidationError(issue, code="bl_finance")
    groups = snapshot["groups"]
    collection = collection_for(snapshot)
    result = dict(copy_id=groups["ship"][-1].pk, contract_id=groups["contract"][-1].pk,
                  reviewed_revision=order.revision, currency=order.currency, bank_entries=evidence,
                  collection_id=collection.pk if collection else None)
    basis = _basis(snapshot)
    if basis:
        result["ar_at_release"] = basis
    return result


def release_context(order, user, snapshot, context):
    groups = snapshot["groups"]
    context["bl_requested"] = collection_for(snapshot)
    context["bl_history"] = groups.get("bl_collection", ())
    context["bl_reconcile"] = any(code == "reconcile" for code, _ in context["tabs"])
    entries = None
    if snapshot["released"]:
        entries = groups["release"][-1].details.get("bank_entries")
        context["bl_basis"] = groups["release"][-1].details.get("ar_at_release")
        context["bl_legacy"] = not entries
    else:
        try:
            context["bl_basis"] = _basis(snapshot)
        except ValidationError:
            context["can_release"] = False
            context["bl_adjustment_hold"] = True
            context["bl_collection_form"] = None
            context["bl_issue"] = context.get("bl_issue") or HOLD
    if not snapshot["released"] and snapshot["copy_record"] and snapshot["balance"] == 0:
        # A failed locked read cannot turn green on a second read in this same response.
        issue = context.get("bl_issue")
        if not issue:
            entries, issue = bank_evidence(order, user, snapshot)
        if issue:
            context["can_release"] = False
            context["bl_basis"] = None
            context["bl_issue"] = issue
    # Never attach later refunds or receipts to a historical decision.
    movements = {r.pk: r for r in groups["payment"] if r.details["direction"] != "实际支出"}
    if entries:
        try:
            context["bl_entries"] = [(movements[e["payment_id"]], e) for e in entries]
        except (KeyError, TypeError):
            context["bl_issue"] = "放单时的到账依据不完整，请核对原始记录。"
    elif not snapshot["released"]:
        context["bl_entries"] = [(row, None) for row in movements.values()]
    for key, name in (("form", "confirm"), ("bl_collection_form", "requested")):
        form = context.get(key)
        if form is not None and form.is_bound:
            form.data = form.data.copy()
            form.data.pop(name, None)
