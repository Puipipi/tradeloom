"""Owner-reviewed links to existing Work Orders. No ERP writes or job creation."""
from datetime import datetime
from typing import NamedTuple

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from . import bridge_factory, bridge_master, bridge_orders, bridge_remote as remote
from . import bridge_service as service, bridge_workorders, trade_domains
from .bridge_models import ErpConnection, ErpDocument, ErpOrder
from .models import TradeOrder, TradeStep
from .bridge_remote import Problem
from .policy import can_view_business_workflows

WO = "Work Order"
SO = "Sales Order"


def _require(ok, message):
    if not ok:
        raise Problem(message)


def _basis(order, queue, conn, source, records):
    """Rebuild the native sale without recursing into service.proposals."""
    _require(order.owner_id == conn.owner_id and queue.connection_id == conn.pk and queue.order_id == order.pk,
             "工单与本企业的订单不符。")
    snapshot = service.state(order)
    design = snapshot["items"].get(source)
    _require(design, "请重新选择本单当前款式。")
    cfg = dict(conn.mappings, company=conn.company, currency=conn.currency, order=queue.parameters)
    codes = cfg.get("items")
    _require(isinstance(codes, dict), "请先映射本单成品编码。")
    sku = codes.get(source)
    _require(isinstance(sku, str) and sku and sum(
        isinstance(codes.get(k), str) and codes[k].casefold() == sku.casefold() for k in snapshot["items"]
    ) == 1, "请核对本单款式与成品编码的唯一对应关系。")
    sale = records.get("so")
    _require(sale and sale.origin == conn.origin and sale.doctype == SO
             and sale.state == "posted" and sale.docstatus == 1 and sale.name and sale.modified
             and isinstance(sale.current, dict)
             and sale.current.get("modified") == sale.modified and sale.current.get("name") == sale.name
             and sale.current.get("docstatus") == 1, "请先核实本单已提交的销售订单。")
    plans = bridge_orders.plans(order, snapshot, cfg, service.links_for({"so": sale}))
    plan = next((p for p in plans if p["key"] == "so"), None)
    _require(plan and not plan["reason"] and plan["source"] == sale.source_id
             and plan["payload"] == sale.payload
             and service.digest([sale.source_id, SO, sale.payload]) == sale.digest,
             "销售订单与本单合同、款式或成交依据不符，请重新核对。")
    lines = [r for r in sale.current["items"] if r["item_code"].casefold() == sku.casefold()]
    _require(len(lines) == 1 and lines[0]["item_code"] == sku, "销售明细无法唯一对应本款成品。")
    return snapshot, cfg, design, sale, remote.valid_name(lines[0]["name"])


def _manufactures(snapshot, records, source, sku, name):
    # Include old plans and non-live reservations. An uncertain receipt cannot
    # disappear merely because the current factory planner no longer emits it.
    groups = snapshot["groups"]
    plans = {str(p.pk): p.details.get("item") for p in groups.get("plan", ())}
    reports = {r.pk: plans.get(str(r.details.get("plan"))) for r in groups.get("report", ())}
    for doc in records.values():
        if not doc.key.startswith("produce:"):
            continue
        style = reports.get(doc.source_id)
        _require(style and doc.key == f"produce:{doc.source_id}", "原完工记录的款式不明，请先核对。")
        if style == source or any(
            data.get("work_order") == name or any(
                row.get("item_code") == sku and row.get("t_warehouse") for row in data.get("items", ())
            ) for data in (doc.payload, doc.current)
        ):
            yield doc


def _identity(fresh, name, company, sale, line):
    _require(isinstance(fresh, dict) and fresh.get("doctype") == WO and fresh.get("name") == name
             and fresh.get("company") == company and type(fresh.get("docstatus")) is int
             and fresh["docstatus"] in (1, 2) and isinstance(fresh.get("modified"), str)
             and (fresh["docstatus"] == 2 or fresh.get("is_cancelled") in (None, "", 0, "0"))
             and 0 < len(fresh["modified"]) <= 80, "请核对工单所属公司、编号、版本和提交状态。")
    _require(fresh.get("sales_order") == sale.name and all(
        fresh.get(k) in (None, "", line) for k in ("sales_order_item", "so_detail", "sales_order_item_id")
    ), "工单须属于本单销售订单，且关联明细须对应当前款式。")
    try:
        return datetime.fromisoformat(fresh["modified"])
    except ValueError:
        raise Problem("工单版本日期无效，请重新回读。") from None


class _Review(NamedTuple):
    conn: ErpConnection
    queue: ErpOrder
    order: TradeOrder
    snapshot: dict
    cfg: dict
    design: TradeStep
    sale: ErpDocument
    line: str
    stamp: str


def _locked(owner, oid, revision, version, source, name):
    # Also serialize with the first workflow-phase switch. Reload permissions
    # instead of reusing the request user's permission cache after network I/O.
    actor = get_user_model().objects.select_for_update().filter(pk=owner.pk).first()
    _require(actor and can_view_business_workflows(actor) and trade_domains.for_owner(actor.pk).production,
             "仅启用生产业务的企业负责人可关联工单。")
    try:
        conn, queue, order = service.lock_queue(actor, oid, revision, version)
    except ValidationError:
        raise Problem("请重新选择本企业的订单。") from None
    records = {d.key: d for d in queue.documents.select_for_update()}
    snapshot, cfg, design, sale, line = _basis(order, queue, conn, source, records)
    bindings = queue.parameters.get("work_orders", {})
    _require(isinstance(bindings, dict) and source not in bindings and name not in bindings.values()
             and not any(d.key == f"wo:{design.pk}" or (d.doctype == WO and (
                 d.payload.get("source") == source or d.source.details.get("item") == source
             )) for d in records.values())
             and not ErpDocument.objects.filter(origin=conn.origin, doctype=WO, name=name).exists(),
             "本款或该工单已有原关联，请核对历史记录。")
    _require(not any(_manufactures(snapshot, records, source, cfg["items"][source], name)),
             "本款已有完工记录或待查回执，不能补绑工单。")
    stamp = service.digest([conn.origin, conn.instance, cfg, order.revision, design.pk,
                            sale.pk, sale.name, sale.revision, sale.digest, sale.modified, sale.current])
    return _Review(conn, queue, order, snapshot, cfg, design, sale, line, stamp)


def bind(owner, oid, revision, version, source, name):
    """Read Company, Sales Order and Work Order outside both locking phases."""
    _require(getattr(owner, "is_authenticated", False), "请由企业负责人登录后核对。")
    remote.valid_name(source)
    remote.valid_name(name)
    with transaction.atomic(durable=True):
        previous = _locked(owner, oid, revision, version, source, name)
    conn, sale = previous.conn, previous.sale
    client = service.client_for(conn)
    service.validate_company(client, conn.company, conn.currency)
    actual = remote.get(client, SO, sale.name)
    status, projected, _ = service.verification(SO, sale.payload, actual, conn.company)
    _require(status == "posted" and projected == sale.current and actual["modified"] == sale.modified,
             "销售订单已变化，请先刷新并核对本单。")
    fresh = remote.get(client, WO, name)
    try:
        with transaction.atomic(durable=True):
            conn, queue, order, snapshot, cfg, design, sale, line, current = _locked(
                owner, oid, revision, version, source, name)
            _require(current == previous.stamp, "本单或映射已更新，请刷新后重新核对。")
            _identity(fresh, name, conn.company, sale, line)
            try:
                view = bridge_workorders.project(order, snapshot, cfg, source, fresh)["data"]
            except ValueError as exc:
                raise Problem(str(exc)) from None
            payload = {"source": source, "sales_order": sale.name}
            doc = ErpDocument(tracking=queue, origin=conn.origin, key=f"wo:{design.pk}", doctype=WO,
                              label=f"生产工单 · {source}"[:200], source=design, payload=payload,
                              digest=service.digest([design.pk, WO, payload]))
            service.apply_read(doc, ("posted", view, ""), fresh)
            queue.parameters.setdefault("work_orders", {})[source] = name
            service.bump(queue, checked=True)
            service.audit(conn, owner, "关联生产工单", order=order, key=doc.key, name=name, basis=doc.digest,
                          modified=doc.modified, sales_order=sale.name, source=design.pk, version=queue.version)
            return doc
    except IntegrityError:
        raise Problem("工单关联未保存，请刷新后核对原记录。") from None


def _completion(order, snapshot, cfg, records, doc, view, matches):
    completed = view["status"] == "Completed"
    reason = "请核实本款已提交的完工入库单、工单和实际耗料，勿重复入库。"
    if not completed:
        _require(all(m.state != "posted" and m.docstatus != 1 and m.payload.get("work_order") == doc.name
                     for m in matches), reason)
        return
    _require(len(matches) == 1, reason)
    item = matches[0]
    _require(item.doctype == "Stock Entry" and item.origin == doc.origin and item.state == "posted"
             and item.docstatus == 1 and item.name and item.current.get("name") == item.name
             and item.current.get("docstatus") == 1 and item.current.get("work_order") == doc.name
             and item.modified and item.current.get("modified") == item.modified
             and item.current.get("from_bom") == 1 and item.current.get("fg_completed_qty")
             and item.current.get("stock_entry_type") == "Manufacture", reason)
    links = service.links_for(records)
    links[doc.key] = dict(name=doc.name, docstatus=1, data=view)
    plan = next((p for p in bridge_factory.plans(order, snapshot, cfg, links) if p["key"] == item.key), None)
    _require(plan and not plan["reason"] and plan["source"] == item.source_id
             and plan["payload"] == item.payload and item.payload.get("work_order") == doc.name
             and item.digest == service.digest([item.source_id, item.doctype, item.payload]), reason)


def verify(order, queue, conn, doc, fresh):
    """Check a raw WO against the queue's checked SO and Manufacture. No remote I/O.

    Reconcile dependencies first. On conflict retain the last trusted identity,
    projection and timestamp, updating only state/note in the caller.
    """
    try:
        _require(ErpOrder.objects.filter(pk=order.pk, version=queue.version, connection=conn,
                                         connection__revision=conn.revision, connection__enabled=True,
                                         order__revision=order.revision).exists(),
                 "连接或订单版本已更新，请刷新后重新核对。")
        records = {d.key: d for d in queue.documents.all()}
        source = doc.payload["source"]
        snapshot, cfg, design, sale, line = _basis(order, queue, conn, source, records)
        stored = records.get(doc.key)
        _require(stored and stored.pk == doc.pk and stored.revision == doc.revision
                 and stored.name == doc.name and stored.modified == doc.modified and stored.current == doc.current
                 and doc.origin == conn.origin and doc.tracking_id == queue.pk and doc.doctype == WO
                 and doc.key == f"wo:{design.pk}" and doc.source_id == design.pk
                 and doc.payload == {"source": source, "sales_order": sale.name}
                 and doc.digest == service.digest([design.pk, WO, doc.payload])
                 and queue.parameters["work_orders"][source] == doc.name,
                 "款式、工单关联或销售订单已变化，请核对原单。")
        stamp = _identity(fresh, doc.name, conn.company, sale, line)
        previous = datetime.fromisoformat(doc.modified)
        _require(stamp >= previous and (fresh["docstatus"] == 2 or (doc.docstatus == 1 and doc.state != "cancelled")),
                 "工单版本或状态已回退，请重新核对。")
        if fresh["docstatus"] == 2:
            return "cancelled", bridge_master.project(WO, fresh), "ERP 工单已撤销，请核实生产和库存。"
        view = bridge_workorders.project(order, snapshot, cfg, source, fresh)["data"]
        _require(doc.current.get("status") != "Completed" or view["status"] == "Completed",
                 "原工单已完工，请核对回退原因及库存记录。")
        _require(view["bom_no"] == doc.current["bom_no"] and (stamp > previous or view == doc.current),
                 "工单清单或同版本数据已变化，请核对原单。")
        matches = list(_manufactures(snapshot, records, source, cfg["items"][source], doc.name))
        _completion(order, snapshot, cfg, records, doc, view, matches)
        return "posted", view, ""
    except Problem as exc:
        return "conflict", {}, str(exc)
    except (KeyError, AttributeError, ArithmeticError, TypeError, ValueError):
        return "conflict", {}, "工单与本单生产依据不一致，请核对款式、工序、用料和仓库。"
