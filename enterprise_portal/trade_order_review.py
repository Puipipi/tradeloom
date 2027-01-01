"""Owner-only review of one already authorized order snapshot. No new queries."""
from decimal import Decimal, DecimalException, ROUND_CEILING, localcontext

from django.core.exceptions import ValidationError

from .trade_cash import payable_hold
from .trade_forms import SECTIONS
from .trade_logic import posted_budget
from .trade_price_trial import _cost_inputs
from .trade_units import arrival_issue
from .trade_wages import rate_values


def _supplier_issue(row, offer, design, values):
    # Compare the signed basis, not the supplier's eligibility today.
    if (not offer or offer.pk >= row.pk or offer.details.get("item") != row.details["item"]
            or offer.details.get("design_id") != design.pk):
        return "请核对原供应商报价、款号及款式版本。"
    data = offer.details
    fields = SECTIONS["offer"][1]
    checked = {}
    for label, keys in (
        ("采购单位", ("unit",)),
        ("税费及运费口径", ("tax",)),
        ("供应商单价及询价量", ("price", "need")),
        ("起订量和补价", ("moq", "extra")),
        ("另列税运费", ("inbound", "charge_tax")),
    ):
        try:
            for key in keys:
                checked[key] = fields[key].clean(data.get(key))
        except ValidationError:
            return f"请核对{label}。"
    if issue := arrival_issue(checked):
        # Recording a new offer now cannot revise the pre-contract estimate.
        return issue.split("。", 1)[0] + "。"
    try:
        use = (values["qty"] * values["usage"] * (1 + values["loss"] / 100)).quantize(
            Decimal("0.000001"), rounding=ROUND_CEILING)
    except DecimalException:
        return "请核对含损耗用量。"
    if checked["need"] != use:
        return "含损耗用量与供应商询价量不符。"
    if use < checked["moq"] and checked["extra"] is None:
        return "低于起订量，请核对补价。"
    tax, freight = checked["charge_tax"], checked["inbound"]
    if (tax and checked["tax"].startswith("含税")) or (freight and not checked["tax"].endswith("不含运")):
        return "另列税运费与原报价口径不符。"
    if (tax or freight) and row.details.get("arrival_costs") not in ("include", "included"):
        return "请核对另列税运费是否已计入测算。"
    return ""


def _estimates(snapshot, currency):
    # Later recalculations are what-if scenarios, not a new basis for the signed order.
    latest, offers = {}, {}
    for step in snapshot["rows"]:
        if step.kind == "contract":
            break
        item = step.details.get("item")
        if step.kind == "offer":
            offers[str(step.pk)] = step
        if step.kind in ("design", "offer", "labor"):
            latest.pop(item, None)
        elif step.kind == "cost" and step.details.get("source") == "供应商实报":
            latest[item] = step
    lines, missing = [], {}
    for item, design in snapshot["items"].items():
        row = latest.get(item)
        values = _cost_inputs(row.details, historic=False) if row and row.pk > design.pk else None
        if not values or values["qty"] != Decimal(design.details["qty"]):
            missing[item] = "缺少可核对的签约前测算，或款式、用量及报价依据有变。"
            continue
        if currency == "CNY" and values["exchange"] != 1:
            missing[item] = "请核对原测算汇率，人民币结算时汇率应为 1。"
            continue
        offer = offers.get(str(row.details.get("offer")))
        if issue := _supplier_issue(row, offer, design, values):
            missing[item] = issue
            continue
        if "roll_basis" in row.details or "roll_trace" in row.details:
            from .trade_price_trial import checked_cost_basis
            try:
                checked_cost_basis(row.details, offer.details, design, currency=currency)
            except ValidationError as exc:
                missing[item] = exc.messages[0]
                continue
        lines.append(dict(item=item, pk=row.pk, quantity=values["qty"], margin=values["margin"],
                          exchange=values["exchange"], total=values["unit_cost"] * values["qty"]))
    return lines, missing


def _wages(groups):
    # A correction supersedes the earlier rate on the same report. Neither is a cash payment.
    latest = {str(r.details.get("report_id")): r.details for r in groups["work_rate"]}
    pending = 0
    total = None
    for report in groups["report"]:
        values = rate_values(latest.get(str(report.pk), {}))
        if values is None:
            pending += 1
        else:
            _, _, amount = values
            total = amount if total is None else total + amount
    return total, pending


def order_review(order, snapshot, source):
    if snapshot.get("payment_issue") or snapshot.get("adjustments", {}).get("ar_hold"):
        return None
    groups = snapshot["groups"]
    if not (order.quote_revision_id or snapshot["contract"] or groups["payment"]):
        return None
    quote_cost = quote_spread = None
    styles, missing = [], {}
    with localcontext() as ctx:
        ctx.prec = 64
        if source:
            tier = source["tier"]
            quote_cost = Decimal(tier["quantity"]) * Decimal(tier["unit_cost"])
            quote_spread = Decimal(tier["tier_total"]) - quote_cost
        elif not order.quote_revision_id and snapshot["contract"]:
            styles, missing = _estimates(snapshot, order.currency)

    refunds = budget = comparable = unpriced = Decimal(0)
    missing_notes = matched = 0
    expenses = []
    # Same missing-field checks as the monthly ledger. These fields do not verify an allocation.
    fields = (("ref", "流水或凭证号"), ("note", "用途和核对依据"), ("evidence", "凭证位置"))
    for row in groups["payment"]:
        data = row.details
        amount = Decimal(str(data["amount"]))
        if data["direction"] == "客户退款":
            refunds += amount
        if data["direction"] != "实际支出":
            continue
        # Payment splits, whole-bank receipt totals and supplier matches are not extra cash.
        expected = posted_budget(data)
        delta = None
        if expected is None:
            unpriced += amount
        else:
            budget += expected
            comparable += amount
            matched += 1
            delta = amount - expected
        gaps = {key: label for key, label in fields if not str(data.get(key) or "").strip()}
        if expected is None and data.get("expense_budget") not in (None, ""):
            gaps["budget"] = "预算异常"
        if "evidence" in gaps:
            missing_notes += 1
        expenses.append(dict(pk=row.pk, ref=data.get("ref"), category=data.get("expense_type"),
                             amount=amount, budget=expected, difference=delta, gaps=gaps))
    wage_total, pending = _wages(groups)
    bills = snapshot["obligations"]
    supplier_hold = payable_hold(snapshot)
    return dict(quote_cost=quote_cost, quote_spread=quote_spread, styles=styles, missing_styles=list(missing),
                style_issues=list(missing.items()),
                received=snapshot["paid"] + refunds, refunds=refunds,
                cash=snapshot["net"] if groups["payment"] else None,
                expenses=expenses, missing_notes=missing_notes, unpriced=unpriced, matched=matched,
                incomplete=sum(bool(line["gaps"]) for line in expenses),
                budget=budget, comparable=comparable, variance=comparable - budget if matched else None,
                supplier_adjustment_hold=supplier_hold,
                supplier_open=sum(b["open"] for b in bills.values()) if bills and not supplier_hold else None,
                wage_total=wage_total, pending_wages=pending)
