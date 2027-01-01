"""Current order finance projection. Payment is cash, settlement is allocation, review is neither."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Q
from django.db.models.fields.json import KT
from django.db.models.functions import Lower, Trim
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_forms import CURRENCIES, SECTIONS
from .trade_payables import obligations
from .trade_payment_check import valid_payment

REVIEW = "finance_review"
LABELS = {"verify": "已核销", "return": "退回核对", "withdraw": "已撤销核销"}
KINDS = ("payment", "contract", "settle", "payable", "stock", REVIEW)
ZERO = Decimal(0)
_BAD = (ValueError, TypeError, KeyError, AttributeError, DecimalException, OverflowError, ValidationError)


def _customer_amount(p):
    return p["amount"] if p["direction"] == "客户到账" else -p["amount"]


def _sales(contracts, sales):
    from .trade_logic import contract_total
    ar = dict(total=None, deposit=None, deposit_due=None, balance_due=None, deposit_open=None,
              balance_open=None, open=None, net=None, verified_net=None, cleared=False, issue="")
    if any(p["issue"] for p in sales):
        ar["issue"] = "客户流水不完整，请先核对日期、方向、金额及凭证编号。"
        return ar
    net = ar["net"] = sum(map(_customer_amount, sales), ZERO)
    if len(contracts) != 1:
        ar["issue"] = "尚无销售合同。" if not contracts else "存在多份合同，请先核对。"
        return ar
    data = contracts[0].details
    try:
        total = contract_total(data)
        fields = SECTIONS["contract"][1]
        deposit = fields["deposit"].clean(data["deposit"])
        first = fields["deposit_date"].clean(data.get("deposit_date"))
        last = fields["balance_date"].clean(data["balance_date"])
        if total is None or deposit > total or (deposit and (not first or first > last)):
            raise ValueError
    except _BAD:
        ar["issue"] = "合同金额、定金或账期不完整，请核对原约定。"
        return ar
    outstanding = total - net
    ar.update(total=total, deposit=deposit, balance=total-deposit, deposit_due=first if deposit else None, balance_due=last,
              open=outstanding, deposit_open=max(deposit-net, ZERO),
              balance_open=max(total-max(deposit, net), ZERO), excess=max(-outstanding, ZERO))
    running = ZERO
    for p in sorted(sales, key=lambda p: (p["day"], p["direction"] == "客户退款")):
        running += _customer_amount(p)
        if running < 0:
            ar["issue"] = "退款超过当日累计到账，请核对原流水。"
            break
    return ar


def _purchases(groups, entries):
    """Verify the source of each *effective* match before using the existing lot and term logic."""
    from .trade_readiness import receipt_conflicts
    terms = {(r.details["vendor"], r.details["purchase"]): r for r in groups["payable"]}
    links = {str(r.details["transaction_ref"]): r for r in groups["settle"]}
    if not (terms or links):
        return {}, {}
    if receipt_conflicts({"groups": groups}):
        raise ValueError
    amounts = {}
    for ref, row in links.items():
        link = row.details
        if link["target_bill"] == "undo":
            continue
        p = entries[ref]
        if p["direction"] != "实际支出" or p["issue"] or row.pk <= p["id"]:
            raise ValueError
        parts = link["allocations"] if link["target_bill"] == "split" else [link]
        shares = {}
        for part in parts:
            key = part["vendor"], part["purchase"]
            value = Decimal(str(part["amount_cny"]))
            if key in shares or key not in terms or not value.is_finite() or value <= 0:
                raise ValueError
            shares[key] = value
        if (not shares or len({k[0] for k in shares}) != 1
                or sum(shares.values()) != Decimal(str(link["amount_cny"]))
                or (p["currency"] == "CNY" and sum(shares.values()) != p["amount"])):
            raise ValueError
        amounts[ref] = shares
    bills = obligations([r.details for r in terms.values()], [r.details for r in groups["stock"]],
                        {k: v.details for k, v in links.items()})
    for key, bill in bills.items():
        fields = SECTIONS["payable"][1]
        term = terms[key].details
        for field in ("total_cny", "advance", "credit_days", "advance_due"):
            fields[field].clean(term.get(field))
        if (not all(key) or bill["open"] < 0 or bill["changed"] or bill["advance"] > bill["total"]
                or (bill["full"] and bill["full"] > timezone.localdate())):
            raise ValueError
        bill.update(currency="CNY", verified_paid=ZERO, cleared=False, terms_id=terms[key].pk,
                    credit_days=int(term["credit_days"]),
                    advance_due=date.fromisoformat(bill["advance_due"]) if bill["advance"] else None)
    for ref, shares in amounts.items():
        p = entries[ref]
        p["basis"].update(settle=links[ref].pk, terms=[terms[key].pk for key in shares])
        p["allocations"] = [dict(vendor=v, purchase=po, amount_cny=value)
                            for (v, po), value in shares.items()]
    return bills, amounts


def _posting(row, currency, contract_id):
    data = row.details if isinstance(row.details, dict) else {}
    valid = valid_payment(data)
    day = date.fromisoformat(data["day"]) if valid else None
    ref = data.get("ref")
    direction = data.get("direction")
    ok = (valid and day <= timezone.localdate() and currency in CURRENCIES
          and isinstance(ref, str) and ref.strip())
    if ok and "receipt_total" in data:
        try:
            gross = Decimal(str(data["receipt_total"]))
            ok = (direction == "客户到账" and gross.is_finite() and gross.as_tuple().exponent >= -6
                  and Decimal(str(data["amount"])) <= gross <= 999999999)
        except _BAD:
            ok = False
    basis = dict(currency=currency)
    if direction != "实际支出":
        basis["contract"] = contract_id
    return dict(id=row.pk, actor_id=row.actor_id, day=day, ref=ref if isinstance(ref, str) else "",
                direction=direction if direction in ("客户到账", "客户退款", "实际支出") else "",
                amount=Decimal(str(data["amount"])) if valid else None, currency=currency,
                verified=False, verified_on=None, issue="" if ok else "流水信息待核对",
                basis=basis, allocations=[], history=[], status="待业务核销")


def _apply_history(p, history):
    # Reviews bind the exact payment, contract or supplier allocation, not a label or rounded sum.
    for row in history:
        data = row.details
        decision = data.get("decision")
        current = data.get("basis") == p["basis"]
        signed = (row.pk > p["id"] and isinstance(decision, str) and decision in LABELS and isinstance(data.get("reason"), str)
                  and (decision != "verify" or data.get("checked_amount") == str(p["amount"]))
                  and data["reason"].strip() and (decision == "withdraw" or row.actor_id != p["actor_id"]))
        p["history"].append(dict(id=row.pk, actor_id=row.actor_id, when=row.created, current=current,
                                 result=LABELS[decision] if signed else "记录待核对", reason=data.get("reason", "")))
        p["verified"] = bool(current and signed and decision == "verify" and not p["issue"] and p["eligible"])
        p["verified_on"] = timezone.localdate(row.created) if p["verified"] else None
        p["status"] = (LABELS[decision] if signed and current and p["eligible"] and not p["issue"]
                       else "依据已变化，待重新核对")


def _valid_shares(rows):
    """A reference shared across orders must describe one receipt, with distinct shares."""
    first = rows[0]
    seen = set()
    total = None
    allocated = ZERO
    for row in rows:
        data = row.details
        whole = data.get("receipt_total")
        if (row.order_id in seen or row.buyer != first.buyer or row.code != first.code
                or data.get("currency", row.code) != row.code or data.get("direction") != "客户到账"
                or data.get("day") != first.details.get("day") or not valid_payment(data)
                or not valid_payment(dict(data, amount=whole))):
            return False
        gross = Decimal(str(whole))
        if total is not None and gross != total:
            return False
        total = gross
        seen.add(row.order_id)
        allocated += Decimal(str(data["amount"]))
    return allocated <= total


def _live_rows(order):
    # One statement for the requested ledger and its owner's matching references.
    # Sibling movements can veto an allocation but never appear as this order's cash.
    scoped = TradeStep.objects.filter(order__owner_id=order.owner_id).annotate(
        receipt_key=Lower(Trim(KT("details__ref"))),
    )
    refs = scoped.filter(order_id=order.pk, kind="payment").exclude(receipt_key="").order_by().values("receipt_key")
    movements = scoped.filter(
        Q(order_id=order.pk, kind__in=KINDS) | Q(kind="payment", receipt_key__in=refs)
    ).annotate(buyer=F("order__customer"), code=F("order__currency")).order_by("pk")
    rows, issues = [], {}
    by_ref = defaultdict(list)
    for row in movements:
        if row.order_id == order.pk:
            rows.append(row)
        if row.kind != "payment" or not isinstance(row.details, dict):
            continue
        if row.order_id == order.pk and row.details.get("currency", row.code) != row.code:
            issues[str(row.pk)] = "流水币种与订单不符，请核对原凭证。"
        ref = row.details.get("ref")
        if isinstance(ref, str) and ref.strip():
            by_ref[ref.strip().casefold()].append(row)
    for group in by_ref.values():
        if len(group) > 1 and not _valid_shares(group):
            for row in group:
                if row.order_id == order.pk:
                    issues.setdefault(str(row.pk), "同号流水分配冲突，请核对原凭证。")
    return rows, issues


def _project(order, rows, issues=None):
    groups = defaultdict(list)
    history = defaultdict(list)
    for r in rows:
        groups[r.kind].append(r)
        if r.kind == REVIEW and isinstance(r.details, dict):
            history[str(r.details.get("payment_id"))].append(r)
    contracts = groups["contract"]
    contract_id = contracts[0].pk if len(contracts) == 1 else None
    entries = {str(r.pk): _posting(r, order.currency, contract_id) for r in groups["payment"]}
    for key, issue in (issues or {}).items():
        entries[key]["issue"] = issue
    refs = defaultdict(list)
    for p in entries.values():
        refs[p["ref"].strip().casefold()].append(p)
    for same in refs.values():
        if len(same) > 1:
            for p in same:
                p["issue"] = "本单流水编号重复"
    ap_issue = ""
    try:
        bills, amounts = _purchases(groups, entries)
    except _BAD:
        bills, amounts = {}, {}
        ap_issue = "采购约定、合格收货或付款关联存在缺项或冲突，暂不合计应付。"
    sales = [p for p in entries.values() if p["direction"] != "实际支出"]
    ar = _sales(contracts, sales)
    for ref, p in entries.items():
        p["eligible"] = not p["issue"] and (ref in amounts if p["direction"] == "实际支出" else not ar["issue"])
        _apply_history(p, history[ref])
        if p["verified"]:
            for key, amount in amounts.get(ref, {}).items():
                bills[key]["verified_paid"] += amount
    if not ar["issue"]:
        ar["verified_net"] = sum((_customer_amount(p) for p in sales if p["verified"]), ZERO)
        ar["cleared"] = ar["open"] == 0 and all(p["verified"] for p in sales)
    for bill in bills.values():
        bill["cleared"] = bill["open"] == 0 and bill["verified_paid"] == bill["total"]
    return dict(order_id=str(order.pk), currency=order.currency, revision=order.revision,
                payments=list(entries.values()), ar=ar,
                ap=list(bills.values()), ap_issue=ap_issue)


def _order_ledger(order, *, rows=None):
    """Internal projection. Feedback may reuse the exact snapshot already used to render the payment page."""
    with localcontext() as ctx:
        ctx.prec = 64
        if rows is not None:
            # Preloaded projections remain query-free. Review and locked release
            # always request the live ledger, even if an older page looked clear.
            return _project(order, rows)
        current, issues = _live_rows(order)
        return _project(order, current, issues)


def effective_ledger(order, *, rows=None):
    """Show net obligations without changing original contract, cash or ERP requests."""
    from .bridge_effective import effects
    from .trade_payables import adjust_bills
    with localcontext() as ctx:
        ctx.prec = 64
        ledger = _order_ledger(order, rows=rows)
        changes = effects(order)
        ar, credit = ledger["ar"], changes["ar"]
        if not ar["issue"]:
            if changes["ar_hold"] or not ZERO <= credit <= ar["total"]:
                ar.update(issue="销售调整回执待核对，请先回读 ERP 单据。", cleared=False,
                          open=None, deposit_open=None, balance_open=None)
            elif credit:
                original, net = ar["total"], ar["net"]
                collectible = original - credit
                deposit = min(ar["deposit"], collectible)
                cleared = (collectible == net == ar["verified_net"] and
                           all(p["verified"] for p in ledger["payments"] if p["direction"] != "实际支出"))
                ar.update(gross_total=original, credit=credit, total=collectible, deposit=deposit,
                          balance=collectible-deposit, open=collectible-net, excess=max(ZERO, net-collectible),
                          deposit_open=max(ZERO, deposit-net), balance_open=max(ZERO, collectible-max(deposit, net)),
                          cleared=cleared)
        bills = {(b["vendor"], b["purchase"]): b for b in ledger["ap"]}
        adjust_bills(bills, changes)
        return ledger


def finance_state(order, *, user):
    """Owner-only current read. Release callers must hold the order lock across their own decision."""
    if not getattr(user, "is_authenticated", False) or not can_view_business_workflows(user):
        raise PermissionDenied
    current = TradeOrder.objects.filter(pk=order.pk, owner=user).first()
    if current is None:
        raise PermissionDenied
    return effective_ledger(current)
