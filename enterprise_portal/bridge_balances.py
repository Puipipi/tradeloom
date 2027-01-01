"""Read-only comparison of one native trade snapshot with verified ERP projections.

Pass the complete bridge_service.proposals map, before display decoration. A
projection by itself is not verification. No querying, refresh or ledger writes.
"""
import re
from collections import defaultdict
from decimal import Decimal, DecimalException, localcontext

from django.core.exceptions import ValidationError

from . import bridge_finance
from .trade_forms import CURRENCIES
from .trade_reconciliation import KINDS, _order_ledger


_TYPES = {"sinv-credit": "Sales Invoice", "pinv-credit": "Purchase Invoice",
          "sinv": "Sales Invoice", "pinv": "Purchase Invoice", "pay": "Payment Entry",
          "so": "Sales Order", "po": "Purchase Order", "dispatch": "Delivery Note",
          "pr": "Purchase Receipt", "pr-return": "Purchase Receipt"}
_LABEL = {"sinv-credit": "销售红字发票", "pinv-credit": "采购红字发票",
          "sinv": "销售发票", "pinv": "采购发票", "pay": "收付款", "so": "预收",
          "po": "预付", "dispatch": "交货", "pr": "收货", "pr-return": "采购退货"}
_KEY = re.compile(r"(?:sinv|so|dispatch|(?:sinv-credit|pinv-credit|pinv|pay|po|pr|pr-return):[1-9][0-9]{0,18})")
_CREDITS = ("sinv-credit:", "pinv-credit:")
_INVOICES = ("sinv", "pinv:", "pinv-credit:")
_STATUS = {
    "draft": "草稿未过账", "sending": "发送中，待查回执", "unknown": "结果未知，勿重复操作",
    "conflict": "回读有差异，需复核", "cancelled": "已撤销，需核对账务影响",
    "rejected": "未受理", "unverified": "尚未核实", "stale": "原依据已变或刷新失败",
    "missing": "尚无回读", "duplicate": "多次关联同一单据", "orphan": "缺少本单依据",
    "invalid": "金额、分配或往来依据不完整", "dependency": "前置单据待核对",
    "posted": "已提交并核实",
}
_ISSUES = {
    "snapshot": "本单数据不完整或版本不符，请重新读取。",
    "refresh": "最近刷新失败，原回读不能确认当前余额。",
    "native": "本单合同、账期或收付款依据不完整。",
    "review": "流水尚未独立核销或核销已撤回。",
    "return": "涉及供应商退货，请核对红冲、净额及已付金额。",
    "allocation": "发票未结额与本单已核实的发票分配不一致，请查核其他抵扣或调整。",
    "advance": "订单预收预付与已核实的订单分配不一致，请核对转抵记录。",
    "advance_missing": "缺少订单预收预付余额，不能推算已转抵金额。",
    "refund": "客户退款仍列客户借方，尚未分配，不能视为已核销发票。",
    "refund_missing": "退款未分配金额未知，请刷新收付款回读。",
    "credit": "红字发票的原单、退款或退货依据尚未核实。",
    "offset": "原发票和红字发票仍有独立未结金额，请逐张核对，不能仅凭净额结清。",
    "unbilled": "尚无可核实发票，合同或采购约定金额不能代替发票余额。",
    "total": "已核实发票金额与本单约定不一致。",
    "cash": "本单已核销净额与已核实收付款净额不一致。",
    "open": "本单待收付与发票未结金额不同，请分别核对预收预付和退款。",
    "currency": "本单与账套币种不同，暂不合并或折算。",
}
_BAD = (KeyError, ValueError, AttributeError, IndexError, TypeError, OverflowError, DecimalException, ValidationError)
_ZERO = Decimal(0)


def _number(value, *, signed=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)) or len(str(value)) > 70:
        raise ValueError
    n = Decimal(str(value))
    if not n.is_finite() or (not signed and n < 0) or n.adjusted() > 32 or n.as_tuple().exponent < -32:
        raise ValueError
    return n


def _fmt(n):
    return format(n, "f") if n is not None else None


def _show(n):
    return "待核实" if n is None else _fmt(n)


def _record(order, cfg, key, raw):
    """Accept service proposals, loaded ErpDocuments, or explicitly attested projection dicts."""
    proposal = raw if isinstance(raw, dict) and "document" in raw else {}
    obj = proposal.get("document", raw)
    if obj is None:
        return {"state": "missing"}
    # Read only loaded attributes, never follow a model's relation or deferred descriptor.
    doc = obj if isinstance(obj, dict) else vars(obj)
    data = doc.get("data", doc.get("current")) or {}
    status, state = doc.get("docstatus"), doc.get("state")
    name = doc.get("name")
    source = doc.get("source_id", doc.get("source"))
    kind = _TYPES[key.partition(":")[0]]
    if (doc.get("key", key) != key or doc.get("doctype", kind) != kind
            or str(doc.get("tracking_id", order.pk)) != str(order.pk)
            or (cfg.get("origin") and doc.get("origin", cfg["origin"]) != cfg["origin"])):
        return {"state": "orphan"}
    if state in ("unknown", "sending", "conflict", "rejected"):
        return {"state": state}
    if state == "cancelled" or status == 2 or data.get("docstatus") == 2 or data.get("status") == "Cancelled":
        return {"state": "cancelled"}
    if state == "draft" or status == 0:
        return {"state": "draft" if state in (None, "draft") and status == 0 else "stale"}
    if (state == "stale" or cfg.get("refresh_failed") or doc.get("stale") or proposal.get("blocked")
            or doc.get("blocked") or doc.get("modified") and data.get("modified") != doc["modified"]
            or proposal.get("digest") and doc.get("digest") != proposal["digest"]
            or proposal.get("source") and source != proposal["source"]):
        return {"state": "stale"}
    if (not (state == "posted" or state is None and doc.get("verified") is True)
            or doc.get("verified", True) is not True or "checked" in doc and not doc["checked"]
            or type(status) is not int or status != 1 or type(data.get("docstatus")) is not int
            or data["docstatus"] != 1 or not isinstance(name, str) or not name.strip()
            or name != data.get("name") or not cfg.get("company") or data.get("company") != cfg["company"]
            or data.get("status") in ("Cancelled", "Draft", "Closed", "Stopped", "On Hold")):
        return {"state": "unverified"}
    return {"state": "posted", "source": source, "link": {"name": name, "docstatus": 1, "data": data}}


def _records(order, cfg, links):
    records, names = {}, defaultdict(list)
    for key, row in links.items():
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            continue
        try:
            record = _record(order, cfg, key, row)
        except _BAD:
            record = {"state": "unverified"}
        records[key] = record
        if record["state"] == "posted":
            names[_TYPES[key.partition(":")[0]], record["link"]["name"].casefold()].append(key)
    for keys in names.values():
        if len(keys) > 1:
            for key in keys:
                records[key] = {"state": "duplicate"}
    return records


def _account(side, source, currency, total, cash, verified, opened, cleared):
    label = "客户应收" if side == "ar" else f"供应商应付 · 约定 #{source}"
    return dict(side=side, source=source, label=label, currency=currency,
                native=dict(total=total, net=cash, verified_net=verified, open=opened, cleared=cleared),
                erp=dict(invoice_total=None, outstanding=None, order_advance=None, cash_net=None,
                         credits=None, credit_outstanding=None, net_reduction=None,
                         invoice_allocated=None, advance_allocated=None, refunds=None, unallocated_refund=None),
                issues=[], documents=[])


def _add(account, field, value):
    erp = account["erp"]
    erp[field] = (erp[field] or _ZERO) + value


class _Report:
    def __init__(self, order, snapshot, cfg, links):
        self.order, self.cfg = order, cfg
        self.issues, self.documents, self.accounts = [], [], {}
        self.targets, self.allocations, self.holds = {}, defaultdict(Decimal), set()
        self.groups = snapshot.get("groups", {})
        rows = snapshot.get("rows")
        if rows is None:
            rows = [r for kind in KINDS for r in self.groups.get(kind, ())]
        if (not isinstance(self.groups, dict) or "groups" not in snapshot or order.currency not in CURRENCIES
                or str(snapshot.get("order_id", order.pk)) != str(order.pk)
                or snapshot.get("revision", order.revision) != order.revision
                or any(type(r.pk) is not int or not 0 < r.pk < 10**19 or getattr(r, "order_id", order.pk) != order.pk
                       for rs in [rows, *self.groups.values()] for r in rs)):
            raise ValueError
        steps = sorted((r for r in rows if r.kind in KINDS), key=lambda r: r.pk)
        ledger = _order_ledger(order, rows=steps)
        self.payments = {p["id"]: p for p in ledger["payments"]}
        self.records = _records(order, cfg, links)
        # Only the complete service plans include supplier adjustments. Never overwrite
        # a reviewed plan with a second pass through the unadjusted finance planner.
        self.service = bool(links) and all(
            isinstance(p, dict) and "document" in p and p.get("key") == k
            and "requires" in p and "payload" in p for k, p in links.items()
        )
        if self.service:
            self.plans = {k: p for k, p in links.items() if _KEY.fullmatch(k)}
        else:
            live = {k: v["link"] for k, v in self.records.items() if v["state"] == "posted"}
            self.plans = {p["key"]: p for p in bridge_finance.plans(order, snapshot, cfg, live)}
        self.options = cfg.get("order", {})
        self.adjustments, self.offsets = {}, defaultdict(Decimal)
        self.sources = {}
        if any(isinstance(k, str) and k.startswith(_CREDITS) and k not in self.records for k in links):
            self.issue("credit")
        if cfg.get("refresh_failed"):
            self.issue("refresh")
        contracts = self.groups.get("contract", ())
        if contracts or any(p["direction"] != "实际支出" for p in ledger["payments"]) or "sinv" in self.records:
            a = ledger["ar"]
            self.accounts["ar"] = _account("ar", contracts[0].pk if len(contracts) == 1 else None,
                                           order.currency, a["total"], a["net"], a["verified_net"], a["open"], a["cleared"])
            self.sources["sinv"] = self.sources["so"] = "ar"
            if a["issue"]:
                self.issue("native", group="ar")
        if ledger["ap_issue"]:
            self.issue("native")
        for b in ledger["ap"]:
            pair = b["vendor"], b["purchase"]
            self.accounts[pair] = _account("ap", b["terms_id"], b["currency"], b["total"], b["paid"],
                                           b["verified_paid"], b["open"], b["cleared"])
        materials = snapshot.get("materials") or {r.details["material"]: r for r in self.groups.get("material", ())}
        for m in materials.values():
            self.sources[f"po:{m.pk}"] = (m.details.get("vendor"), m.details.get("purchase"))
        for r in self.groups.get("stock", ()):
            if r.details.get("movement") != "到货验收":
                continue
            m = materials.get(r.details.get("material"))
            pair = self.sources.get(f"po:{m.pk}") if m else None
            self.sources[f"pinv:{r.pk}"] = pair
            key = f"pr-return:{r.pk}"
            returned = self.state(key)
            evidence = self.options.get("supplier_returns", {}).get(str(r.pk), {})
            adjustment = self.options.get("supplier_adjustments", {}).get(str(r.pk), {})
            credit = f"pinv-credit:{r.pk}"
            self.sources[credit] = pair
            if returned != "missing" or evidence.get("confirmed") is True or adjustment or credit in self.records:
                self.document(key, returned, [pair])
                reduction = self.return_reduction(r.pk, pair, evidence, adjustment, m)
                if reduction is not None:
                    self.adjustments[str(r.pk)] = dict(adjustment, reduction=reduction)
                else:
                    self.holds.add(pair)
                    self.issue("return", f"pr:{r.pk}", pair)
        for pk, basis in self.options.get("customer_credits", {}).items():
            if basis.get("confirmed") is True and self.state(f"sinv-credit:{pk}") != "posted":
                self.issue("credit", group="ar")
        for pk, basis in self.options.get("supplier_adjustments", {}).items():
            if basis.get("confirmed") is True and (pk not in self.adjustments
                    or self.state(f"pinv:{pk}") != "posted"
                    or basis["mode"] == "debit" and self.state(f"pinv-credit:{pk}") != "posted"):
                self.issue("credit", group=self.sources.get(f"pinv:{pk}"))

    def return_reduction(self, pk, pair, evidence, adjustment, material):
        key, original = f"pr-return:{pk}", f"pr:{pk}"
        if (not self.service or not pair or self.current(key) != "posted" or self.state(original) != "posted"
                or evidence.get("confirmed") is not True or not evidence.get("reference")
                or adjustment.get("confirmed") is not True or not adjustment.get("reference")
                or adjustment.get("mode") not in ("net", "debit")):
            return None
        data = self.records[key]["link"]["data"]
        plan = self.plans[key]
        try:
            reduction = -_number(data["grand_total"], signed=True)
            if (plan["source"] == pk and original in plan["requires"] and data.get("is_return") in (1, "1")
                    and data.get("supplier") == self.cfg["suppliers"][pair[0]]
                    and data.get("currency") == self.cfg["currency"]
                    and self.records[original]["link"]["name"] == data.get("return_against")
                    and plan["payload"].get("return_against") == data["return_against"]
                    and reduction > 0 and reduction == _number(evidence["qty"]) * _number(material.details["unit_price"])):
                return reduction
        except _BAD:
            return None
        return None

    def issue(self, code, key="", group=None, native=None, erp=None, linked=None):
        account = self.accounts.get(group)
        message = _ISSUES.get(code) or _STATUS[code]
        if account:
            if code not in account["issues"]:
                account["issues"].append(code)
            message = account["label"] + " · " + message
        if key:
            message = key + " · " + message
        self.issues.append(dict(code=code, key=key, source=account["source"] if account else None,
                                message=message, native=_fmt(native), erp=_fmt(erp), linked_amount=_fmt(linked),
                                delta=_fmt(erp-native) if erp is not None and native is not None else None))

    def state(self, key):
        return self.records.get(key, {}).get("state", "missing")

    def document(self, key, status, groups, **extra):
        kind = key.partition(":")[0]
        label = (extra.get("direction") or _LABEL[kind]) + " · " + key
        display = label + " · " + _STATUS[status]
        for field, text in (("amount", "金额"), ("outstanding", "发票未结"), ("advance", "订单预收预付"),
                            ("unallocated_refund", "退款待分配")):
            if field in extra:
                display += " · " + text + " " + _show(extra[field]) + " " + extra["currency"]
                extra[field] = _fmt(extra[field])
        if status != "posted":
            if key in self.records:
                # Propagate a newly detected stale source to subsequent dependent documents.
                self.records[key]["state"] = status
            for group in groups or [None]:
                self.issue(status, key, group)
        for group in groups:
            if group in self.accounts:
                self.accounts[group]["documents"].append(key)
        source = self.plans.get(key, {}).get("source")
        if source is None:
            source = int(key.split(":")[1]) if ":" in key else self.accounts.get("ar", {}).get("source")
        self.documents.append(dict(key=key, source=source, label=label, state=status, display=display, **extra))

    def current(self, key):
        status = self.state(key)
        plan = self.plans.get(key)
        if status != "posted":
            return status
        if not plan:
            return "orphan"
        if any(self.state(k) != "posted" for k in plan["requires"]):
            return "dependency"
        if (plan.get("reason") or plan.get("blocked") or not plan["payload"]
                or self.records[key]["source"] not in (None, plan["source"])):
            return "stale"
        return "posted"

    def order_balance(self, key):
        group = self.sources.get(key)
        account = self.accounts.get(group)
        if not account:
            return
        status = self.state(key)
        source = account["source"] if key == "so" else int(key[3:])
        if status == "posted" and self.records[key]["source"] not in (None, source):
            status = "stale"
        if status != "posted":
            if status != "missing":
                self.document(key, status, [group])
            return
        link = self.records[key]["link"]
        data = link["data"]
        party = (self.cfg.get("customers", {}).get(self.order.customer) if group == "ar"
                 else self.cfg.get("suppliers", {}).get(group[0]))
        if (not party or data.get("supplier" if group != "ar" else "customer") != party
                or data.get("currency") != account["currency"] or data["currency"] != self.cfg.get("currency")):
            self.document(key, "invalid", [group])
            return
        try:
            amount = _number(data["advance_paid"]) if data.get("advance_paid") is not None else None
            if amount is not None and amount > _number(data["grand_total"]):
                raise ValueError
        except _BAD:
            self.document(key, "invalid", [group])
            return
        self.targets[_TYPES[key.partition(":")[0]], link["name"]] = (key, group, "advance_allocated")
        if amount is not None:
            _add(account, "order_advance", amount)
        self.document(key, "posted", [group], currency=data["currency"], advance=amount)

    def credit(self, key, group, data, amount, outstanding):
        """Validate the native basis and distinguish self-outstanding from direct offsets."""
        pk = key.split(":")[1]
        customer = group == "ar"
        original = "sinv" if customer else f"pinv:{pk}"
        plan = self.plans[key]
        expected = plan["payload"]
        if (not self.service or self.state(original) != "posted" or plan["source"] != int(pk)
                or original not in plan["requires"] or data.get("is_return") not in (1, "1")
                or expected.get("is_return") not in (1, "1")
                or data.get("return_against") != self.records[original]["link"]["name"]
                or expected.get("return_against") != data["return_against"]
                or data.get("update_stock") not in (0, "0")
                or expected.get("update_stock") not in (0, "0")
                or amount >= 0 or not amount <= outstanding <= 0):
            raise ValueError
        independent = data.get("update_outstanding_for_self")
        if independent not in (0, "0", 1, "1") or int(independent) != int(expected["update_outstanding_for_self"]):
            raise ValueError
        if customer:
            basis = self.options["customer_credits"][pk]
            payment = self.payments[int(pk)]
            if (basis.get("confirmed") is not True or not basis.get("reference") or not int(independent)
                    or payment["direction"] != "客户退款" or not payment["verified"]
                    or payment["amount"] != -amount or payment["currency"] != data["currency"]):
                raise ValueError
        else:
            basis = self.adjustments[pk]
            if (basis["mode"] != "debit" or f"pr-return:{pk}" not in plan["requires"]
                    or _number(basis["amount"]) != -amount
                    or basis["reduction"] != -amount):
                raise ValueError
        if not int(independent):
            if outstanding:
                raise ValueError
            # The ERP entry reduced the original outstanding. This is not a payment.
            self.offsets[original] -= amount
            self.offsets[key] += amount

    def invoice(self, key):
        credit = key.startswith(_CREDITS)
        if key.startswith("sinv-credit:"):
            self.sources[key] = "ar"
        group = self.sources.get(key)
        account = self.accounts.get(group)
        status = self.current(key)
        if status == "posted" and group in self.holds:
            status = "stale"
        if status != "posted" or not account:
            self.document(key, status if status != "posted" else "orphan", [group])
            return
        link = self.records[key]["link"]
        data = link["data"]
        try:
            total = _number(data["grand_total"], signed=credit)
            outstanding = _number(data["outstanding_amount"], signed=credit)
            party, name = (("customer", self.cfg["customers"][self.order.customer]) if group == "ar"
                           else ("supplier", self.cfg["suppliers"][group[0]]))
            if not total or data["currency"] != account["currency"] or not name or data[party] != name:
                raise ValueError
            reduction = None
            if credit:
                self.credit(key, group, data, total, outstanding)
            elif outstanding > total or data.get("is_return", 0) not in (0, "0") or data.get("return_against"):
                raise ValueError
            elif key.startswith("pinv:"):
                basis = self.adjustments.get(key.split(":")[1])
                if basis and basis["mode"] == "net":
                    if (_number(basis["amount"]) != total or not basis["reduction"]
                            or key.replace("pinv:", "pr-return:") not in self.plans[key]["requires"]):
                        raise ValueError
                    reduction = basis["reduction"]
        except _BAD:
            self.document(key, "invalid", [group])
            return
        self.targets[_TYPES[key.partition(":")[0]], link["name"]] = (key, group, "invoice_allocated")
        _add(account, "invoice_total", total)
        _add(account, "outstanding", outstanding)
        if credit:
            _add(account, "credits", -total)
            _add(account, "credit_outstanding", outstanding)
        if reduction:
            _add(account, "net_reduction", reduction)
        self.document(key, status, [group], currency=data["currency"], amount=total, outstanding=outstanding)

    def payment(self, key):
        payment = self.payments.get(int(key.split(":")[1]))
        status = self.current(key)
        if not payment:
            self.document(key, status if status != "posted" else "orphan", [])
            return
        supplier = payment["direction"] == "实际支出"
        refund = payment["direction"] == "客户退款"
        groups = [(r["vendor"], r["purchase"]) for r in payment["allocations"]] if supplier else ["ar"]
        if status == "posted" and self.holds.intersection(groups):
            status = "stale"
        if not groups and status == "missing" and not any(
                str(r.details.get("transaction_ref")) == str(payment["id"]) for r in self.groups.get("settle", ())):
            return  # Unrelated native business expenses are not AP.
        if not payment["verified"]:
            for group in groups or [None]:
                self.issue("review", key, group)
        if status != "posted":
            self.document(key, status, groups, native_verified=payment["verified"])
            return
        data = self.records[key]["link"]["data"]
        try:
            amount = _number(data["paid_amount"])
            shares = []
            for ref in data["references"]:
                target, group, column = self.targets[ref["reference_doctype"], ref["reference_name"]]
                share = _number(ref["allocated_amount"], signed=True)
                if (group not in groups or not share or (share < 0) != target.startswith(_CREDITS)
                        or refund and target != f"sinv-credit:{payment['id']}"
                        or not refund and target.startswith("sinv-credit:")
                        or (share < 0 and target in self.offsets) or any(s[0] == target for s in shares)):
                    raise ValueError
                shares.append((target, group, column, share))
            allocated = sum((r[3] for r in shares), _ZERO)
            expected = (-amount if shares else _ZERO) if refund else amount
            if (not amount or payment["amount"] != amount or not payment["verified"]
                    or _number(data["received_amount"]) != amount
                    or data["payment_type"] != ("Pay" if supplier or refund else "Receive")
                    or data["party_type"] != ("Supplier" if supplier else "Customer")
                    or data["party"] != self.plans[key]["payload"]["party"]
                    or data["reference_no"] != payment["ref"]
                    or allocated != expected
                    or ("total_allocated_amount" in data and _number(data["total_allocated_amount"]) != abs(allocated))):
                raise ValueError
            if supplier and any(sum(s[3] for s in shares if s[1] == (part["vendor"], part["purchase"]))
                                != part["amount_cny"] for part in payment["allocations"]):
                raise ValueError
            unallocated = _number(data["unallocated_amount"]) if "unallocated_amount" in data else None
            if unallocated is not None and unallocated + abs(allocated) != amount:
                raise ValueError
            required = self.plans[key]["requires"]
            if refund and any(k.startswith("pay:") and k not in self.counted for k in required):
                raise ValueError
            if refund and shares and (len(shares) != 1 or shares[0][0] not in required or unallocated != 0
                                      or "total_allocated_amount" not in data):
                raise ValueError
        except _BAD:
            self.document(key, "invalid", groups, native_verified=payment["verified"])
            return
        facts = dict(amount=amount, currency=payment["currency"], native_verified=True,
                     direction=payment["direction"],
                     allocations=[dict(target=k, amount=_fmt(n)) for k, _, _, n in shares])
        if refund:
            account = self.accounts["ar"]
            _add(account, "refunds", amount)
            _add(account, "cash_net", -amount)
            facts["unallocated_refund"] = unallocated
            if unallocated is None:
                self.issue("refund_missing", key, "ar")
            else:
                _add(account, "unallocated_refund", unallocated)
                if unallocated:
                    self.issue("refund", key, "ar")
        for target, group, column, share in shares:
            self.allocations[target] += share
            _add(self.accounts[group], column, share)
            if not refund:
                _add(self.accounts[group], "cash_net", share)
        self.counted.add(key)
        self.document(key, status, groups, **facts)

    def compare(self, group, account):
        n, e = account["native"], account["erp"]
        if account["currency"] != self.cfg.get("currency"):
            self.issue("currency", group=group)
        for k in account["documents"]:
            if self.state(k) != "posted":
                continue
            doc = self.records[k]["link"]["data"]
            if k.startswith(("so", "po:")):
                if doc.get("advance_paid") is None:
                    e["order_advance"] = None
                    if k in self.allocations:
                        self.issue("advance_missing", k, group)
                elif self.valid.get(k) and _number(doc["advance_paid"]) != self.allocations.get(k, 0):
                    self.issue("advance", k, group, erp=_number(doc["advance_paid"]), linked=self.allocations.get(k))
            elif k.startswith(_INVOICES) and self.valid.get(k):
                amount = _number(doc["outstanding_amount"], signed=True)
                linked = self.allocations.get(k, _ZERO) + self.offsets.get(k, _ZERO)
                if amount + linked != _number(doc["grand_total"], signed=True):
                    self.issue("allocation", k, group, erp=amount, linked=linked)
        if "refund_missing" in account["issues"]:
            e["unallocated_refund"] = None
        # Preserve the native contract and settlement history. The comparison basis
        # changes only on a verified credit or a verified net bill, never on a refund alone.
        adjustment = (e["credits"] or _ZERO) + (e["net_reduction"] or _ZERO)
        total, due = n["total"], n["open"]
        cleared = n["cleared"]
        if adjustment:
            total, due = total - adjustment, due - adjustment
            account["adjusted"] = dict(total=_fmt(total), open=_fmt(due))
            cleared = due == 0 and n["verified_net"] == total
            if total < 0:
                self.issue("credit", group=group)
            if e["outstanding"] == 0 and e["credit_outstanding"]:
                self.issue("offset", group=group)
        if e["invoice_total"] is None:
            self.issue("unbilled", group=group)
        elif e["invoice_total"] != total:
            self.issue("total", group=group, native=total, erp=e["invoice_total"])
        elif due is not None and e["outstanding"] != due:
            self.issue("open", group=group, native=due, erp=e["outstanding"])
        if n["verified_net"] is not None and (e["cash_net"] or _ZERO) != n["verified_net"]:
            self.issue("cash", group=group, native=n["verified_net"], erp=e["cash_net"])
        if account["issues"]:
            account["status"] = "review"
        elif cleared and e["outstanding"] == 0 and (
                e["invoice_allocated"] == e["invoice_total"] or adjustment and total == 0 and group != "ar"):
            account["status"] = "matched"
        else:
            account["status"] = "open"
        received = group == "ar"
        label = "待收" if received else "待付"
        pre = "预收" if received else "预付"
        opened = due
        if opened is not None and opened < 0:
            label, opened = "超收待查" if received else "超付待查", -opened
        account["incomplete"] = any(not self.valid[k] for k in account["documents"])
        account["display"] = (f'{account["label"]}（{account["currency"]}）· 本单{label} {_show(opened)}'
                              f' · ERP 已核实发票未结 {_show(e["outstanding"])} · 订单{pre} {_show(e["order_advance"])}'
                              f' · 本单已核销净额 {_show(n["verified_net"])} · ERP 已核实收付款净额 {_show(e["cash_net"])}')
        if adjustment:
            account["display"] += f' · 已核减 {_show(adjustment)} · 调整后约定 {_show(total)}'
        if e["credits"] is not None:
            account["display"] += f' · 红字发票未结 {_show(e["credit_outstanding"])}'
        if e["refunds"] is not None:
            account["display"] += f' · 客户退款 {_show(e["refunds"])}'
            account["display"] += f' · 客户退款借方待分配 {_show(e["unallocated_refund"])}'
        if account["incomplete"]:
            account["display"] += " · 有单据未计入"
        account["native"] = {k: _fmt(v) if k != "cleared" else v for k, v in n.items()}
        account["erp"] = {k: _fmt(v) for k, v in e.items()}

    def run(self):
        for key in self.sources:
            if key.startswith(("so", "po:")):
                self.order_balance(key)
        keys = self.records.keys() | self.plans.keys() | {f"pay:{pk}" for pk in self.payments}
        for key in sorted(keys, key=lambda k: (k.startswith(_CREDITS), k)):
            if key.startswith(_INVOICES):
                self.invoice(key)
        self.counted = set()
        for pk in sorted(int(k[4:]) for k in keys if k.startswith("pay:")):
            self.payment(f"pay:{pk}")
        self.valid = {r["key"]: r["state"] == "posted" for r in self.documents}
        for group, account in self.accounts.items():
            self.compare(group, account)
        status = ("review" if self.issues else "empty" if not self.accounts else
                  "matched" if all(a["status"] == "matched" for a in self.accounts.values()) else "open")
        return _result(status, list(self.accounts.values()), self.documents, self.issues)


def _result(status, accounts, documents, issues):
    display = {"review": "存在待核对项，仅列已核实的 ERP 金额", "empty": "暂无应收应付依据",
               "open": "本单仍有未结往来", "matched": "本单收付及发票分配相符"}[status]
    return dict(status=status, display=display + "。按最近回读逐单核对，预收预付与退款待分配另列。",
                accounts=accounts, documents=documents, discrepancies=issues)


def summarize(order, snapshot, cfg, links):
    """JSON-safe comparison for an authorized order. Never grants approval or determines release."""
    try:
        with localcontext() as ctx:
            ctx.prec = 96
            return _Report(order, snapshot, cfg, links).run()
    except _BAD:
        return _result("review", [], [], [dict(code="snapshot", key="", source=None, message=_ISSUES["snapshot"],
                                               native=None, erp=None, linked_amount=None, delta=None)])
