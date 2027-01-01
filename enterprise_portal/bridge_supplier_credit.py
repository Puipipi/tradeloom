"""Project a reviewed net bill or a debit note, never a second stock movement.

Receipts, invoices and bank movements keep their original event IDs.  Only the
supplier side is replaced in the caller's plan list. No writes or remote calls.
"""
from collections import Counter
from decimal import Decimal, localcontext

from . import bridge_finance as finance, bridge_stock as stock
from .bridge_finance import _check, _day, _fmt, _num, _single, _submitted, _text, _zero


def _negative(value):
    raw = str(value)
    _check(isinstance(value, (int, float, str, Decimal)) and raw.startswith("-")
           and raw[1:2].isdigit(),
           "请核对退回数量和负数金额。")
    return _num(raw[1:])


def _untaxed(doc):
    return (not doc.get("taxes") and _zero(doc.get("discount_amount"))
            and _zero(doc.get("additional_discount_percentage"))
            and _num(doc.get("total_taxes_and_charges"), zero=True) == 0)


def _check_note(link, expected, amount):
    """Verify the projected note too. The connector checks the full ERP document."""
    if link is None:
        return
    doc = link["data"]
    name = _text(link["name"], "红冲单号")
    msg = "红冲单与原发票、退货明细或应付冲减方式不符，请刷新核对。"
    _check(name != expected["return_against"] and doc["name"] == name
           and type(link["docstatus"]) is int and doc["docstatus"] == link["docstatus"]
           and doc.get("status") not in ("Cancelled", "Closed", "On Hold", "Stopped")
           and not (_submitted(link) and doc.get("status") == "Draft")
           and all(doc.get(k) == expected[k] for k in (
               "company", "currency", "supplier", "credit_to", "posting_date", "due_date",
               "bill_date", "bill_no", "return_against"))
           and doc.get("is_return") in (1, "1") and doc.get("update_stock") in (0, "0")
           and doc.get("update_outstanding_for_self") in (0, "0") and _untaxed(doc)
           and all(str(doc.get(k)) == str(expected[k]) for k in (
               "update_billed_amount_in_purchase_order", "update_billed_amount_in_purchase_receipt",
               "allocate_advances_automatically"))
           and _negative(doc["grand_total"]) == amount, msg)
    if _submitted(link):
        _check(_num(doc["outstanding_amount"], zero=True) == 0, msg)
    row = _single(doc["items"], "红冲明细")
    want = expected["items"][0]
    _check(_text(row.get("name"), "红冲明细编号") != want["purchase_invoice_item"]
           and all(row.get(k) == v for k, v in want.items() if k not in ("qty", "rate"))
           and _negative(row["qty"]) == _negative(want["qty"]) and _num(row["rate"]) == _num(want["rate"])
           and _num(row.get("conversion_factor", 1)) == 1 and _zero(row.get("is_free_item"))
           and _zero(row.get("discount_amount")) and _zero(row.get("discount_percentage"))
           and all(_negative(row[k]) == amount for k in ("amount", "net_amount") if k in row), msg)


class _Supplier(finance._Finance):
    """Reuse the native invoice and independent cash-review checks, including reservations."""

    def has_return(self, pk, keys):
        # Never fall back to gross billing if the physical return mapping disappears.
        return str(pk) in self.adjustments or super().has_return(pk, keys)

    def invoice(self, key, header, source, items, posting, due, expected=None):
        pk = key.partition(":")[2]
        if not key.startswith("pinv:") or pk not in self.adjustments:
            return super().invoice(key, header, source, items, posting, due, expected)
        item = _single(items, "采购计费行")
        qty, rate = _num(item["qty"]), _num(item["rate"])
        gross = qty * rate
        taxes, _ = finance._taxes(self.options, key, source, gross)
        _check(not taxes and not source.get("taxes"), "含税费的退货请逐项核对。")
        basis = self.adjustments[pk]
        if basis.get("mode") == "net":
            _check(key not in self.options.get("purchase_bills", {}) and f"pinv-credit:{pk}" not in self.links,
                   "已有原票或红冲凭据，不能改开净额发票。")
            _check(_day(due) == _day(basis["due_date"]), "净额来票须与已确认采购账期一致。")
            remaining = qty - _num(self.options["supplier_returns"][pk]["qty"])
            _check(remaining > 0, "请核对本批剩余计费数量。")
            posting, due, expected = _day(basis["day"]), _day(basis["due_date"]), _num(basis["amount"])
            header = dict(header, bill_no=_text(basis["reference"], "净额发票编号"), bill_date=posting)
            # Check gross against the unmodified receipt first. Retain all prior
            # billing guards on the net basis (per_billed, billed_amt, PI link).
            source = dict(source, grand_total=_fmt(remaining * rate))
            items = [dict(item, qty=_fmt(remaining))]
        else:
            _check(_submitted(self.links.get(key)), "请先回读已提交的原采购发票。")
        payload = super().invoice(key, header, source, items, posting, due, expected)
        # Keep the verified original before the ordinary return hold in invoices().
        self.checked[key] = payload, gross
        return payload

    def _basis(self, pair, pk, key, ret, basis):
        _check(key in self.checked and self.purchases[pair] == [key],
               "请核对原发票、来票金额、验收和到期日，分批采购须单独核对。")
        invoice, gross = self.checked[key]
        terms = self.terms.get(pair)
        _check(terms and terms["full"] and terms["total"] == gross and not terms["changed"]
               and _zero(terms["advance"]), "请核对采购约定、到齐数量和预付款。")
        _check(basis.get("confirmed") is True and basis["mode"] in ("net", "debit"),
               "请确认实际来票或供应商红冲凭据。")
        reference = _text(basis["reference"], "调整凭据编号")
        vendor = invoice["supplier"]
        _check(len(reference) <= 140 and reference.isprintable() and "<" not in reference and ">" not in reference
               and self.references[vendor, reference.casefold()] == 1,
               "请核对供应商来票编号，不能使用重复凭据。")
        plan = self.returns.get(ret)
        _check(plan and plan["payload"] and _submitted(self.links.get(ret)),
               "请先核对实际退货并回读已提交的采购退货单。")
        try:
            _, rows = stock._readback(plan, self.stock_links)
        except stock._Blocked as exc:
            raise finance._Blocked(str(exc)) from None
        returned = self.links[ret]["data"]
        actual = _single(rows, "退货明细")
        # Retain the signed-off scale even if ERP re-serializes -10 as -10.000.
        qty = _num(self.options["supplier_returns"][pk]["qty"])
        amount = qty * _num(actual["rate"])
        day = _day(basis["day"])
        _check(_negative(actual["qty"]) == qty and _untaxed(returned)
               and _negative(returned["grand_total"]) == amount
               and all(_negative(actual[k]) == amount for k in ("amount", "net_amount") if k in actual)
               and returned["posting_date"] == plan["payload"]["posting_date"]
               and day >= _day(returned["posting_date"]) and _day(basis["due_date"]) >= day,
               "请核对退货税费、金额、来票日期与到期日。")
        net = gross - amount
        _check(net >= 0 and _num(basis["amount"]) == (net if basis["mode"] == "net" else amount),
               "实际来票金额与入库、退货金额不符，请核对。")
        for ref in self.result[key]["requires"]:
            self.unique(ref)
            if ref == ret:
                continue
            doc = self.links[ref]["data"]
            for row in [doc, *doc["items"]]:
                value = row.get("returned_qty")
                _check(_zero(value) or _num(value) == qty, "退货数量与已关联单据不符。")
        return invoice, net, amount, qty

    def _build(self, pair, pk, key, ret, basis):
        invoice, net, amount, qty = self._basis(pair, pk, key, ret, basis)
        if basis["mode"] == "net":
            return invoice
        original = self.links[key]
        data = original["data"]
        credit = f"pinv-credit:{pk}"
        _check(_day(basis["day"]) >= invoice["posting_date"] and not data.get("taxes")
               and data.get("bill_no") == invoice.get("bill_no"),
               "请按原发票日期、编号与税费核对红冲凭据。")
        _check(not any(k != credit and k.startswith("pinv-credit:") and
                       v["data"].get("return_against") == original["name"] for k, v in self.links.items()),
               "原发票已有其他红冲单，请核对原件，勿重复冲减。")
        gross = self.totals[key]
        unpaid = self.available(key, finance.PI, original["name"], gross, gross)
        if not _submitted(self.links.get(credit)):
            _check(not finance._returned(data) and _num(data["outstanding_amount"], zero=True) == unpaid >= amount,
                   "原票已有冲减或余额不足，请先核实已付、已冲金额。")
        item = dict(invoice["items"][0], qty=_fmt(-qty), purchase_invoice_item=data["items"][0]["name"])
        payload = dict(invoice, items=[item], is_return=1, return_against=original["name"],
                       update_stock=0, update_outstanding_for_self=0, allocate_advances_automatically=0,
                       update_billed_amount_in_purchase_order=0, update_billed_amount_in_purchase_receipt=1,
                       bill_no=basis["reference"], bill_date=basis["day"], posting_date=basis["day"],
                       due_date=basis["due_date"])
        _check_note(self.links.get(credit), payload, amount)
        self.totals[key] = net
        # Measured before pending reservations. A stale PI after a partial
        # payment can already be below the net cap without including the credit.
        self.after_credit[key] = unpaid - amount
        return payload

    def invoices(self):
        super().invoices()
        for pk, basis in self.adjustments.items():
            key = f"pinv:{pk}"
            if key not in self.result:
                continue
            self.changed.add(key)
            row = self.receipt[pk]
            pair = self.pairs[pk]
            ret = f"pr-return:{pk}"
            debit = basis.get("mode") == "debit"
            output = f"pinv-credit:{pk}" if debit else key
            if debit and key in self.checked:
                self.result[key].update(reason="", payload=self.checked[key][0])
            needs = [key, ret] if debit else [*self.result[key]["requires"], ret]
            label = "采购红冲" if debit else "采购净额发票"
            self.plan(output, row, finance.PI, f"{label} · 验收 #{pk}", needs,
                      lambda: self._build(pair, pk, key, ret, basis))
            self.changed.add(output)
            if not self.result[output]["reason"]:
                self.return_pairs.discard(pair)
                self.adjusted[pair] = output

    def allocate(self, pair, amount, payment, party, needs, linked, reservations):
        if pair and pair in self.adjusted:
            key = self.purchases[pair][0]
            _check(payment["id"] > self.result[key]["source"], "请先核对退货涉及的原预付款。")
            target = self.adjusted[pair]
            if target != key:
                needs.append(target)
                _check(_submitted(self.links.get(target)) and (linked or (
                    _day(payment["day"]) >= self.result[target]["payload"]["posting_date"]
                    and _num(self.links[key]["data"]["outstanding_amount"], zero=True) == self.after_credit[key])),
                       "请先提交红冲单，刷新原票应付净额并核对付款日期。")
        return super().allocate(pair, amount, payment, party, needs, linked, reservations)

    def project(self, plans, adjustments):
        self.checked, self.adjusted, self.after_credit, self.changed = {}, {}, {}, set()
        self.receipt = {str(r.pk): r for r in self.groups.get("stock", ()) if r.details.get("movement") == "到货验收"}
        self.pairs, self.references, self.adjustments = {}, Counter(), {}
        bills = self.options.get("purchase_bills")
        suppliers = self.cfg.get("suppliers")
        for pk, row in self.receipt.items():
            material = self.materials.get(row.details.get("material"))
            if not material:
                continue
            pair = material.details.get("vendor"), material.details.get("purchase")
            supplier = suppliers.get(pair[0]) if isinstance(suppliers, dict) else None
            if not isinstance(supplier, str):
                supplier = None
            bill = bills.get(f"pinv:{pk}") if isinstance(bills, dict) else None
            if isinstance(bill, dict) and isinstance(bill.get("bill_no"), str):
                self.references[supplier, bill["bill_no"].strip().casefold()] += 1
            if pk not in adjustments and f"pinv-credit:{pk}" not in self.links:
                continue
            self.pairs[pk] = pair
            basis = adjustments.get(pk)
            self.adjustments[pk] = basis if isinstance(basis, dict) else {}
            ref = self.adjustments[pk].get("reference")
            if isinstance(ref, str):
                self.references[supplier, ref.strip().casefold()] += 1
        self.stock_links = stock._unique_links(self.links)
        self.returns = {p["key"]: p for p in stock.plans(self.order, self.snapshot, self.cfg, self.links)
                        if p["key"].startswith("pr-return:")}
        self.invoices()
        affected = set(self.pairs.values())
        for row in self.payments:
            p = self.cash.get(row.pk, {})
            if p.get("direction") != "实际支出":
                continue
            key, needs = f"pay:{row.pk}", []
            self.plan(key, row, finance.PE, f"供应商付款 · #{row.pk}", needs,
                      lambda: self.payment(key, row, needs))
            # An unblocked split reserves funds on every participating PO.
            # Later payments on those POs must use the recomputed reservations.
            pairs = {(a["vendor"], a["purchase"]) for a in p["allocations"]}
            if pairs & affected:
                affected.update(pairs)
                self.changed.add(key)
        result = []
        for plan in plans:
            key = plan["key"]
            if key in self.changed and key.startswith("pinv-credit:"):
                continue
            result.append(self.result[key] if key in self.changed else plan)
            if key.startswith("pinv:"):
                credit = f"pinv-credit:{plan['source']}"
                if credit in self.changed:
                    result.append(self.result[credit])
        return result


def adjust(order, snapshot, cfg, links, plans):
    """Apply supplier adjustments once, after bridge_finance.plans for this order."""
    adjustments = (cfg.get("order") or {}).get("supplier_adjustments", {})
    if not adjustments and not any(k.startswith("pinv-credit:") for k in links):
        return list(plans)
    with localcontext() as ctx:
        ctx.prec = 64
        return _Supplier(order, snapshot, cfg, links).project(plans, adjustments if isinstance(adjustments, dict) else {})
