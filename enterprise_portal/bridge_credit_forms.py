"""One owner-confirmed, local adjustment basis per native event. No remote effects."""
import re
from decimal import Decimal, localcontext

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import bridge_finance, bridge_mapping, bridge_service as service, bridge_stock
from .bridge_connection import audit, endpoint
from .bridge_remote import Problem
from .policy import can_view_business_workflows
from .trade_domains import for_owner
from .bridge_snapshot import state
from .trade_reconciliation import KINDS, _order_ledger


CUSTOMER = "customer_credits"
SUPPLIER = "supplier_adjustments"
INVALID = (AttributeError, TypeError, ValueError, IndexError, KeyError, ArithmeticError, ValidationError)
INCOMPLETE = "本单依据不完整或格式有误，请核对原始记录并刷新。"


def _require(ok, message):
    if not ok:
        raise Problem(message)


def _day(value):
    _require(bridge_mapping.day(value) == value, "请按年、月、日核对单据日期。")
    return value


def _positive(value):
    _require(isinstance(value, str) and len(value) <= 24 and re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", value),
             "请输入大于零的数值，最多 6 位小数。")
    return bridge_mapping.number(value)


def _amount(value):
    n = Decimal(str(value))
    _require(n.is_finite() and abs(n) < 10**18 and n.as_tuple().exponent >= -12, INCOMPLETE)
    return n


def _reference(value):
    _require(isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= 120
             and "<" not in value and ">" not in value, "请填写可核对的调整凭证号，最多 120 字。")
    return value.strip()


def _single(data):
    _require(len(data["items"]) == 1 and data["items"][0].get("name"),
             "请核对原件行号。多行或含赠品的收货请先人工核对计费行。")
    return data["items"][0]


def _plain(data):
    _require(not data.get("taxes") and not any(_amount(data.get(k) or 0) for k in (
        "total_taxes_and_charges", "discount_amount", "additional_discount_percentage", "update_stock"))
        and _amount(data.get("conversion_rate", 1)) == 1,
        "原单涉及税费、折扣、汇率或库存联动，请先人工核对。")


class _Review:
    """Use the same native ledger and planners for display and the locked save."""

    def __init__(self, order, queue, conn, *, lock=False):
        _require(conn.owner_id == order.owner_id == queue.connection_id and queue.order_id == order.pk,
                 "请选择本企业已纳入核对的订单。")
        _require(conn.enabled and endpoint() == (conn.origin, conn.instance), "请先核对并启用本企业 ERP 连接。")
        _require(not queue.error, "上次回读失败，请先刷新本单核对结果。")
        self.domains = for_owner(order.owner_id)
        self.order, self.conn, self.params = order, conn, queue.parameters
        self.today = timezone.localdate().isoformat()
        self.snap = state(order)
        self.steps = {r.pk: r for r in self.snap["rows"]}
        self.ledger = _order_ledger(order, rows=[r for r in self.steps.values() if r.kind in KINDS])
        self.refunds = {str(p["id"]): p for p in self.ledger["payments"] if p["direction"] == "客户退款"}
        self.receipts = {str(r.pk): r for r in self.snap["groups"].get("stock", ())
                         if r.details.get("movement") == "到货验收"
                         and str(r.pk) in self.params.get("supplier_returns", {})}
        docs = queue.documents.all()
        self.docs = {d.key: d for d in (docs.select_for_update() if lock else docs)}
        self.plans = {}
        cfg = dict(conn.mappings, company=conn.company, currency=conn.currency, order=self.params)
        self.links = service.links_for(self.docs)
        for enabled, module in ((self.domains.sales and self.refunds, bridge_finance),
                                (self.domains.production and self.receipts, bridge_stock)):
            if enabled:
                self.plans.update({p["key"]: p for p in module.plans(order, self.snap, cfg, self.links)})

    def posted(self, key, kind, source, *, replan=False):
        doc = self.docs.get(key)
        problem = f"请核对本单 {key} 的原件和明细，提交并刷新 ERP 回读。"
        _require(doc and doc.source_id == source and source in self.steps and doc.doctype == kind
                 and doc.origin == self.conn.origin and doc.checked and not doc.note
                 and doc.state == "posted" and doc.docstatus == 1 and doc.name and doc.modified
                 and doc.payload and doc.digest == service.digest([source, kind, doc.payload]), problem)
        data = doc.current
        _require(data["name"] == doc.name and data["modified"] == doc.modified
                 and type(data["docstatus"]) is int and data["docstatus"] == 1
                 and data["company"] == self.conn.company
                 and (kind == "Payment Entry" or data["currency"] == self.conn.currency)
                 and data.get("status") not in ("Draft", "Cancelled", "Closed", "Stopped", "On Hold")
                 and _amount(data.get("is_return") or 0) == int(key.startswith("pr-return:")), problem)
        if replan:
            p = self.plans.get(key)
            _require(p and not p["reason"] and p["source"] == source and p["payload"] == doc.payload,
                     (p and p["reason"]) or f"原单 {key} 与当前业务或映射不符，请先核对。")
        return data

    def customer(self, source):
        _require(self.domains.sales and source in self.refunds, "请在销售业务中选择本单客户退款。")
        p = self.refunds[source]
        _require(not self.snap.get("payment_issue") and p["verified"] and not p["issue"]
                 and p["currency"] == self.conn.currency == self.steps[p["id"]].details.get("currency", p["currency"]),
                 "请先由另一人按本单合同、原币金额和退款凭证核销本笔退款。")
        _require("pay:" + source not in self.docs and "sinv-credit:" + source not in self.docs,
                 "退款或红字发票已有记录或待查回执，请单独核对，不能改配。")
        sale = self.plans.get("sinv")
        _require(sale, "请先核对出运记录和已提交的销售发票。")
        self.posted("so", "Sales Order", p["basis"]["contract"])
        self.posted("dispatch", "Delivery Note", sale["source"])
        invoice = self.posted("sinv", "Sales Invoice", sale["source"], replan=True)
        _plain(invoice)
        _require(not invoice.get("return_against"), "请核对销售发票的原件及已有冲减。")
        # The existing refund proposal identifies verified, earlier incoming payments.
        refund = self.plans.get("pay:" + source)
        _require(refund and not refund["reason"] and refund["requires"],
                 (refund and refund["reason"]) or "请先核对本单已提交的原收款。")
        for key in refund["requires"]:
            _require(key.startswith("pay:"), "请先核对原收款关联。")
            self.posted(key, "Payment Entry", self.plans[key]["source"], replan=True)
        start, end = _day(invoice["posting_date"]), p["day"].isoformat()
        _require(start <= end <= self.today, "请核对销售发票和退款的先后日期。")
        choices = []
        for code in self.snap["items"]:
            sku = self.conn.mappings["items"][code]
            row, = [r for r in invoice["items"] if r["item_code"] == sku]
            qty, rate = _amount(row["qty"]), _amount(row["rate"])
            _require(row.get("name") and qty * rate == _amount(row["amount"]), "请核对原发票明细金额和行号。")
            for past in self.params.get(CUSTOMER, {}).values():
                if past["item"] == code:
                    qty -= Decimal(_positive(past["qty"]))
            _require(qty >= 0, "既有红字依据超出原发票数量，请先核对。")
            if qty * rate >= p["amount"]:
                choices.append(dict(code=code, sku=sku, rate=format(rate, "f"), unit=row["uom"],
                                    remaining=format(qty, "f"), line=row["name"]))
        _require(choices, "原发票单行可调整金额不足，请核对已登记数量和本次退款。")
        return dict(invoice=invoice["name"], ref=p["ref"], amount=format(p["amount"], "f"),
                    choices=choices, earliest=start, latest=end)

    def supplier(self, source):
        _require(self.domains.production and source in self.receipts, "请选择本单已登记退货的生产验收记录。")
        receipt = self.receipts[source]
        material = self.snap["materials"][receipt.details["material"]]
        identity = material.details["vendor"], material.details["purchase"]
        _require(not self.ledger["ap_issue"], "请先核对本单采购约定及付款分配。")
        _require("pinv-credit:" + source not in self.docs, "已有采购红字记录或待查回执，请先核对。")
        po = self.posted(f"po:{material.pk}", "Purchase Order", material.pk)
        pr = self.posted("pr:" + source, "Purchase Receipt", receipt.pk, replan=True)
        ret = self.posted("pr-return:" + source, "Purchase Receipt", receipt.pk, replan=True)
        try:
            bridge_stock._readback(self.plans["pr-return:" + source], self.links)
        except bridge_stock._Blocked as exc:
            raise Problem(str(exc)) from None
        line, back = _single(pr), _single(ret)
        proof = self.params["supplier_returns"][source]
        count, rate, qty = _amount(line["qty"]), _amount(line["rate"]), Decimal(_positive(proof["qty"]))
        terms = next((r for r in self.ledger["ap"] if (r["vendor"], r["purchase"]) == identity), None)
        _require(terms and terms["full"] and not terms["changed"] and not terms["advance"]
                 and terms["total"] == count * rate == _amount(po["grand_total"]),
                 "请先核对到齐数量及采购约定。分批、预付款或含其他费用时请人工核对。")
        reason = "请核对原收货、退货行、供应商、单价、单位、数量及实际金额。"
        _require(proof["confirmed"] is True and count >= qty and rate > 0
                 and ret["return_against"] == pr["name"] and back["purchase_receipt_item"] == line["name"],
                 reason)
        mappings = self.conn.mappings
        expense = mappings.get("received_not_billed") or mappings.get("expense_account")
        _require(expense and mappings.get("cost_center") and mappings.get("payable_account"),
                 "请先核对应付科目、收货暂估或费用科目和成本中心。")
        for doc, row, total, key in ((pr, line, count * rate, "pr:"), (ret, back, -qty * rate, "pr-return:")):
            payload = self.docs[key + source].payload
            _require(doc["supplier"] == payload["supplier"] and doc["posting_date"] == payload["posting_date"]
                     and _amount(doc["grand_total"]) == _amount(row["amount"]) == total
                     and not doc.get("taxes") and not _amount(doc["total_taxes_and_charges"])
                     and not _amount(doc.get("discount_amount") or 0)
                     and not _amount(doc.get("additional_discount_percentage") or 0), reason)
        earliest = _day(ret["posting_date"])
        key = "pinv:" + source
        bills = self.params.get("purchase_bills", {})
        bill = bills.get(key)
        tax = self.params.get("taxes", {}).get(key, 0)
        _require(not _amount(tax["amount"] if isinstance(tax, dict) else tax), "含税费来票请先人工核对。")
        if key in self.docs:
            # The normal gross PI planner is deliberately held after a stock return.
            # Check the preserved submitted original against this exact paid receipt line.
            pi = self.posted(key, "Purchase Invoice", receipt.pk)
            _plain(pi)
            item = _single(pi)
            msg = "请核对已提交的原采购发票、原来票、应付科目和收货明细。"
            _require(not bridge_finance._returned(pi) and qty * rate <= _amount(pi["outstanding_amount"]) <= count * rate,
                     "原发票已有冲减或未结余额不符，请先核对已付、已冲金额。")
            _require(pi["supplier"] == pr["supplier"] and pi["credit_to"] == mappings["payable_account"]
                     and item["pr_detail"] == line["name"] and item["purchase_receipt"] == pr["name"]
                     and item["purchase_order"] == line["purchase_order"]
                     and item["po_detail"] == line["purchase_order_item"]
                     and item["item_code"] == line["item_code"] and item["uom"] == line["uom"]
                     and _amount(item["rate"]) == rate and _amount(item["qty"]) == count
                     and _amount(item["amount"]) == _amount(pi["grand_total"]) == count * rate
                     and item["cost_center"] == mappings["cost_center"] and item["expense_account"] == expense
                     and _day(pi["due_date"]) == terms["due"].isoformat() >= _day(pi["posting_date"]), msg)
            _require(pi["posting_date"] == (bill["bill_date"] if key in bills else pr["posting_date"])
                     and pi.get("bill_no") == self.docs[key].payload.get("bill_no"), msg)
            if key in bills:
                _require(pi["bill_no"] == bill["bill_no"] and pi["bill_date"] == bill["bill_date"]
                         and bill.get("due_date", pi["due_date"]) == pi["due_date"]
                         and _amount(bill["amount"]) == count * rate, msg)
            mode, amount, invoice = "debit", qty * rate, pi["name"]
            earliest = max(earliest, pi["posting_date"])
        else:
            _require(key not in bills, "已登记原来票，请先核实原发票，不能覆盖或另开净额票。")
            _require(not _amount(pr.get("per_billed") or 0) and not _amount(line.get("billed_amt") or 0),
                     "原收货已有开票金额，请先关联并核对原发票。")
            mode, amount, invoice = "net", (count - qty) * rate, ""
            _require(amount > 0, "全数退回无应开净额，请核对原件。")
            _require(earliest <= terms["due"].isoformat(), "退货晚于原采购账期，请先人工核对来票和到期日。")
        _require(earliest <= self.today, "退货或原发票日期尚未到，请核对原件。")
        return dict(mode=mode, amount=format(amount, "f"), earliest=earliest, latest=self.today,
                    due=terms["due"].isoformat() if mode == "net" else "", invoice=invoice,
                    receipt=pr["name"], returned=ret["name"], ref=proof["reference"], supplier=pr["supplier"],
                    sku=line["item_code"], unit=line["uom"], count=format(count, "f"), qty=proof["qty"],
                    rate=format(rate, "f"))

    def collect(self, field, source):
        _require(field in (CUSTOMER, SUPPLIER), "请选择客户红字或供应商调整依据。")
        _require(source not in self.params.get(field, {}), "已有确认依据，不能重复登记或覆盖。")
        return self.customer(source) if field == CUSTOMER else self.supplier(source)

    def check_reference(self, field, ref, facts):
        # Supplier bill numbers are unique per mapped supplier, not across unrelated factories.
        if field == SUPPLIER:
            for row in self.snap["groups"]["stock"]:
                if row.details.get("movement") != "到货验收":
                    continue
                source = str(row.pk)
                material = self.snap["materials"][row.details["material"]]
                if self.conn.mappings["suppliers"][material.details["vendor"]] != facts["supplier"]:
                    continue
                bill = self.params.get("purchase_bills", {}).get("pinv:" + source)
                prior = self.params.get(SUPPLIER, {}).get(source)
                _require(not bill or _reference(bill["bill_no"]).casefold() != ref.casefold(),
                         "该供应商来票号已登记，请填写独立的调整凭证号。")
                _require(not prior or _reference(prior["reference"]).casefold() != ref.casefold(),
                         "该供应商调整凭证已使用，请勿重复登记。")
        else:
            for past in self.params.get(CUSTOMER, {}).values():
                _require(past["confirmed"] is True and _reference(past["reference"]).casefold() != ref.casefold(),
                         "红字凭证已使用或历史依据待核，请勿重复登记。")

    def validate(self, field, source, data):
        facts = self.collect(field, source)
        ref, day = _reference(data.get("reference")), _day(data.get("day"))
        _require(facts["earliest"] <= day <= facts["latest"],
                 f"请核对凭证日期，应在 {facts['earliest']} 至 {facts['latest']} 之间。")
        self.check_reference(field, ref, facts)
        result = dict(confirmed=True, day=day, reference=ref)
        if field == CUSTOMER:
            qty = _positive(data.get("qty"))
            choice = next((c for c in facts["choices"] if c["code"] == data.get("item")), None)
            _require(choice and Decimal(qty) <= Decimal(choice["remaining"])
                     and Decimal(qty) * Decimal(choice["rate"]) == Decimal(facts["amount"]),
                     "请按原发票款式、剩余数量及原单价核对，红字金额须等于本笔已核销退款。")
            result.update(item=choice["code"], qty=qty)
        else:
            due, amount = _day(data.get("due_date")), _positive(data.get("amount"))
            _require(data.get("mode") == facts["mode"], "请按是否已有原发票核对净额来票或红字凭证。")
            _require(Decimal(amount) == Decimal(facts["amount"]), "凭证金额与实际退货及计费明细不符。")
            _require(due >= day and (not facts["due"] or due == facts["due"]),
                     "实际到期日不能早于单据日期，净额来票须与已确认采购账期一致。")
            result.update(mode=facts["mode"], amount=amount, due_date=due)
        return result, facts


def context(order, queue, conn):
    """Read-only include context. The enclosing view verifies the enterprise session."""
    if not conn or not queue or not order or not can_view_business_workflows(order.owner):
        return {}
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            review = _Review(order, queue, conn)
            rows = []
            for field, enabled, events in ((CUSTOMER, review.domains.sales, review.refunds),
                                           (SUPPLIER, review.domains.production, review.receipts)):
                if not enabled:
                    continue
                for source in events:
                    row = dict(field=field, source=source, customer=field == CUSTOMER)
                    saved = queue.parameters.get(field, {})
                    if source in saved:
                        if isinstance(saved[source], dict) and saved[source].get("confirmed") is True:
                            row["saved"] = saved[source]
                        else:
                            row["error"] = "已有历史依据待核，不可覆盖，请先核对原记录。"
                    else:
                        try:
                            row.update(review.collect(field, source))
                        except Problem as exc:
                            row["error"] = str(exc)
                        except INVALID:
                            row["error"] = INCOMPLETE
                    rows.append(row)
            return dict(rows=rows, currency=conn.currency) if rows else {}
    except Problem as exc:
        return {"error": str(exc)}
    except INVALID:
        return {"error": INCOMPLETE}


@transaction.atomic
def record(owner, oid, revision, version, data):
    """Confirm a local basis only. Parent verifies session, CSRF and the action."""
    _require(data.get("confirm") == "yes" and not (
        hasattr(data, "getlist") and any(len(data.getlist(k)) != 1 for k in data)),
        "请逐项核对并明确确认本次调整依据。")
    _require(getattr(owner, "is_authenticated", False) and owner.is_active, "仅限企业业务负责人。")
    owner = get_user_model().objects.select_for_update().filter(pk=owner.pk).first()
    _require(owner and can_view_business_workflows(owner), "仅限企业业务负责人。")
    conn, queue, order = service.lock_queue(owner, oid, revision, version)
    field, source = data.get("field"), data.get("source")
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            review = _Review(order, queue, conn, lock=True)
            value, facts = review.validate(field, source, data)
            queue.parameters.setdefault(field, {})[source] = value
    except INVALID:
        raise Problem(INCOMPLETE) from None
    service.bump(queue)
    audit(conn, owner, "确认开票调整依据", order=order, key=field, source=source, value=value,
          version=queue.version, configuration=conn.revision, currency=conn.currency, amount=facts["amount"],
          invoice=facts["invoice"], returned=facts.get("returned", ""))
