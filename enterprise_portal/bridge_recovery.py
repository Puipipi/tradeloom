"""Read-only discovery after an unnamed ERP creation receipt was lost."""
import json
import re
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from workbench.erpnext.client import ErpNextError
from workbench.models import ErpNextDraftOperation
from . import bridge_remote as remote, bridge_service as service, trade_domains
from .bridge_models import ErpDocument
from .bridge_remote import Problem
from .policy import can_view_business_workflows


# Frappe list filters are a shortlist only. Never use them as proof of a match.
_FIELDS = {
    "Sales Order": ("transaction_date", "customer"),
    "Purchase Order": ("transaction_date", "supplier"),
    "Delivery Note": ("posting_date", "customer"),
    "Purchase Receipt": ("posting_date", "supplier"),
    "Stock Entry": ("posting_date", "purpose"),
    "Sales Invoice": ("posting_date", "customer"),
    "Purchase Invoice": ("posting_date", "supplier"),
    "Payment Entry": ("posting_date", "party_type", "party", "payment_type"),
}
_LIMIT = 20


def _review(owner, oid, revision, version, key):
    # Reload owner permissions after I/O, including a first domain switch.
    actor = get_user_model().objects.select_for_update().filter(pk=owner.pk).first()
    if not actor or not can_view_business_workflows(actor):
        raise Problem("仅企业业务负责人可核对原单。")
    try:
        conn, queue, order = service.lock_queue(actor, oid, revision, version)
    except ValidationError:
        raise Problem("请重新选择本企业的订单。") from None
    doc = queue.documents.select_for_update().filter(key=key, origin=conn.origin).first()
    if not doc or doc.doctype not in _FIELDS or doc.state not in ("unknown", "sending"):
        raise Problem("仅可查找建单结果尚未确认的原单。")
    if doc.name or doc.docstatus is not None or doc.modified or doc.current:
        raise Problem("已有单号或回执，请先刷新本单状态，不能另行关联。")
    if doc.state == "sending" and doc.updated >= timezone.now() - timedelta(minutes=5):
        raise Problem("仍在发送，请稍后刷新核对。")
    domains = trade_domains.for_owner(actor.pk)
    if ((doc.doctype == "Sales Invoice" and not domains.sales)
            or (doc.doctype == "Purchase Invoice" and not domains.production)):
        raise Problem("该业务范围已暂停。")
    try:
        plan = service.review(conn, queue, order, key, doc.digest)
    except Problem:
        raise Problem("当前业务范围、建单依据或前置单据已变化，请重新核对。") from None
    if (plan["source"] != doc.source_id or plan["payload"] != doc.payload
            or doc.payload.get("company") != conn.company
            or service.digest([doc.source_id, doc.doctype, doc.payload]) != doc.digest):
        raise Problem("原建单依据已变化，请核对本单记录。")
    stamp = service.digest([conn.origin, conn.instance, conn.company, conn.currency, conn.mappings,
                            queue.parameters, order.revision, doc.pk, doc.revision, doc.state,
                            doc.digest, plan["requires"], domains.revision])
    return conn, queue, plan, stamp


def _taken(conn, kind, names):
    used = ErpDocument.objects.filter(origin=conn.origin, doctype=kind, name__in=names)
    if kind != "Purchase Order":
        return set(used.values_list("name", flat=True))
    other = ErpNextDraftOperation.objects.filter(
        instance_id=conn.instance, doctype=kind, remote_name__in=names).exclude(owner_id=conn.owner_id)
    return set(used.values_list("name", flat=True)) | set(other.values_list("remote_name", flat=True))


def _shortlist(client, conn, kind, payload):
    filters = [["company", "=", conn.company], ["docstatus", "in", [0, 1]]]
    for field in _FIELDS[kind]:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise Problem("原单日期或业务信息不完整，请先核对。")
        filters.append([field, "=", value])
    if kind in ("Purchase Receipt", "Sales Invoice", "Purchase Invoice") and payload.get("return_against"):
        filters.append(["return_against", "=", remote.valid_name(payload["return_against"])])
    response = client._request_json("GET", remote.resource(client, kind), params={
        "fields": '["name","company","modified","docstatus"]',
        "filters": json.dumps(filters, ensure_ascii=False, separators=(",", ":")),
        "order_by": "modified desc, name asc", "limit_page_length": str(_LIMIT + 1),
    })
    rows = response.get("data")
    if not isinstance(rows, list):
        raise Problem("无法核实原单列表，请稍后重试。")
    if len(rows) > _LIMIT:
        raise Problem("同日同类单据过多，请在 ERPNext 核对完整单号后手动关联，勿重复建单。")
    result = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("company") != conn.company
                or type(row.get("docstatus")) is not int or row["docstatus"] not in (0, 1)):
            continue
        name = remote.valid_name(row.get("name"))
        modified = row.get("modified")
        if (name in result or not name.isprintable() or not isinstance(modified, str)
                or not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?", modified)):
            raise Problem("原单编号或版本不明确，请重新核对。")
        try:
            datetime.fromisoformat(modified)
        except ValueError:
            raise Problem("原单版本日期无效，请重新核对。") from None
        result[name] = {"name": name, "doctype": kind, "modified": modified, "docstatus": row["docstatus"]}
    return result


def _read(client, conn, queue, plan):
    company = service.validate_company(client, conn.company, conn.currency)
    if service.stock_offset(company) != conn.mappings.get("received_not_billed", ""):
        raise Problem("存货核算设置已变化，请重新验证连接。")
    try:
        service.upstream(client, queue, plan, conn.company)
    except (Problem, ErpDocument.DoesNotExist):
        raise Problem("前置单据已变化，请先刷新核对。") from None
    kind, payload = plan["doctype"], plan["payload"]
    rows = _shortlist(client, conn, kind, payload)
    taken = _taken(conn, kind, rows)
    matches = {}
    for name, summary in rows.items():
        if name in taken:
            continue
        try:
            actual = remote.get(client, kind, name)
            if (actual.get("company") != conn.company or actual.get("modified") != summary["modified"]
                    or actual.get("docstatus") != summary["docstatus"]
                    or actual.get("status") in ("Closed", "Stopped", "On Hold")):
                continue
            status, view, _ = service.verification(kind, payload, actual, conn.company)
        except Problem:
            continue
        except ErpNextError as exc:
            if exc.code == "not_found":
                continue
            raise
        if (status in service.LIVE and view.get("company") == conn.company
                and all(view.get(k) == summary[k] for k in ("name", "modified", "docstatus"))):
            matches[name] = summary
    return matches


def candidates(owner, oid, revision, version, key):
    """Return verified candidate metadata. Only the separate reviewed link action may bind."""
    if (not getattr(owner, "is_authenticated", False) or not isinstance(key, str)
            or not re.fullmatch(r"[a-z0-9:_-]{1,120}", key)):
        raise Problem("请从本企业的待查记录进入。")
    with transaction.atomic(durable=True):
        conn, queue, plan, stamp = _review(owner, oid, revision, version, key)
    # Never hold database locks during ERP reads or reserve another event.
    try:
        matches = _read(service.client_for(conn), conn, queue, plan)
    except ErpNextError as exc:
        raise Problem(remote.safe_error(exc)) from None
    with transaction.atomic(durable=True):
        conn, _, plan, current = _review(owner, oid, revision, version, key)
        if current != stamp:
            raise Problem("本单或连接已更新，请刷新后重新查找。")
        taken = _taken(conn, plan["doctype"], matches)
        return [value for name, value in matches.items() if name not in taken]
