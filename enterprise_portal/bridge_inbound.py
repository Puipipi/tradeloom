"""Owner-reviewed adoption of an existing submitted Sales Order. ERP reads only."""
from copy import copy
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.crypto import constant_time_compare

from . import bridge_connection as binding
from . import bridge_remote as remote
from . import bridge_service as service
from .bridge_models import ErpConnection, ErpDocument, ErpOrder
from .bridge_remote import Problem
from .email_login import is_verified_enterprise_session
from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_domains import for_owner
from .trade_forms import NewOrder, count, number, step_form
from .trade_logic import state, validate


SO = "Sales Order"
_CHANGED = "销售订单、连接或业务范围已变，请重新读取并核对。"
_USED = "已有订单关联此销售单，或内部单号已使用。请打开原单核对，勿重复建立。"


class Incomplete(Problem):
    """Return the owner's bound forms without saving any partial history."""

    def __init__(self, review):
        super().__init__("请补齐并核对款式、装箱及合同资料后再确认。")
        self.review = review


def _require(condition, message):
    if not condition:
        raise Problem(message)


def _owner(request, *, lock=False):
    user = request.user
    _require(user.is_authenticated and user.is_active, "请先验证企业负责人身份。")
    users = get_user_model().objects
    if lock:
        # Same lock order as native domain changes, including first-time setup.
        users = users.select_for_update()
    actor = users.filter(pk=user.pk).first()
    check = copy(request)
    check.user = actor
    _require(actor and is_verified_enterprise_session(check) and can_view_business_workflows(actor),
             "仅限已验证的企业业务负责人。")
    domains = for_owner(actor.pk)
    _require(domains.sales, "销售业务已暂停，暂不能带入订单。")
    return actor, domains.revision


def _unused(conn, name):
    _require(not ErpDocument.objects.filter(origin=conn.origin, doctype=SO, name=name).exists()
             and not TradeOrder.objects.filter(owner_id=conn.owner_id, number=name).exists(), _USED)


def _text(value, limit):
    _require(isinstance(value, str) and value.strip() == value and 0 < len(value) <= limit
             and value.isprintable(), "销售单的编号、名称或版本缺失或超过本地字段范围。")
    return value


def _day(value):
    try:
        parsed = date.fromisoformat(value)
        if value == parsed.isoformat() and 2000 <= parsed.year <= 2100:
            return value
    except (ValueError, TypeError):
        pass
    raise Problem("请核对销售单日期、各行交期及付款计划日期。")


def _money(raw):
    try:
        # Remove insignificant ERP scale before applying the native amount bounds.
        _require(type(raw) in (str, int, float, Decimal) and len(str(raw)) <= 64 and "_" not in str(raw),
                 "销售单金额缺失或格式有误。")
        n = Decimal(str(raw))
        if n.is_finite() and -6 <= n.adjusted() <= 8:
            clean = number("金额", 0.000001).clean(format(n.normalize(), "f"))
            if clean == n:
                return format(clean, "f")
    except (InvalidOperation, ValidationError):
        pass
    raise Problem("销售单单价或总额超出本地精度范围，不能自动取整。")


def _zeroes(row, fields):
    for field in fields:
        raw = row.get(field, 0)
        if raw is False and field in ("is_internal_customer", "is_consolidated", "is_subcontracted",
                                     "delivered_by_supplier", "drop_ship"):
            continue
        try:
            if type(raw) in (str, int, float, Decimal) and len(str(raw)) <= 64 and Decimal(str(raw)) == 0:
                continue
        except InvalidOperation:
            pass
        raise Problem("存在发货、开票、预收或生产进度，或进度不明确，请先核对原单。")


def _schedule(raw, total):
    rows = raw.get("payment_schedule", [])
    _require(isinstance(rows, list) and len(rows) <= 2 and all(isinstance(r, dict) for r in rows),
             "付款计划无法对应本地定金及尾款，请单独核对。")
    schedule = [dict(due_date=_day(r.get("due_date")), payment_amount=_money(r.get("payment_amount")))
                for r in rows]
    if schedule:
        _require(sum(Decimal(r["payment_amount"]) for r in schedule) == Decimal(total)
                 and (len(schedule) == 1 or schedule[0]["due_date"] < schedule[1]["due_date"]),
                 "付款计划金额或顺序与合同不一致，请先核对。")
    return schedule


def _project(conn, raw, name):
    """Whitelist only commercial facts representable by the native sales planner."""
    _require(raw.get("name") == name and raw.get("doctype") == SO and raw.get("company") == conn.company
             and raw.get("currency") == conn.currency, "原单编号、公司或本位币不符，不能自动换算。")
    _require(type(raw.get("docstatus")) is int and raw["docstatus"] == 1
             and raw.get("status") == "To Deliver and Bill" and raw.get("order_type") == "Sales",
             "仅可带入已提交、待交货及开票的普通销售订单。")
    _require("per_delivered" in raw and "per_billed" in raw, "原单缺少交货及开票进度，请核对。")
    _zeroes(raw, ("per_delivered", "per_billed", "advance_paid", "rounding_adjustment",
                  "is_internal_customer", "is_consolidated", "is_subcontracted"))
    rows = raw.get("items")
    _require(isinstance(rows, list) and 1 <= len(rows) <= 500 and all(isinstance(r, dict) for r in rows),
             "请核对款式行数，本地一单支持 1 至 500 款。")
    start, due = _day(raw.get("transaction_date")), _day(raw.get("delivery_date"))
    _require(start <= due, "销售日期晚于交期，请核对原单。")
    customer = _text(raw.get("customer"), 160)
    total = _money(raw.get("grand_total"))
    schedule = _schedule(raw, total)
    basis = dict(company=conn.company, currency=conn.currency, customer=customer, transaction_date=start,
                 delivery_date=due, conversion_rate="1", items=[], order_type="Sales",
                 ignore_pricing_rule=raw.get("ignore_pricing_rule", 0))
    if raw.get("selling_price_list"):
        basis["selling_price_list"] = _text(raw["selling_price_list"], 255)
    if conn.mappings.get("price_list"):
        _require(basis.get("selling_price_list") == conn.mappings["price_list"], "请核对本企业的销售价目表。")
    if raw.get("po_no"):
        basis["po_no"] = _text(raw["po_no"], 180)
    if raw.get("po_date"):
        basis["po_date"] = _day(raw["po_date"])
    if raw.get("due_date"):
        basis["due_date"] = _day(raw["due_date"])
        _require(not schedule or basis["due_date"] == schedule[-1]["due_date"],
                 "原单到期日与最后一期付款日不同，请核对原单。")
    if schedule:
        basis["payment_schedule"] = schedule
    lines, seen = [], set()
    for row in rows:
        _zeroes(row, ("delivered_qty", "billed_amt", "billed_qty", "returned_qty", "produced_qty",
                      "work_order_qty", "reserved_qty", "ordered_qty", "delivered_by_supplier", "drop_ship"))
        _require(not row.get("supplier"), "供应商直送或另有采购来源，请核对原单。")
        code = _text(row.get("item_code"), 255)
        _require(code not in seen, "同一成品有多条明细，不能自动合并款式或价格。")
        seen.add(code)
        _require(_day(row.get("delivery_date")) == due, "各款交期不同，不能合并到同一交期。")
        try:
            qty = count("订单数量（件）").clean(row.get("qty"))
        except ValidationError:
            raise Problem("请核实每款正整数件数，不能自动换算。") from None
        unit = _text(row.get("uom"), 255)
        rate = _money(row.get("rate"))
        warehouse = _text(row.get("warehouse"), 255)
        basis["items"].append(dict(item_code=code, qty=str(qty), rate=rate, uom=unit,
                                   warehouse=warehouse, delivery_date=due))
        lines.append(dict(line=_text(row.get("name"), 255), item_code=code, qty=qty, rate=rate,
                          amount=format(qty * Decimal(rate), "f"), uom=unit, warehouse=warehouse,
                          name=_text(row["item_name"], 180) if row.get("item_name") else ""))
    _require(len({r["warehouse"] for r in lines}) == 1, "多成品仓不能合并，请核对原单。")
    result = service.verification(SO, basis, raw, conn.company)
    _require(result[0] == "posted", result[2] or "原单与本地业务口径不一致。")
    return dict(name=name, modified=_text(raw.get("modified"), 80), customer=customer, currency=conn.currency,
                company=conn.company, sales_date=start, due=due, amount=total, designs=lines,
                payment_schedule=schedule, balance_date=schedule[-1]["due_date"] if schedule else basis.get("due_date"),
                buyer_po=basis.get("po_no", ""), po_date=basis.get("po_date", ""),
                selling_price_list=basis.get("selling_price_list", "")), basis


def _mappings(conn, facts, client):
    """Reverse only unique mappings. A first registration requires separate consent."""
    maps = conn.mappings
    additions = []

    def pair(key, local, target):
        old = maps.get(key, {}).get(local) if local else maps.get(key)
        _require(not old or old == target, "本地客户、款号、单位或成品仓已有其他映射，请先核对。")
        if not old:
            additions.append(dict(key=key, source=local, target=target))

    def reverse(key, target, limit):
        matches = [k for k, v in maps.get(key, {}).items() if v == target]
        _require(len(matches) <= 1, "同一 ERP 编号关联多个本地名称，不能代选。")
        local = _text(matches[0] if matches else target, limit)
        pair(key, local, target)
        return local

    facts["local_customer"] = reverse("customers", facts["customer"], 160)
    warehouse = facts["designs"][0]["warehouse"]
    _require(all(maps.get(k) != warehouse for k in ("warehouse", "wip_warehouse", "rejected_warehouse")),
             "成品仓与原料、在制或不合格品仓冲突。")
    pair("finished_warehouse", "", warehouse)
    for row in facts["designs"]:
        row["item"] = reverse("items", row["item_code"], 120)
        pair("product_uoms", row["item"], row["uom"])
    # Use the same master checks as the mapping page, including stock UOM.
    checked = {}
    for key, target in [("customers", facts["customer"]), ("finished_warehouse", warehouse)] + [
            (key, row[field]) for row in facts["designs"]
            for key, field in (("items", "item_code"), ("product_uoms", "uom"))]:
        if (key, target) not in checked:
            checked[key, target] = remote.master(client, key, target, conn.company, conn.currency)
    for row in facts["designs"]:
        _require(checked["items", row["item_code"]].get("stock_uom") == row["uom"],
                 "成品库存单位不一致，不能将换算数量当作件数。")
    return additions

def _version(conn):
    return service.digest([str(conn.owner_id), conn.origin, conn.instance, conn.company,
                           conn.currency, conn.revision, conn.mappings])


def _recheck(request, original, phase, *, lock=False):
    owner, current_phase = _owner(request, lock=lock)
    if lock:
        current = binding.locked(owner, original.revision)
    else:
        current = ErpConnection.objects.filter(owner=owner, enabled=True).first()
    _require(current and phase == current_phase and _version(current) == _version(original), _CHANGED)
    return owner, current


def _read(request, name, revision):
    owner, phase = _owner(request)
    conn = ErpConnection.objects.filter(owner=owner).first()
    _require(conn and conn.enabled and str(conn.revision) == str(revision), _CHANGED)
    _text(remote.valid_name(name), 80)
    _unused(conn, name)
    client = binding.client_for(conn)
    company = binding.validate_company(client, conn.company, conn.currency)
    _require(binding.stock_offset(company) == conn.mappings.get("received_not_billed", ""),
             "ERPNext 公司的存货核算设置已改变，请重新核实连接。")
    raw = remote.get(client, SO, name)
    facts, basis = _project(conn, raw, name)
    facts["mapping_additions"] = _mappings(conn, facts, client)
    # Do not expose even uncommitted forms if access changed during the reads.
    _recheck(request, conn, phase)
    facts["revision"] = conn.revision
    facts["approval"] = service.digest([_version(conn), phase, facts, basis])
    return conn, phase, facts, basis, client


def _review(facts, data=None):
    def bind(cls, prefix, initial, fixed):
        form = cls(prefix=prefix, initial=initial, data=data)
        for field in fixed:
            form.fields[field].disabled = True
        return form

    order = dict(number=facts["name"], customer=facts["local_customer"],
                 due=facts["due"], currency=facts["currency"])
    facts["order_form"] = bind(NewOrder, "order", order, order)
    # Build from the same dynamic native field classes. Set prefixes before
    # binding so each style has independent errors, barcodes and measurements.
    design = type(step_form("design", {}))
    for i, row in enumerate(facts["designs"], 1):
        values = dict(item=row["item"], name=row["name"], qty=row["qty"])
        row["form"] = bind(design, f"line-{i}", values, values if row["name"] else ("item", "qty"))
    contract = dict(amount=facts["amount"])
    schedule = facts["payment_schedule"]
    if facts["balance_date"]:
        contract["balance_date"] = facts["balance_date"]
    if len(schedule) == 2:
        # An installment is not necessarily a deposit. Bind only on explicit confirmation.
        contract.update(deposit=schedule[0]["payment_amount"], deposit_date=schedule[0]["due_date"])
    facts["contract_form"] = bind(type(step_form("contract", {})), "contract", contract, contract)
    return facts


def preview(request, name, revision):
    """Return prefixed native forms and the exact read-only evidence for owner review."""
    return _review(_read(request, name, revision)[2])


def _checked_forms(facts, data):
    review = _review(facts, data)
    all_forms = [review["order_form"], *(r["form"] for r in review["designs"]), review["contract_form"]]
    # Reject extra business fields, disabled-field overrides and scalar duplicates.
    allowed = {"csrfmiddlewaretoken", "name", "action", "revision", "approval", "confirm",
               "confirm_mappings", "confirm_deposit"}
    for form in all_forms:
        for field, spec in form.fields.items():
            key = form.add_prefix(field)
            if not spec.disabled:
                allowed.add(key)
            if not isinstance(spec, forms.MultipleChoiceField):
                _require(len(data.getlist(key)) <= 1, "同一资料重复提交，请重新核对。")
    _require(not set(data).difference(allowed), "原单资料不可改写，请重新读取。")
    valid = [form.is_valid() for form in all_forms]
    if not all(valid):
        raise Incomplete(review)
    return review


def _step(order, owner, kind, form, review):
    try:
        details = validate(order, form.cleaned_data.copy(), kind, state(order))
    except ValidationError as error:
        form.add_error(None, error)
        raise Incomplete(review) from error
    row = TradeStep.objects.create(order=order, actor=owner, kind=kind, details=details)
    order.revision += 1
    order.save(update_fields=["revision", "updated"])
    return row


def _register(conn, owner, order, additions):
    if not additions:
        return
    for row in additions:
        key, source, value = row["key"], row["source"], row["target"]
        if source:
            conn.mappings.setdefault(key, {})[source] = value
        else:
            conn.mappings[key] = value
    binding.touch(conn)
    binding.audit(conn, owner, "原单基础资料核对", order=order, key="so",
                  additions=additions, revision=conn.revision)


def _persist(conn, owner, review, basis, raw):
    order = TradeOrder.objects.create(owner=owner, **review["order_form"].cleaned_data)
    sources, rates = [], {}
    for row in review["designs"]:
        design = _step(order, owner, "design", row["form"], review)
        sources.append(dict(step=design.pk, line=row["line"], item=row["item"]))
        rates[row["item"]] = row["rate"]
    contract = _step(order, owner, "contract", review["contract_form"], review)
    _register(conn, owner, order, review["mapping_additions"])
    # Native TradeStep creation has already enqueued this order.
    queue = ErpOrder.objects.select_for_update().get(order=order, connection=conn)
    queue.parameters.update(rates=rates, sales_date=review["sales_date"])
    plan = service.proposals(conn, queue, order)["so"]
    _require(not plan["blocked"] and plan["source"] == contract.pk,
             plan["blocked"] or "原单与本地合同不一致。")
    # The planner's digest tracks native changes. A submitted order has its
    # own pricing-rule flag, customer PO and schedule, which must survive
    # refresh. Verify the planned quantities, dates and rates against the
    # original, preserving the remote-only checks in the stored read basis.
    expected = dict(basis)
    for field, value in plan["payload"].items():
        if field != "ignore_pricing_rule":
            expected[field] = value
    checked = service.verification(SO, expected, raw, conn.company)
    _require(checked[0] == "posted", checked[2] or _CHANGED)
    document = ErpDocument(tracking=queue, key="so", origin=conn.origin, doctype=SO, source=contract,
                           label=plan["label"], payload=expected, digest=plan["digest"])
    service.apply_read(document, checked, raw)
    service.bump(queue, checked=True)
    check = service.proposals(conn, queue, order)["so"]
    _require(not check["blocked"] and check["digest"] == plan["digest"], _CHANGED)
    binding.audit(conn, owner, "带入已提交销售单", order=order, key="so", name=document.name,
                  modified=document.modified, contract=contract.pk, lines=sources, basis=plan["digest"],
                  reviewed=review["approval"], read_basis=service.digest(expected), revision=conn.revision)
    return order


def adopt(request, name, revision, approval):
    """Re-read, validate and atomically create one complete native order and its posted link."""
    data = request.POST
    _require(request.method == "POST" and data.getlist("confirm") == ["yes"]
             and data.getlist("name") == [name] and data.getlist("revision") == [str(revision)]
             and data.getlist("approval") == [approval] and isinstance(approval, str) and len(approval) == 64,
             "请在核对页确认原单、每件单位、款式资料和合同依据。")
    conn, phase, facts, basis, client = _read(request, name, revision)
    _require(constant_time_compare(facts["approval"], approval), _CHANGED)
    _require(not facts["mapping_additions"] or data.getlist("confirm_mappings") == ["yes"],
             "请单独确认本次新增的企业基础资料映射。")
    _require(len(facts["payment_schedule"]) != 2 or data.getlist("confirm_deposit") == ["yes"],
             "请先核实两笔付款计划确为合同定金和尾款。")
    review = _checked_forms(facts, data)
    # No ERP call while holding database locks. Catch changes during the
    # master checks as well as changes between preview and confirmation.
    raw = remote.get(client, SO, name)
    latest, current_basis = _project(conn, raw, name)
    _require(current_basis == basis and latest["modified"] == review["modified"]
             and [(r["line"], r["name"]) for r in latest["designs"]]
             == [(r["line"], r["name"]) for r in review["designs"]], _CHANGED)
    try:
        with transaction.atomic(durable=True), localcontext() as ctx:
            ctx.prec = 64
            owner, locked = _recheck(request, conn, phase, lock=True)
            _unused(locked, name)
            return _persist(locked, owner, review, basis, raw)
    except IntegrityError as exc:
        # A concurrent manual link or import wins. All native rows, queued
        # effects, mapping changes and audit records roll back together.
        raise Problem("内部单号或原单关联已变化，请刷新并检查已有订单。") from exc
