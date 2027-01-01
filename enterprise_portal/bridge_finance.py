"""Read-only invoice and cash proposals for one authorized, current trade snapshot.

Invoices consume submitted delivery/receipt rows. A settlement allocates one bank
movement. A finance review, an undo and a goods receipt never create cash.
"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, DecimalException, localcontext

from django.core.exceptions import ValidationError

from .trade_inspection import credited_quantity
from .trade_reconciliation import KINDS, _order_ledger

SI, PI, PE = "Sales Invoice", "Purchase Invoice", "Payment Entry"
BAD = (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, DecimalException, ValidationError)


class _Blocked(Exception):
    pass


def _check(ok, message):
    if not ok:
        raise _Blocked(message)


def _text(value, label):
    _check(isinstance(value, str) and value.strip() and value == value.strip(), f"请核对{label}。")
    return value


def _num(value, *, zero=False, negative=False):
    _check(isinstance(value, (Decimal, int, float, str)) and not isinstance(value, bool)
           and len(str(value)) <= 48 and "_" not in str(value), "请补齐有效的金额或数量。")
    n = Decimal(str(value))
    if negative:
        n = -n  # Validate the signed ERP field, then compare its magnitude.
    _check(n.is_finite() and (n >= 0 if zero else n > 0) and n < 10**18 and n.as_tuple().exponent >= -12,
           "金额、数量或精度异常，请核对原单。")
    return n


def _fmt(n):
    return format(n, "f")


def _day(value):
    if isinstance(value, date):
        value = value.isoformat()
    _check(isinstance(value, str) and date.fromisoformat(value).isoformat() == value, "请核对单据日期。")
    return value


def _zero(value):
    return value in (None, "") or _num(value, zero=True) == 0


def _single(rows, label):
    _check(len(rows) == 1, f"{label}缺失或无法唯一匹配，请核对原单。")
    return rows[0]


def _matching(doc, code, unit, rate, quantity):
    row = _single([r for r in doc.get("items", ()) if r.get("item_code") == code], "ERP 商品行")
    _text(row.get("name"), "ERP 明细行编号")
    _check(row.get("is_free_item") in (None, 0, "0") and row.get("uom") == row.get("stock_uom", unit) == unit
           and _num(row.get("conversion_factor", 1)) == 1
           and _num(row.get("rate")) == rate and _num(row.get("qty")) == quantity,
           "ERP 商品单位、数量或单价与本单不符。")
    _check(_zero(row.get("discount_amount")) and _zero(row.get("discount_percentage"))
           and ("amount" not in row or _num(row["amount"]) == quantity * rate), "请先核对明细折扣及实际计价金额。")
    return row


def _material_code(cfg, d):
    # The local material number is the BOM line/lot code. Inspection lot tags are not item identities.
    codes = cfg.get("materials", {})
    master = codes.get(d["erp_master"]) if d.get("erp_master") else None
    local = codes.get(d["material"])
    _check(not (master and local and master != local), "主料号与采购批号映射冲突，请核对物料。")
    return _text(master or local, "物料主码或采购批号映射")


def _portions(doc, code, unit, rate, paid, free, warehouse, *, receipt=False):
    """Validate distinct paid and zero-price rows by identity even for the same SKU."""
    rows = doc["items"]
    _check(len(rows) == bool(paid) + bool(free)
           and len({_text(r.get("name"), "明细编号") for r in rows}) == len(rows),
           "请核对计费与免费备品明细，须分行并保留原行编号。")
    found = {}
    for r in rows:
        flag = r.get("is_free_item")
        gift = flag in (1, "1")
        _check((gift or flag in (0, "0", None)) and gift not in found
               and r.get("item_code") == code and r.get("uom") == r.get("stock_uom", unit) == unit
               and _num(r.get("conversion_factor", 1)) == 1
               and (not warehouse or r.get("warehouse", warehouse) == warehouse)
               and _num(r.get("qty")) == (free if gift else paid)
               and (not receipt or _num(r.get("received_qty", r["qty"])) == _num(r["qty"]))
               and _zero(r.get("rejected_qty")), "请核对计费行、免费备品行的数量、单位与验收结果。")
        if gift:
            _check(_num(r["rate"], zero=True) == 0 and _zero(r.get("amount")) and _zero(r.get("net_amount"))
                   and _zero(r.get("billed_amt")), "免费备品须有独立的零价赠品行。")
        else:
            _matching({"items": [r]}, code, unit, rate, paid)
        found[gift] = r
    return found


def _returned(doc):
    try:
        return (doc.get("is_return") in (1, "1") or doc.get("return_against")
                or doc.get("status") in ("Return Issued", "Debit Note Issued", "Returned", "Partly Returned")
                or any(not _zero(r.get("returned_qty")) for r in [doc, *doc.get("items", ())]))
    except (*BAD, _Blocked):
        return True  # Signed returns or unreadable return quantities cannot support gross billing.


def _submitted(link):
    return isinstance(link, dict) and type(link.get("docstatus")) is int and link["docstatus"] == 1


def _read(link, company, party_field, party, currency, *, own=False):
    _check(link and (_submitted(link) or own and link.get("docstatus") == 0),
           "请先提交并回读对应 ERP 单据，已撤销的单据须人工核对。")
    name = _text(link.get("name"), "ERP 单号")
    data = link.get("data") or {}
    _check(data.get("name", name) == name and data.get("docstatus", link["docstatus"]) == link["docstatus"]
           and data.get("status") not in ("Cancelled", "Closed", "On Hold", "Stopped")
           and not (_submitted(link) and data.get("status") == "Draft")
           and data.get("is_return") in (None, "", 0, "0"), "ERP 单据已变更、关闭或退回，请重新核对。")
    _check(data.get("company") == company and data.get(party_field) == party, "ERP 公司或往来方与本单不符。")
    if currency:
        _check(data.get("currency") == currency, "ERP 单据币种不符，请核对原币及汇率。")
    return name, data


def _taxes(options, key, doc, subtotal):
    """Only explicit zero or one additive, fixed, invoice-level tax. Never parse free text."""
    choices = options.get("taxes", {})
    _check(isinstance(choices, dict), "请逐张核对税额。")
    setting = choices.get(key)
    remote = doc.get("total_taxes_and_charges")
    rows = doc.get("taxes") or []
    _check(_zero(doc.get("discount_amount")) and _zero(doc.get("additional_discount_percentage")),
           "请先核对整单折扣，不能自动分摊。")
    if key in choices:
        if isinstance(setting, dict):
            _check(set(setting) <= {"amount", "account_head"}, "暂不支持此税费口径，请先核对。")
            amount = _num(setting.get("amount"), zero=True)
        else:
            amount = _num(setting, zero=True)
    else:
        _check(not choices or all(k == "sinv" or k.startswith("pinv:") for k in choices),
               "税额须对应本单发票，请核对税费映射。")
        _check(remote is not None and _zero(remote) and remote != "", "请按发票核实税额，无税也请明确填 0。")
        amount = Decimal(0)
    _check((remote is None or _num(remote, zero=True) == amount)
           and _num(doc.get("grand_total")) == subtotal + amount, "出入库单合计、税额与计价明细不符。")
    if not amount:
        _check(not rows or all("tax_amount" in r and _num(r["tax_amount"], zero=True) == 0
                               and _zero(r.get("rate")) for r in rows), "请核对零税额与 ERP 税费明细。")
        return [], subtotal
    _check(isinstance(setting, dict), "请提供已确认的税费科目。")
    account = _text(setting.get("account_head"), "税费科目")
    if rows:
        line = _single(rows, "税费明细")
        _check(line.get("account_head") == account and _num(line.get("tax_amount")) == amount
               and line.get("charge_type", "Actual") == "Actual"
               and line.get("included_in_print_rate") in (None, "", 0, "0") and line.get("add_deduct_tax", "Add") == "Add"
               and line.get("category", "Total") == "Total", "税费需为单项价外税，请核对科目、税额和计税方式。")
    return [dict(charge_type="Actual", account_head=account, description=account,
                 tax_amount=_fmt(amount))], subtotal + amount


class _Finance:
    def __init__(self, order, snapshot, cfg, links):
        self.order, self.snapshot, self.cfg, self.links = order, snapshot, cfg, links
        self.options = cfg.get("order") or {}
        self.groups = snapshot.get("groups", {})
        self.result = {}
        self.totals = {}
        self.purchases = defaultdict(list)
        self.return_pairs = set()
        self.free_only = set()
        self.reserved = defaultdict(Decimal)
        self.document_counts = Counter((k.partition(":")[0], v["name"]) for k, v in links.items()
                                       if isinstance(v, dict) and isinstance(v.get("name"), str))
        self.receipts = []
        self.refunded = Decimal(0)
        self.materials = self._current("material", "materials", "material")
        self.styles = self._current("design", "items", "item")
        rows = snapshot.get("rows")
        if rows is None:
            rows = [r for k in KINDS for r in self.groups.get(k, ())]
        self.rows = sorted((r for r in rows if r.kind in KINDS), key=lambda r: r.pk)
        self.payments = [r for r in self.rows if r.kind == "payment"]
        self.scope_ok = all(getattr(r, "order_id", order.pk) == order.pk
                            for r in [*self.rows, *self.styles.values(), *self.materials.values(),
                                      *self.groups.get("invoice_info", ()), *self.groups.get("booking_info", ())])
        self.ledger = {}
        if self.scope_ok:
            try:
                self.ledger = _order_ledger(order, rows=self.rows)
            except BAD:
                # Keep the original source ids visible even if one historic row is unreadable.
                pass
        self.cash = {p["id"]: p for p in self.ledger.get("payments", ())}
        self.terms = {(p["vendor"], p["purchase"]): p for p in self.ledger.get("ap", ())}

    def _current(self, kind, attr, field):
        return self.snapshot.get(attr) or {r.details[field]: r for r in self.groups.get(kind, ())}

    def field(self, key, label):
        return _text(self.cfg.get(key), label)

    def map(self, key, value, label):
        return _text(self.cfg.get(key, {}).get(_text(value, label)), label + "映射")

    def unique(self, ref):
        name = self.links.get(ref, {}).get("name")
        _check(not name or self.document_counts[ref.partition(":")[0], name] == 1,
               "同一 ERP 单据关联多条记录，请核实，勿重复过账。")

    def plan(self, key, row, doctype, label, requires, build):
        proposal = dict(key=key, source=row.pk, doctype=doctype, label=label,
                        payload={}, requires=requires, reason="")
        self.result[key] = proposal
        try:
            _check(self.scope_ok and getattr(row, "order_id", self.order.pk) == self.order.pk,
                   "凭证与当前订单不符。")
            if key in self.links:
                _check(self.links[key].get("docstatus") in (0, 1), "ERP 已撤销或状态不明，请人工核对，勿重复建单。")
                self.unique(key)
            payload = build()
            for ref in requires:
                self.unique(ref)
            proposal["payload"] = payload
        except _Blocked as exc:
            proposal["reason"] = str(exc)
        except BAD:
            proposal["reason"] = "原始金额、日期、凭据或 ERP 映射不完整，请核对后重试。"
        if proposal["reason"] and self.links.get(key):
            proposal["reason"] += " 已有关联单据，请核对原单，勿重复过账。"

    def base(self, currency):
        _check(currency == self.field("currency", "公司本位币"), "原币与本位币不同，请核对真实汇率及账户，不能自动折算。")
        return dict(company=self.field("company", "公司"), currency=currency)

    def invoice(self, key, header, source, items, posting, due, expected=None):
        sales = key == "sinv"
        subtotal = sum(_num(r["qty"]) * _num(r["rate"]) for r in items)
        taxes, total = _taxes(self.options, key, source, subtotal)
        if taxes and not sales:
            taxes[0].update(category="Total", add_deduct_tax="Add")
        _check(expected is None or total == expected, "发票合计与确认金额不符。")
        _check(_day(due) >= _day(posting), "账期早于开票日期，请确认实际到期日。")
        _check(len(items) == len(source["items"]) and len({r["item_code"] for r in items}) == len(items)
               and all(len({r[k] for r in items}) == len(items)
                       for k in (("so_detail", "dn_detail") if sales else ("po_detail", "pr_detail"))),
               "出入库明细存在重复或漏项，请核对。")
        if not _submitted(self.links.get(key, {})):
            _check(_zero(source.get("per_billed")) and all(_zero(i.get("billed_amt")) for i in source["items"]),
                   "出入库单已有开票金额，请先核对原发票，勿重复开票。")
        payload = dict(header, posting_date=_day(posting), due_date=_day(due), items=items,
                       taxes_and_charges="", taxes=taxes, disable_rounded_total=1, ignore_pricing_rule=1)
        if key in self.links:
            party = "customer" if sales else "supplier"
            _, remote = _read(self.links[key], header["company"], party, header[party], header["currency"], own=True)
            field = "dn_detail" if sales else "pr_detail"
            account = "debit_to" if sales else "credit_to"
            tax = sum((_num(t["tax_amount"]) for t in taxes), Decimal(0))
            _check(_num(remote.get("grand_total")) == total and remote.get("update_stock") in (None, "", 0, "0")
                   and remote.get(account) == header[account]
                   and remote.get("posting_date") == payload["posting_date"]
                   and remote.get("due_date") == payload["due_date"]
                   and _num(remote.get("total_taxes_and_charges", tax), zero=True) == tax
                   and _zero(remote.get("discount_amount"))
                   and len(remote["items"]) == len(items), "原发票金额、账期、账户或库存设置已变，请核对。")
            if remote.get("taxes") or tax:
                _check(not tax or remote.get("taxes"), "请回读原发票税费明细。")
                _taxes(self.options, key, remote, subtotal)
            if "bill_no" in header:
                _check(all(remote.get(k) == header[k] for k in ("bill_no", "bill_date")), "供应商来票编号或日期已变。")
            for i in items:
                actual = _matching(remote, i["item_code"], i["uom"], _num(i["rate"]), _num(i["qty"]))
                _check(actual.get(field) == i[field] and all(actual.get(k) == i[k] for k in i
                       if k not in ("qty", "rate")), "原发票对应的出入库明细或科目已变，请核对。")
        self.totals[key] = total
        return payload

    def sale(self, ship):
        _check(self.groups["ship"][-1].details["stage"] in ("已出运", "已交提单副本")
               and not self.snapshot.get("copy_issue"), "请先核对实际出运与提单记录。")
        contract = _single(self.groups.get("contract", []), "销售合同").details
        total = _num(contract.get("amount"))
        head = self.base(self.order.currency)
        customer = self.map("customers", self.order.customer, "客户")
        head.update(customer=customer, debit_to=self.field("receivable_account", "应收科目"))
        so, order = _read(self.links.get("so"), head["company"], "customer", customer, head["currency"])
        dn, delivery = _read(self.links.get("dispatch"), head["company"], "customer", customer, head["currency"])
        _check(len(self.styles) == len(order["items"]) and self.styles and _num(order["grand_total"]) == total,
               "销售订单与合同金额或款式不符。")
        day = _day(ship.details["day"])
        _check(delivery.get("posting_date", day) == day, "交货日期与出运日期不符。")
        info = self.groups.get("invoice_info")
        if info:
            from .trade_dispatch import invoice_data
            bill = invoice_data(self.snapshot)
            _check(_zero(bill["extra"]) and _zero(bill["deduction"]), "商业发票另列费用或折扣，请先核对分摊。")
            day = _day(bill["issued"])
            head["remarks"] = "商业发票 " + _text(bill["invoice_no"], "商业发票编号")
        else:
            _check("发票资料" not in self.snapshot.get("recheck_documents", ()), "请先按当前客户核对商业发票。")
        items = []
        for code, style in self.styles.items():
            item = self.map("items", code, "款号")
            unit = self.map("product_uoms", code, "成品单位")
            qty = _num(style.details["qty"])
            rated = self.options.get("rates", {}).get(code)
            _check(info or rated is not None, "请确认每款成交单价或核对现有商业发票。")
            rate = _num(bill["sale_" + str(style.pk)] if info else rated)
            _check(rated is None or _num(rated) == rate, "成交单价与商业发票不符。")
            line = _matching(order, item, unit, rate, qty)
            sent = _matching(delivery, item, unit, rate, qty)
            _check(sent.get("against_sales_order") == so and sent.get("so_detail") == line["name"],
                   "交货明细与销售订单不符。")
            items.append(dict(item_code=item, qty=_fmt(qty), rate=_fmt(rate), uom=unit,
                              sales_order=so, so_detail=line["name"], delivery_note=dn, dn_detail=sent["name"],
                              income_account=self.field("income_account", "收入科目"),
                              cost_center=self.field("cost_center", "成本中心")))
        return self.invoice("sinv", head, delivery, items, day, contract["balance_date"], total)

    def purchase(self, key, receipt, material, qty, before, needs, conflict):
        _check(not conflict and qty and qty > 0, "验收批次重复、冲突或未合格，请核对采购收货。")
        _check(material is not None and self.ledger and not self.ledger.get("ap_issue"), "请核对物料原件、付款分配及采购约定。")
        d, stock = material.details, receipt.details
        vendor, purchase = _text(d["vendor"], "供应商"), _text(d["purchase"], "采购单")
        _check(stock.get("accepted_vendor", vendor) == vendor and stock.get("accepted_purchase", purchase) == purchase,
               "验收与当前供应商或采购单不符。")
        head = self.base("CNY")
        supplier = self.map("suppliers", vendor, "供应商")
        head.update(supplier=supplier, credit_to=self.field("payable_account", "应付科目"))
        po, order = _read(self.links.get(needs[0]), head["company"], "supplier", supplier, "CNY")
        pr, received = _read(self.links.get(needs[1]), head["company"], "supplier", supplier, "CNY")
        code = _material_code(self.cfg, d)
        unit, rate = self.map("uoms", d["unit"], "采购单位"), _num(d["unit_price"])
        billed, required = _num(material.billable), _num(material.required)
        _check(billed <= required and before + qty <= required
               and (billed == required or d.get("spare_pricing") == "free"), "请核对采购定额与免费备品约定。")
        # Match the stock planner and native replenishment logic: paid units first across lots.
        paid = min(qty, max(billed - before, Decimal(0)))
        warehouse = self.cfg.get("warehouse")
        ordered = _portions(order, code, unit, rate, billed, required-billed, warehouse)
        portions = _portions(received, code, unit, rate, paid, qty-paid, warehouse, receipt=True)
        for flag, r in portions.items():
            origin = ordered[flag]["name"]
            _check(r.get("purchase_order") == po and r.get("purchase_order_item") == origin,
                   "请核对收货行对应的原采购计费行或赠品行。")
        if billed == paid:
            _check(_num(order.get("grand_total")) == _num(received.get("grand_total")),
                   "本批全量收货与采购订单金额不符。")
        when = _day(stock["day"])
        _check(received.get("posting_date", when) == when, "采购收货日期与验收不符。")
        allocation = self.terms.get((vendor, purchase))
        bill = self.options.get("purchase_bills", {}).get(key)
        if not paid:
            _check(key not in self.links and bill is None and _num(received["grand_total"], zero=True) == 0
                   and _zero(received.get("total_taxes_and_charges")), "纯赠品批次有来票或收费，请核对。")
            self.free_only.add(key)
            return {}
        line, taken = ordered[False], portions[False]
        due = allocation and allocation.get("due")
        if bill is not None:
            head.update(bill_no=_text(bill["bill_no"], "供应商发票编号"), bill_date=_day(bill["bill_date"]))
            when = head["bill_date"]
            _check(not due or _day(bill.get("due_date", due)) == _day(due), "来票账期与采购约定不符。")
            due = due or bill.get("due_date")
        _check(due, "请先核对合格到齐日和账期，或补齐供应商来票与实际到期日。")
        item = dict(item_code=code, qty=_fmt(paid), rate=_fmt(rate), uom=unit,
                    purchase_order=po, po_detail=line["name"], purchase_receipt=pr, pr_detail=taken["name"],
                    expense_account=self.cfg.get("received_not_billed") or self.field("expense_account", "费用科目"),
                    cost_center=self.field("cost_center", "成本中心"))
        return self.invoice(key, head, dict(received, items=[taken]), [item], when, due,
                            _num(bill["amount"]) if bill else None)

    def has_return(self, pk, keys):
        evidence = self.options.get("supplier_returns", {})
        if not isinstance(evidence, dict):
            return True
        entry = evidence.get(str(pk), evidence.get(pk, {}))
        return (not isinstance(entry, dict) or entry.get("confirmed", False) is not False
                or f"pr-return:{pk}" in self.links
                or any(_returned(self.links[k].get("data", {})) for k in keys if isinstance(self.links.get(k), dict)))

    def invoices(self):
        from .trade_readiness import receipt_conflicts
        ships = [r for r in self.groups.get("ship", ()) if r.details.get("stage") == "已出运"]
        if ships:
            self.plan("sinv", ships[-1], SI, "销售发票", ["so", "dispatch"],
                      lambda: self.sale(_single(ships, "实际出运记录")))
        try:
            disputed = {issue["material"] for issue in receipt_conflicts(self.snapshot)}
        except BAD:
            disputed = set(self.materials)
        counted = set()
        received = defaultdict(Decimal)
        for row in self.groups.get("stock", ()):
            d = row.details
            if d.get("movement") != "到货验收":
                continue
            key, pr = f"pinv:{row.pk}", f"pr:{row.pk}"
            code = d.get("material")
            material = self.materials.get(code)
            before = received[code]
            try:
                qty = credited_quantity(d, counted)
                if not qty and key not in self.links and pr not in self.links and not self.has_return(row.pk, ()):
                    continue
                _check(_num(d["bad"], zero=True) <= _num(d["amount"]), "验收不合格数超过到货数。")
                received[code] += _num(qty)
            except (*BAD, _Blocked):
                qty = None
                disputed.add(code)
            needs = [pr]
            if material:
                needs.insert(0, f"po:{material.pk}")
                m = material.details
                pair = m.get("vendor"), m.get("purchase")
                self.purchases[pair].append(key)
                if self.has_return(row.pk, [*needs, key]):
                    self.return_pairs.add(pair)
            self.plan(key, row, PI, f"采购发票 · 验收 #{row.pk}", needs,
                      lambda: self.purchase(key, row, material, qty, before, needs, code in disputed))
            if key in self.free_only and not self.result[key]["reason"]:
                del self.result[key]
                self.purchases[pair].remove(key)
        for pair, keys in self.purchases.items():
            if pair in self.return_pairs:
                for k in keys:
                    self.result[k].update(payload={}, reason="采购单涉及供应商退货，请先核对原发票、红冲与应付净额，勿按原额开票。")
                continue
            terms = self.terms.get(pair)
            lines = [m for m in self.materials.values() if (m.details.get("vendor"), m.details.get("purchase")) == pair]
            try:
                excess = any(received[m.details["material"]] > _num(m.required)
                             or m.details["material"] in disputed for m in lines)
                total = sum(self.totals.get(k, 0) for k in keys)
                mismatch = terms and (total > terms["total"] or terms["full"] and total != terms["total"])
                if any(m.required != m.billable for m in lines) and any(self.result[k]["reason"] for k in keys):
                    mismatch = True
            except BAD:
                excess, mismatch = True, False
            if excess or mismatch:
                for k in keys:
                    if not self.result[k]["reason"]:
                        self.result[k].update(payload={}, reason="请核对同一采购单的验收定额、免费备品与应付合计。")
        by_bill = defaultdict(list)
        for proposal in self.result.values():
            payload = proposal["payload"]
            if payload.get("bill_no"):
                by_bill[payload["supplier"], payload["bill_no"]].append(proposal)
        for proposals in by_bill.values():
            if len(proposals) > 1:
                for proposal in proposals:
                    proposal.update(payload={}, reason="同一供应商来票编号重复，请核实是否需要合并开票。")

    def reference(self, key, day, party, supplier):
        plan = self.result.get(key)
        _check(plan and not plan["reason"], "请先核对对应发票的出入库依据与金额。")
        doc = plan["payload"]
        name, data = _read(self.links.get(key), doc["company"], "supplier" if supplier else "customer",
                           party, doc["currency"])
        _check(day >= _day(data["posting_date"]), "付款早于开票，请按预收预付核实，不能倒填发票。")
        _check(data.get("outstanding_amount") is not None, "请先回读 ERP 发票未结余额。")
        outstanding = _num(data["outstanding_amount"], zero=True)
        _check(outstanding <= self.totals[key], "ERP 未结余额超出原发票，请核对。")
        return plan["doctype"], name, outstanding

    def available(self, key, doctype, name, limit, outstanding):
        # Bound stale ERP outstanding by the amounts already allocated on linked entries too.
        matched = Decimal(0)
        for ref, link in self.links.items():
            if ref.startswith("pay:") and _submitted(link):
                for r in link["data"]["references"]:
                    if (r["reference_doctype"], r["reference_name"]) == (doctype, name):
                        matched += _num(r["allocated_amount"])
        return min(outstanding, limit - matched) - self.reserved[key]

    def advance(self, pair, payment, amount, party, needs, linked, reservations):
        # Only the explicitly contracted advance. No free-standing payments or synthetic due dates.
        if pair:
            material = _single([m for m in self.materials.values()
                                if (m.details.get("vendor"), m.details.get("purchase")) == pair], "预付采购单")
            key, party_field, doctype = f"po:{material.pk}", "supplier", "Purchase Order"
            terms = self.terms[pair]
        else:
            key, party_field, doctype = "so", "customer", "Sales Order"
            terms = self.ledger["ar"]
        needs.append(key)
        self.unique(key)
        limit = _num(terms.get("advance" if pair else "deposit"), zero=True)
        _check(0 < amount <= limit, "尚无对应发票或超过约定定金，请先核对本单开票与预付依据。")
        name, order = _read(self.links.get(key), self.cfg["company"], party_field, party, payment["currency"])
        _check(_num(order.get("grand_total")) == terms["total"]
               and _day(order.get("transaction_date")) <= _day(payment["day"]), "预付款与 ERP 订单日期或金额不符。")
        if pair:
            d = material.details
            _check(not _returned(order), "采购单涉及退货，请先核对应付净额。")
            billed = _num(material.billable)
            _portions(order, _material_code(self.cfg, d), self.map("uoms", d["unit"], "采购单位"),
                      _num(d["unit_price"]), billed, _num(material.required)-billed, self.cfg.get("warehouse"))
        else:
            _check(self.styles and len(self.styles) == len(order["items"]), "预收订单与款式不符。")
            for code, style in self.styles.items():
                item = self.map("items", code, "款号")
                _matching(order, item, self.map("product_uoms", code, "成品单位"),
                          _num(self.options.get("rates", {}).get(code)), _num(style.details["qty"]))
        if not linked:
            _check(order.get("advance_paid") is not None, "请先回读 ERP 订单已付定金。")
            paid = _num(order.get("advance_paid"), zero=True)
            _check(_zero(order.get("per_billed"))
                   and amount <= self.available(key, doctype, name, limit, limit-paid),
                   "预付额度不足或订单已开票，请先核对。")
        reservations[key] = amount
        return [dict(reference_doctype=doctype, reference_name=name, allocated_amount=_fmt(amount))]

    def allocate(self, pair, amount, payment, party, needs, linked, reservations):
        _check(pair not in self.return_pairs, "采购单涉及供应商退货，请先核对红冲、应付净额及已付金额。")
        keys = self.purchases.get(pair, []) if pair else (["sinv"] if "sinv" in self.result else [])
        if not keys or all(payment["id"] < self.result[k]["source"] for k in keys):
            _check(linked or not any(k in self.links for k in keys), "原预付款已有后续发票，请核对原单。")
            return self.advance(pair, payment, amount, party, needs, linked, reservations)
        needs.extend(keys)
        candidates = [(key, *self.reference(key, _day(payment["day"]), party, bool(pair))) for key in keys]
        # A native split is by PO. Never choose an arbitrary invoice within that PO.
        _check(len(keys) == 1 or amount == sum(self.totals[k] for k in keys),
               "同一采购单有多张发票，请先逐张确认分配金额。")
        refs = []
        for key, doctype, name, outstanding in candidates:
            share = amount if len(keys) == 1 else self.totals[key]
            _check(share <= self.totals[key] and (linked or share <= self.available(
                   key, doctype, name, self.totals[key], outstanding)),
                   "付款超过可分配余额，请核对原发票与其他已确认的付款。")
            reservations[key] = share
            refs.append(dict(reference_doctype=doctype, reference_name=name, allocated_amount=_fmt(share)))
        return refs

    def credit(self, key, row, needs, choices):
        """One explicitly approved price correction. No goods movement or cash is implied."""
        p = self.reviewed(row)
        _check(p["direction"] == "客户退款" and p["currency"] == self.order.currency
               and self.snapshot.get("revision", self.order.revision) == self.order.revision
               and self.snapshot.get("order_id", self.order.pk) == self.order.pk,
               "退款与当前订单版本或币种不符，请重新核对。")
        needs.extend(self.refund_sources(p))
        pay = self.links.get(f"pay:{row.pk}")
        if pay is not None:
            refs = pay["data"].get("references")
            _check(refs, "原退款已有关联且未分配，请另行核对，不能改写原付款或自动开红字发票。")
            note = self.links.get(key)
            _check(_submitted(note) and len(refs) == 1 and refs[0]["reference_doctype"] == SI
                   and refs[0]["reference_name"] == note["name"]
                   and _num(refs[0]["allocated_amount"], negative=True) == p["amount"],
                   "原退款已分配至其他单据或分配金额有误，请先查核，勿重复开票。")
        _check(isinstance(choices, dict) and row.pk not in choices, "请按本单退款记录逐笔核对红字凭证。")
        entry = choices.get(str(row.pk))
        _check(isinstance(entry, dict) and set(entry) == {"item", "qty", "day", "reference", "confirmed"}
               and entry["confirmed"] is True, "请先确认本笔退款对应的销售红字依据，不能按退款自动冲减。")
        proof = _text(entry["reference"], "销售红字凭证编号")
        _check(proof.isprintable() and sum(isinstance(e, dict) and e.get("reference") == proof
                                          for e in choices.values()) == 1,
               "红字凭证编号有误或重复，请核对每笔退款的独立依据。")
        plan = self.result.get("sinv")
        _check(plan and not plan["reason"] and _submitted(self.links.get("sinv")),
               "请先核对并提交本单原销售发票。")
        sale = plan["payload"]
        source, invoice = _read(self.links["sinv"], sale["company"], "customer", sale["customer"], p["currency"])
        day = _day(entry["day"])
        _check(_day(invoice["posting_date"]) <= day <= _day(p["day"]),
               "请核对原发票、销售红字凭证与实际退款的日期顺序。")
        _check(not sale["taxes"] and not invoice.get("return_against") and _zero(invoice.get("discount_amount"))
               and _zero(invoice.get("additional_discount_percentage")) and _zero(invoice.get("total_taxes_and_charges")),
               "原发票涉及税费、折扣或其他冲减，请逐笔核实，不能自动分摊。")
        code = self.map("items", entry["item"], "原款号")
        _check(entry["item"] in self.styles, "请按本单原款号核对冲减数量。")
        original = _single([r for r in sale["items"] if r["item_code"] == code], "原销售发票款号")
        billed, rate = _num(original["qty"]), _num(original["rate"])
        child = _matching(invoice, code, original["uom"], rate, billed)["name"]
        _check(sum(line["name"] == child for line in invoice["items"]) == 1, "原发票明细编号重复，请核对。")
        qty = _num(entry["qty"])
        _check(qty * rate == p["amount"], "红字数量按原单位、原单价计算后与已核销退款金额不符。")

        # Count other linked documents once, including drafts. A re-plan of this
        # credit must not consume its own quantity again.
        slot = ("sinv-credit", child)
        used = self.reserved[slot]
        for other, link in self.links.items():
            if other.startswith("sinv-credit:") and other != key:
                data = link["data"]
                _check(link["docstatus"] in (0, 1) and data["return_against"] == source
                       and data["is_return"] in (1, "1") and data["items"], "请先核对本单其他红字记录。")
                for line in data["items"]:
                    if line["sales_invoice_item"] == child:
                        used += _num(line["qty"], negative=True)
        _check(used + qty <= billed, "本款累计红字数量超过原发票数量，请核实既有红字单据。")
        item = dict(original, sales_invoice_item=child, qty=_fmt(-qty))
        payload = dict(company=sale["company"], customer=sale["customer"], currency=sale["currency"],
                       debit_to=sale["debit_to"], posting_date=day, remarks="销售红字凭证 " + proof,
                       is_return=1, return_against=source, update_outstanding_for_self=1, update_stock=0,
                       update_billed_amount_in_sales_order=0, update_billed_amount_in_delivery_note=0,
                       allocate_advances_automatically=0, disable_rounded_total=1, ignore_pricing_rule=1,
                       taxes_and_charges="", taxes=[], items=[item])
        if key in self.links:
            self.check_credit(self.links[key], payload, p["amount"])
        else:
            self.reserved[slot] += qty
        return payload

    def check_credit(self, link, payload, amount):
        data = link["data"]
        name = _text(link["name"], "销售红字发票编号")
        _check(name != payload["return_against"] and data["name"] == name and type(link["docstatus"]) is int
               and type(data["docstatus"]) is int and data["docstatus"] == link["docstatus"]
               and data.get("status") not in ("Cancelled", "Stopped", "On Hold", "Closed")
               and not (_submitted(link) and data.get("status") == "Draft")
               and data["is_return"] in (1, "1") and data["update_outstanding_for_self"] in (1, "1")
               and data["update_stock"] in (0, "0")
               and all(data[k] == payload[k] for k in ("company", "customer", "currency", "posting_date",
                                                       "debit_to", "return_against")),
               "红字发票的往来方、原发票、账期、独立余额或库存设置有变化。")
        _check(all(_zero(data.get(k)) for k in ("total_taxes_and_charges", "discount_amount",
               "additional_discount_percentage", "update_billed_amount_in_sales_order",
               "update_billed_amount_in_delivery_note", "allocate_advances_automatically"))
               and not data.get("taxes") and not data.get("advances")
               and data.get("remarks", payload["remarks"]) == payload["remarks"]
               and _num(data["grand_total"], negative=True) == amount, "红字发票金额、税费或冲减依据不符。")
        line = _single(data["items"], "红字发票明细")
        item = payload["items"][0]
        _check(all(line[k] == v for k, v in item.items() if k not in ("qty", "rate"))
               and _num(line["rate"]) == _num(item["rate"])
               and _num(line["qty"], negative=True) == _num(item["qty"], negative=True)
               and ("amount" not in line or _num(line["amount"], negative=True) == amount)
               and line.get("stock_uom", item["uom"]) == item["uom"]
               and _num(line.get("conversion_factor", 1)) == 1 and _zero(line.get("discount_amount"))
               and _zero(line.get("discount_percentage")), "红字发票与原款号、明细、单位、数量或金额不符。")

    def credit_reference(self, key, payment_key, payment, linked):
        link = self.links.get(key)
        _check(not self.result[key]["reason"] and _submitted(link), "请先核对、提交并回读本笔销售红字发票。")
        amount = payment["amount"]
        outstanding = _num(link["data"]["outstanding_amount"], negative=True, zero=True)
        _check(outstanding == (0 if linked else amount), "红字发票未结余额与本笔退款不符，请先回读核对。")
        for other, entry in self.links.items():
            if other.startswith("pay:") and other != payment_key:
                _check(not any(r["reference_doctype"] == SI and r["reference_name"] == link["name"]
                               for r in entry["data"]["references"]), "本张红字发票已有关联分配，请勿重复退款。")
        # ERPNext Pay/Customer keeps positive cash amounts and a negative invoice reference.
        return dict(reference_doctype=SI, reference_name=link["name"], allocated_amount=_fmt(-amount))

    def check_entry(self, key, payload):
        """Existing drafts and submissions must still describe the same movement and allocations."""
        if key not in self.links:
            return
        _, data = _read(self.links[key], payload["company"], "party", payload["party"], None, own=True)
        for name in ("party_type", "payment_type", "mode_of_payment", "paid_from", "paid_to", "posting_date",
                     "paid_from_account_currency", "paid_to_account_currency", "reference_no", "reference_date"):
            _check(data.get(name) == payload[name], "原收付款单的方向、日期、凭证、账户或币种不符。")
        for field in ("paid_amount", "received_amount"):
            _check(_num(data.get(field)) == _num(payload[field]), "原收付款金额已变，请核实原单。")
        _check(_zero(data.get("difference_amount")) and not data.get("deductions") and not data.get("taxes"),
               "原收付款有差额、扣减或税费，请核对原单。")

        refund = payload["party_type"] == "Customer" and payload["payment_type"] == "Pay"

        def allocations(refs):
            return sorted((r["reference_doctype"], r["reference_name"],
                           _num(r["allocated_amount"], negative=refund)) for r in refs)

        _check(allocations(data["references"]) == allocations(payload["references"]),
               "原收付款分配已变，请先核对撤回或冲销，勿重复付款。")
        if refund and payload["references"]:
            _check(_zero(data.get("unallocated_amount")) and
                   ("total_allocated_amount" not in data or
                    _num(data["total_allocated_amount"]) == _num(payload["paid_amount"])),
                   "退款分配合计或未分配金额不符，请先回读核对。")

    def reviewed(self, row):
        p = self.cash.get(row.pk)
        _check(p and not self.snapshot.get("payment_issue") and not p["issue"], "流水或凭证不完整、重复或有冲突，请先核对。")
        if p["direction"] == "实际支出":
            _check(p["allocations"] and not self.ledger["ap_issue"],
                   "实际支出未关联采购单或关联已撤回，请核对原付款，不能转作费用。")
        _check(p["verified"] and p["actor_id"] and p["history"][-1]["actor_id"],
               "请由另一人按当前凭证、合同及分配逐笔核销，退回或撤销后须重新核对。")
        _check(row.details.get("currency", p["currency"]) == p["currency"], "流水币种与订单不符。")
        return p

    def refund_sources(self, payment):
        posted = [(k, v) for k, d, v in self.receipts if d <= _day(payment["day"])]
        _check(posted and self.refunded + payment["amount"] <= sum(v for _, v in posted),
               "退款超出已回读并核销的实际收款，请先核对本单原收款及已退金额。")
        return [k for k, _ in posted]

    def payment(self, key, row, needs):
        p = self.reviewed(row)
        supplier, refund = p["direction"] == "实际支出", p["direction"] == "客户退款"
        base = self.base(p["currency"])
        amount, day = p["amount"], _day(p["day"])
        linked = _submitted(self.links.get(key, {}))
        refs, reservations = [], {}
        if supplier:
            _check(p["currency"] == "CNY" and sum(x["amount_cny"] for x in p["allocations"]) == amount,
                   "请核对实际折算凭证与本位币，不能自动换算采购付款。")
            party = self.map("suppliers", p["allocations"][0]["vendor"], "供应商")
            account = self.field("payable_account", "应付科目")
            for part in p["allocations"]:
                pair = part["vendor"], part["purchase"]
                refs.extend(self.allocate(pair, part["amount_cny"], p, party, needs, linked, reservations))
        else:
            party = self.map("customers", self.order.customer, "客户")
            account = self.field("receivable_account", "应收科目")
            if refund:
                receipts = self.refund_sources(p)
                needs.extend(receipts)
                credit = f"sinv-credit:{row.pk}"
                if credit in self.result:
                    if linked and self.links[key]["data"].get("references") == []:
                        # Never rewrite the digest or add a dependency to a historic payment on account.
                        self.result[key]["label"] = f"客户退款 · 原未分配款须另行核对 · #{row.pk}"
                    else:
                        needs.append(credit)
                        refs = [self.credit_reference(credit, key, p, linked)]
                        self.result[key]["label"] = f"客户退款 · 核销销售红字发票 · #{row.pk}"
            else:
                refs = self.allocate(None, amount, p, party, needs, linked, reservations)
        _check(len({r["reference_name"] for r in refs}) == len(refs), "发票映射重复，请逐张核实。")
        bank = self.field("bank_account", "银行科目")
        _check(bank != account, "银行与往来科目不能相同。")
        outgoing = supplier or refund
        payload = dict(company=base["company"], posting_date=day, reference_date=day,
                       reference_no=_text(p["ref"], "原凭证编号"),
                       mode_of_payment=self.field("mode_of_payment", "收付款方式"),
                       payment_type="Pay" if outgoing else "Receive", party_type="Supplier" if supplier else "Customer",
                       party=party, paid_from=bank if outgoing else account, paid_to=account if outgoing else bank,
                       paid_from_account_currency=p["currency"], paid_to_account_currency=p["currency"],
                       paid_amount=_fmt(amount), received_amount=_fmt(amount), references=refs)
        if refund:
            self.result[key]["label"] += " · 原收款单 " + "、".join(self.links[k]["name"] for k in receipts)
        self.check_entry(key, payload)
        if not linked:
            for k, share in reservations.items():
                self.reserved[k] += share
        elif not outgoing:
            self.receipts.append((key, day, amount))
        return payload

    def run(self):
        self.invoices()
        labels = {"客户到账": "客户收款", "客户退款": "客户退款 · 往来待核对", "实际支出": "供应商付款"}
        basis = self.options.get("customer_credits", {}) if isinstance(self.options, dict) else None
        invalid = not isinstance(basis, dict) or any(
            not isinstance(k, str) or not k.isascii() or not k.isdecimal() or k.startswith("0") for k in basis)
        for row in sorted(self.payments, key=lambda r: r.pk):
            key = f"pay:{row.pk}"
            p = self.cash.get(row.pk, {})
            credit = f"sinv-credit:{row.pk}"
            if (isinstance(row.details, dict) and row.details.get("direction") == "客户退款" and
                    (invalid or str(row.pk) in basis or credit in self.links)):
                deps = ["sinv"]
                self.plan(credit, row, SI, f"销售红字发票 · 不退库存 · 退款 #{row.pk}", deps,
                          lambda: self.credit(credit, row, deps, None if invalid else basis))
            needs = []
            self.plan(key, row, PE, labels.get(p.get("direction"), "待核对流水") + f" · #{row.pk}", needs,
                      lambda: self.payment(key, row, needs))
            if p.get("direction") == "客户退款" and p.get("amount"):
                # Even a withdrawn sign-off does not erase money that has already left the bank.
                self.refunded += p["amount"]
        return list(self.result.values())


def plans(order, snapshot, cfg, links):
    """Project proposals without submitting documents, modifying the snapshot or querying the database."""
    with localcontext() as ctx:
        ctx.prec = 64
        return _Finance(order, snapshot, cfg, links).run()
