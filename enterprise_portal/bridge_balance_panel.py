"""Passive owner-only display of a complete local bridge reconciliation."""
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils import timezone

from .bridge_balances import summarize
from .policy import can_view_business_workflows
from .trade_domains import for_owner
from .bridge_snapshot import state


# These describe differences between independently verified amounts. Other
# issues (including absent proof of review) invalidate the whole display.
_DIFFERENCES = {"allocation", "advance", "refund", "unbilled", "total", "cash", "open", "offset"}
_UNCONFIRMED = {"cancelled", "canceled", "已取消", "已作废", "draft", "closed", "stopped",
                "on hold", "unknown", "pending", "stale"}


def _unavailable():
    return {"status": "unavailable", "accounts": [], "warnings": [],
            "message": "本单依据或回读尚未核实，余额已隐藏。请核对连接和单据，再回读 ERP 状态。"}


def _stored_plans(order, queue, conn):
    # The endpoint check uses only deployment identity. Never open a client,
    # decrypt a credential or invoke reconciliation while rendering.
    from .bridge_connection import endpoint
    from .bridge_remote import Problem
    from .bridge_service import proposals

    try:
        if endpoint() == (conn.origin, conn.instance):
            return proposals(conn, queue, order)
    except Problem:
        pass
    return None


def _verified(key, plan, order, queue, conn):
    doc = plan["document"]
    if not doc or plan["blocked"] or doc.state != "posted" or doc.note:
        return False
    view = doc.current
    return (
        doc.tracking_id == order.pk and doc.origin == conn.origin and doc.key == key == plan["key"]
        and doc.source_id == plan["source"] and doc.doctype == plan["doctype"]
        and doc.digest == plan["digest"] and doc.payload == plan["payload"]
        and doc.revision > 0 and doc.name.strip() and doc.name == view["name"]
        and doc.modified.strip() and doc.modified == view["modified"]
        and type(doc.docstatus) is int and type(view["docstatus"]) is int
        and doc.docstatus == view["docstatus"] == 1 and view["company"] == conn.company
        and view.get("status", "").strip().casefold() not in _UNCONFIRMED
        and max(order.updated, conn.updated, conn.checked) <= doc.checked <= doc.updated <= queue.checked
    )


def _still_current(order, queue, conn, plans):
    # These revisions are independent counters. Check all of them together
    # after planning, without locking the queue or loading connection secrets.
    expected = {(key, p["document"].revision, p["document"].updated) for key, p in plans.items()}
    rows = type(queue).objects.filter(
        order_id=order.pk, order__owner_id=order.owner_id, order__revision=order.revision,
        order__updated=order.updated, order__currency=order.currency,
        connection_id=conn.owner_id, connection__enabled=True, connection__revision=conn.revision,
        connection__company=conn.company, connection__currency=conn.currency,
        connection__origin=conn.origin, connection__instance=conn.instance,
        connection__updated=conn.updated, connection__checked=conn.checked,
        version=queue.version, checked=queue.checked, updated=queue.updated, pending=False,
        error="", attempts=0, retry_after=None,
    ).values_list("documents__key", "documents__revision", "documents__updated")
    return bool(expected) and set(rows) == expected


def _account(row):
    native, erp = row["native"], row["erp"]
    sale = row["side"] == "ar"
    adjusted = row.get("adjusted")
    due = adjusted["open"] if adjusted else native["open"]
    label = "本单待收" if sale else "本单待付"
    if adjusted:
        label = "调整后待收" if sale else "调整后待付"
    if due.startswith("-"):
        label, due = ("超收待查" if sale else "超付待查"), due[1:]
    return dict(label=row["label"], currency=row["currency"], due_label=label, due=due,
                original=native["total"] if adjusted else None, invoice_total=erp["invoice_total"],
                credits=erp["credits"], credit_outstanding=erp["credit_outstanding"],
                reduction=erp["net_reduction"], refunds=erp["refunds"],
                outstanding=erp["outstanding"], advance_label="订单预收" if sale else "订单预付",
                advance=erp["order_advance"], verified_net=native["verified_net"],
                cash_net=erp["cash_net"], refund=erp["unallocated_refund"])


def panel(order, queue, conn):
    """Call only for the verified request owner's order from the gated bridge view."""
    if not order or not queue or not conn:
        return None
    try:
        if (not order.pk or not order.owner_id or order.pk != queue.order_id
                or order.owner_id != queue.connection_id or order.owner_id != conn.owner_id
                or order.owner.pk != order.owner_id or not can_view_business_workflows(order.owner)):
            return None
    except (ObjectDoesNotExist, AttributeError):
        return None
    try:
        if (conn.enabled is not True or not conn.company.strip() or not conn.currency.strip()
                or conn.revision < 1 or order.revision < 0 or queue.version < 1
                or queue.pending is not False or queue.error or queue.attempts or queue.retry_after
                or not conn.checked or not queue.checked or queue.updated != queue.checked
                or not max(order.updated, conn.updated, conn.checked) <= queue.checked <= timezone.now()):
            return _unavailable()

        plans = _stored_plans(order, queue, conn)
        if plans is None or not all(_verified(k, p, order, queue, conn) for k, p in plans.items()):
            return _unavailable()
        snap = state(order)
        if snap["payment_issue"]:
            return _unavailable()
        cfg = dict(conn.mappings, company=conn.company, origin=conn.origin, currency=conn.currency,
                   order=queue.parameters)
        report = summarize(order, snap, cfg, plans)
        if report["status"] == "empty":
            return None
        accounts = report["accounts"]
        domains = for_owner(order.owner_id)
        if any(not (domains.sales if a["side"] == "ar" else domains.production) for a in accounts):
            return None
        if (not accounts or any(not a["documents"] or a["incomplete"] or a["native"]["open"] is None
                                for a in accounts)
                or any(d["state"] != "posted" for d in report["documents"])
                or any(i["code"] not in _DIFFERENCES for i in report["discrepancies"])
                or not _still_current(order, queue, conn, plans)):
            return _unavailable()
        checked = timezone.localtime(queue.checked)
        return dict(status=report["status"], message=report["display"],
                    checked_iso=checked.isoformat(), checked=checked.strftime("%Y-%m-%d %H:%M:%S %z"),
                    accounts=[_account(row) for row in accounts],
                    warnings=[item["message"] for item in report["discrepancies"]])
    except (ObjectDoesNotExist, ValidationError, AttributeError, ArithmeticError, LookupError, TypeError, ValueError):
        # Incomplete or malformed evidence must not become a zero or expose raw errors.
        return _unavailable()
