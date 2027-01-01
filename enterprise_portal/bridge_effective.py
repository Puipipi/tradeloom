"""Local, read-only consequences of reviewed ERP postings for native trade views."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, prefetch_related_objects
from django.utils import timezone

from .bridge_master import _number as _decimal
from .bridge_remote import Problem

_gross = ContextVar("bridge_effective_gross", default=False)
_ZERO = Decimal(0)
_INVALID = (KeyError, IndexError, ValueError, AttributeError, TypeError, ArithmeticError, Problem, ValidationError)


@contextmanager
def gross():
    """Replanning and ERP evidence always use the original native quantities."""
    token = _gross.set(True)
    try:
        yield
    finally:
        _gross.reset(token)


def _neutral():
    return dict(ar=_ZERO, ap={}, ar_hold=False, ap_hold=set(), returns={}, stock_hold=set())


def _number(value, *, signed=False):
    number = _decimal(value)
    _need(signed or number >= 0)
    return number


def _need(ok):
    if not ok:
        raise ValueError


def _projected(kind, payload, view):
    """Recheck the retained fields. Omitted ERP fields are never reconstructed."""
    from . import bridge_master as master

    if kind == "Work Order":
        return  # Read-only association checked by service.proposals and its binding audit.
    fields = (master._TRADE | master._STOCK_FIELDS | master._PAYMENT_FIELDS |
              {"company", "currency", "posting_date", "supplier", "customer", "debit_to",
               "credit_to", "bill_no", "bill_date", "po_no", "po_date"})
    if kind in master._INVOICES and payload.get("is_return"):
        fields |= master._CREDIT_FLAGS | master._BILLING_FLAGS[kind]
        _need(all(view.get(k) is not None for k in fields & payload.keys() if k in master._FLAGS))
    master._compare({k: payload[k] for k in fields & payload.keys()}, view, "单据")
    tables = master._tables(kind, payload, view)
    if kind == "Payment Entry":
        master._payment(payload, view, tables)
        return
    _need(master._flag(view.get("is_return")) == master._flag(payload.get("is_return"))
          and not master._flag(view.get("update_stock"))
          and (view.get("return_against") or None) == (payload.get("return_against") or None))
    total = _ZERO
    for row, actual in tables["items"]:
        kept = master._ITEM_FIELDS | {"expense_account", "income_account", "cost_center"}
        master._compare({k: row[k] for k in kept & row.keys()}, actual, "明细")
        master._linked(row, actual)
        if kind != "Stock Entry":
            amount = master._number(row["qty"]) * master._number(row["rate"])
            master._derived(actual, "amount", amount, required=True)
            total += amount
    if kind != "Stock Entry":
        # A normal SI/PI projection omits disable_rounded_total. ERP writes zero
        # into the inactive field. It does not mean that the invoice is free.
        retained = view
        if (kind in master._INVOICES and master._flag(payload.get("disable_rounded_total"))
                and "disable_rounded_total" not in view and view.get("rounded_total") is not None):
            _need(_decimal(view["rounded_total"]) in (0, _decimal(view["grand_total"])))
            retained = {k: v for k, v in view.items() if k != "rounded_total"}
        payable = master._commercial(payload, retained, total, tables["taxes"])
        if kind in master._INVOICES and payload.get("is_return"):
            master._invoice_return(kind, payload, view, payable)


class _Batch:
    """One fresh gross plan, with verification restricted to each affected dependency tree."""

    def __init__(self, queue, conn, steps):
        from . import bridge_service as service
        from .bridge_models import ErpAudit
        from .trade_readiness import receipt_conflicts

        self.queue, self.conn, self.steps = queue, conn, steps
        self.plans = service.proposals(conn, queue, queue.order)
        self.checked = {}
        self.names = Counter((d.doctype, d.name.casefold()) for p in self.plans.values()
                             if (d := p.get("document")) and d.name)
        self.approvals = defaultdict(list)
        rows = ErpAudit.objects.filter(
            order_id=queue.pk, connection_id=conn.pk, actor_id=conn.pk,
            event__in=("批准提交", "核对关联", "带入已提交销售单", "关联生产工单", "确认业务依据", "确认开票调整依据"))
        for key, event, evidence in rows.order_by("-pk").values_list("key", "event", "evidence"):
            if isinstance(evidence, dict):
                self.approvals[key].append((event, evidence))
        stock = [r for r in steps.values() if r.kind == "stock"]
        self.disputed = {r["material"] for r in receipt_conflicts({"groups": {"stock": stock}})}

    def basis(self, field, source):
        value = self.queue.parameters[field][source]
        event = "确认业务依据" if field == "supplier_returns" else "确认开票调整依据"
        recorded = next((row for action, row in self.approvals[field]
                         if action == event and row.get("source") == source), None)
        _need(value["confirmed"] is True and value["reference"].strip()
              and value["day"] <= timezone.localdate().isoformat()
              and recorded and recorded["value"] == value and recorded["version"] <= self.queue.version)
        return value

    def posted(self, key, path=frozenset()):
        from . import bridge_service as service

        if key in self.checked:
            return self.checked[key]
        _need(key not in path)
        p = self.plans[key]
        d = p["document"]
        _need(d and not p["blocked"] and not p.get("reason") and p["payload"]
              and p["key"] == d.key == key and d.tracking_id == self.queue.pk
              and d.source_id == p["source"] and d.source_id in self.steps
              and d.origin == self.conn.origin and d.doctype == p["doctype"]
              and d.state == "posted" and d.docstatus == 1 and d.checked and d.checked <= self.queue.checked
              and d.modified and not d.note and d.name.strip() and self.names[d.doctype, d.name.casefold()] == 1
              and d.digest == p["digest"] == service.digest([d.source_id, d.doctype, p["payload"]]))
        view = d.current
        _need(view["company"] == self.conn.company and view["name"] == d.name and view["modified"] == d.modified
              and view.get("doctype", d.doctype) == d.doctype and not view.get("is_cancelled")
              and type(view["docstatus"]) is int and view["docstatus"] == 1
              and view.get("status") not in ("Draft", "Cancelled", "Closed", "Stopped", "On Hold")
              and view.get("currency", self.conn.currency) == self.conn.currency)
        # Inbound sales orders keep a second, richer read-back basis on the approval.
        event, approval = next((a for a in self.approvals[key] if a[1].get("name") == d.name), (None, {}))
        _need(approval.get("basis") == d.digest and approval.get("source", d.source_id) == d.source_id)
        if event == "带入已提交销售单":
            _need(key == "so" and approval["contract"] == d.source_id and approval["read_basis"] == service.digest(d.payload))
        else:
            _need(((event == "批准提交" and approval["source"] == d.source_id
                    and approval["version"] <= self.queue.version and approval["configuration"] <= self.conn.revision)
                   or (event == "核对关联" and approval.get("state") == "posted")
                   or (event == "关联生产工单" and d.doctype == "Work Order"))
                  and service.digest([d.source_id, d.doctype, d.payload]) == d.digest)
        _projected(d.doctype, d.payload, view)
        for dep in p["requires"]:
            self.posted(dep, path | {key})
        self.checked[key] = view
        return view

    def outstanding(self, key, offset=_ZERO):
        """Use posted allocations only. A new proposal or draft cannot settle an invoice."""
        invoice = self.posted(key)
        target = self.plans[key]["doctype"], invoice["name"]
        due = _number(invoice["grand_total"], signed=True) - offset
        for pk, p in self.plans.items():
            doc = p["document"]
            if not pk.startswith("pay:") or not doc or doc.state in ("draft", "rejected"):
                continue
            if not any((r.get("reference_doctype"), r.get("reference_name")) == target
                       for source in (doc.payload, doc.current, p["payload"]) if isinstance(source, dict)
                       for r in (source.get("references") or []) if isinstance(r, dict)):
                continue
            for ref in self.posted(pk)["references"]:
                if (ref["reference_doctype"], ref["reference_name"]) == target:
                    due -= _number(ref["allocated_amount"], signed=True)
        _need(_number(invoice["outstanding_amount"], signed=True) == due)
        return due

    def customer(self, source):
        self.basis("customer_credits", source)
        key, payment = "sinv-credit:" + source, "pay:" + source
        note = self.posted(key)
        plan = self.plans[key]
        _need(plan["source"] == int(source) and "sinv" in plan["requires"]
              and note["return_against"] == self.posted("sinv")["name"]
              and note["update_outstanding_for_self"] == 1 and self.outstanding("sinv") >= 0)
        amount = -_number(note["grand_total"], signed=True)
        _need(amount > 0)
        refund = self.plans[payment]["document"]
        # The invoice correction exists even before the separate refund posts.
        if not refund or refund.state in ("draft", "rejected"):
            _need(self.outstanding(key) == -amount)
            return amount, True
        paid = self.posted(payment)
        _need(key in self.plans[payment]["requires"] and self.outstanding(key) == 0
              and _number(paid["total_allocated_amount"]) == amount and _number(paid["unallocated_amount"]) == 0)
        return amount, False

    def returned(self, source, code):
        evidence = self.basis("supplier_returns", source)
        key, original = "pr-return:" + source, "pr:" + source
        doc = self.posted(key)
        qty = _number(evidence["qty"])
        receipt = self.posted(original)
        _need(code not in self.disputed and self.plans[key]["source"] == int(source)
              and abs(_decimal(receipt.get("returned_qty") or 0)) in (0, qty)
              and original in self.plans[key]["requires"] and doc["return_against"] == receipt["name"]
              and qty > 0 and qty == -sum(_number(r["qty"], signed=True) for r in doc["items"]))
        return qty

    def supplier(self, source):
        basis = self.basis("supplier_adjustments", source)
        key, ret = "pinv:" + source, "pr-return:" + source
        reduction = -_number(self.posted(ret)["grand_total"], signed=True)
        gross_total = _number(self.posted("pr:" + source)["grand_total"])
        invoice = self.posted(key)
        debit = basis["mode"] == "debit"
        _need(reduction > 0 and self.plans[key]["source"] == int(source)
              and _number(invoice["grand_total"]) == (gross_total if debit else gross_total - reduction))
        if debit:
            credit = "pinv-credit:" + source
            note = self.posted(credit)
            _need({ret, key}.issubset(self.plans[credit]["requires"]) and self.plans[credit]["source"] == int(source)
                  and note["return_against"] == invoice["name"] and note["update_outstanding_for_self"] == 0
                  and -_number(note["grand_total"], signed=True) == reduction == _number(basis["amount"]))
        else:
            _need(basis["mode"] == "net" and ret in self.plans[key]["requires"]
                  and _number(basis["amount"]) == gross_total - reduction)
        _need(self.outstanding(key, reduction if debit else _ZERO) >= 0)
        return reduction


def _targets(queue):
    customer, supply = set(), set()
    for field, keys in (("customer_credits", customer), ("supplier_returns", supply),
                        ("supplier_adjustments", supply)):
        data = queue.parameters.get(field, {})
        keys.update(data if isinstance(data, dict) else {"*"})
    if queue.linked:
        for key in queue.documents.filter(_ADJUSTMENTS).values_list("key", flat=True):
            (customer if key.startswith("sinv-credit:") else supply).add(key.partition(":")[2])
    return customer, supply


def _scope(steps, sources):
    materials = {r.details["material"]: r.details for r in steps.values()
                 if r.kind == "material" and isinstance(r.details, dict)
                 and isinstance(r.details.get("material"), str)}
    scope = {}
    for source in sources:
        code, pair = "*", "*"
        try:
            _need(str(int(source)) == source)
            row = steps[int(source)]
            _need(row.kind == "stock" and row.details["movement"] == "到货验收")
            name = row.details["material"]
            _need(isinstance(name, str) and name.strip())
            code = name
            item = materials.get(code, {})
            vendor = row.details.get("accepted_vendor", item.get("vendor"))
            purchase = row.details.get("accepted_purchase", item.get("purchase"))
            if all(isinstance(v, str) and v.strip() for v in (vendor, purchase)):
                pair = vendor, purchase
        except _INVALID:
            pass
        scope[source] = code, pair
    return scope


def _held(customer, scope):
    result = _neutral()
    result["ar_hold"] = bool(customer)
    for code, pair in scope.values():
        result["stock_hold"].add(code)
        result["ap_hold"].add(pair)
    return result


def _evaluate(batch, customer, scope, domains):
    result = _neutral()
    for source in customer:
        try:
            _need(domains.sales)
            amount, hold = batch.customer(source)
            result["ar"] += amount
            result["ar_hold"] |= hold
        except _INVALID:
            result["ar_hold"] = True
    for source, (code, pair) in scope.items():
        try:
            _need(domains.production and code != "*" and pair != "*")
            result["returns"][int(source)] = batch.returned(source, code)
        except _INVALID:
            result["stock_hold"].add(code)
            result["ap_hold"].add(pair)
            continue
        try:
            result["ap"][pair] = result["ap"].get(pair, _ZERO) + batch.supplier(source)
        except _INVALID:
            result["ap_hold"].add(pair)
    return result


_ADJUSTMENTS = Q(key__startswith="pr-return:") | Q(key__startswith="sinv-credit:") | Q(key__startswith="pinv-credit:")


def _local(order):
    from .bridge_connection import endpoint
    from .bridge_models import ErpConnection, ErpDocument, ErpOrder
    from .trade_domains import for_owner

    queues = ErpOrder.objects.filter(pk=order.pk, order__owner_id=order.owner_id)
    linked = ErpDocument.objects.filter(_ADJUSTMENTS, tracking_id=OuterRef("pk"))
    queue = queues.select_related("order").annotate(linked=Exists(linked)).first()
    if not queue:
        return _neutral()
    if not isinstance(queue.parameters, dict):
        return _held(True, {"*": ("*", "*")})
    customer, sources = _targets(queue)
    if not customer and not sources:
        return _neutral()

    current = queue.order
    prefetch_related_objects([current], "steps")
    steps = {row.pk: row for row in current.steps.all()}
    scope = _scope(steps, sources)
    try:
        _need(current.revision == order.revision and current.currency == order.currency
              and current.customer == order.customer and current.due == order.due
              and queue.connection_id == current.owner_id and not queue.error and queue.checked
              and queue.updated <= queue.checked)
        conn = ErpConnection.objects.defer("protected").filter(
            pk=current.owner_id, owner__is_active=True, enabled=True).first()
        _need(conn and conn.checked and conn.checked <= queue.checked and conn.company.strip()
              and (conn.origin, conn.instance) == endpoint())
        domains = for_owner(current.owner_id)
        result = _evaluate(_Batch(queue, conn, steps), customer, scope, domains)
        # Pending also covers other events that have never been posted. The local
        # version and the last successful read, not a queue-wide flag, fence this batch.
        _need(for_owner(current.owner_id) == domains)
        stable = queues.filter(version=queue.version, updated=queue.updated, checked=queue.checked, error="",
                               connection_id=conn.pk, connection__revision=conn.revision, connection__enabled=True,
                               connection__updated=conn.updated, order__revision=current.revision,
                               order__updated=current.updated, order__owner__is_active=True)
        if not stable.exists():
            if not queues.exists():
                # Never return the old owner's material names or purchase keys.
                return _held(customer, {"*": ("*", "*")} if sources else {})
            return _held(customer, scope)
        return result
    except _INVALID:
        return _held(customer, scope)


def report_orders(orders):
    """Identify adjusted orders in the list query. Never cache this hint for a write."""
    from django.db import connections
    from .bridge_models import ErpDocument, ErpOrder
    linked = ErpDocument.objects.filter(_ADJUSTMENTS, tracking_id=OuterRef("pk"))
    requires_check = ErpOrder.objects.filter(pk=OuterRef("pk"))
    if connections[orders.db].vendor == "postgresql":
        # A malformed (non-object) configuration must still use the full hold checks.
        requires_check = requires_check.filter(
            ~Q(parameters__contains={}) |
            Q(parameters__has_any_keys=["customer_credits", "supplier_returns", "supplier_adjustments"]) |
            Exists(linked))
    return orders.annotate(_has_erp_adjustments=Exists(requires_check))


def report_state(order):
    """Only used while iterating the two read-only, prefetched report querysets."""
    from .trade_logic import state
    if getattr(order, "_has_erp_adjustments", True):
        return state(order)
    with gross():
        return state(order)


def effects(order):
    """Return only local amounts, native scopes and holds. Never initiate synchronization."""
    if _gross.get() or getattr(getattr(order, "_state", None), "adding", True):
        return _neutral()
    from .models import TradeOrder
    if not isinstance(order, TradeOrder):
        return _neutral()
    with gross(), localcontext() as ctx:
        ctx.prec = 96
        return _local(order)
