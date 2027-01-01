"""Owner-only review of one already authorized order snapshot. No new queries."""
from datetime import date
from decimal import Decimal, DecimalException, ROUND_CEILING, localcontext

from django.core.exceptions import ValidationError
from django.utils import timezone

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


def _delivery(order, snapshot, today):
    # Only a recorded departure can be compared with the expected date.
    # The later B/L copy and the timestamp of an edit are not departure dates.
    rows = [r for r in snapshot["groups"]["ship"] if r.details.get("stage") == "已出运"]
    if rows:
        try:
            sent = date.fromisoformat(rows[0].details.get("day"))
        except (TypeError, ValueError):
            sent = None
        if len(rows) != 1 or not sent or sent > today:
            return dict(label="出运日期待核对", attention=True)
        gap = (sent - order.due).days
        label = "交期当天出运" if not gap else f"{'晚' if gap > 0 else '提前'} {abs(gap)} 天出运"
        return dict(label=label, sent=sent, attention=gap > 0)
    if snapshot.get("shipment") in ("已出运", "已交提单副本"):
        return dict(label="出运依据待核对", attention=True)
    elapsed = (today - order.due).days
    if elapsed > 0:
        return dict(label=f"已过交期 {elapsed} 天，未见出运记录", attention=True)
    return dict(label="今天到交期" if not elapsed else f"距交期 {-elapsed} 天", attention=not elapsed)


def _review_board(order, snapshot):
    from .trade_reconciliation import _order_ledger

    groups = snapshot["groups"]
    today = timezone.localdate()
    customer_cash = [r for r in groups["payment"] if r.details["direction"] != "实际支出"]
    verified_net = None
    verified = set()
    if customer_cash and snapshot["contract"]:
        # Reuse the same read-only projection as payment_feedback. It cannot
        # decide clearance or check for evidence reused across other orders.
        ledger = _order_ledger(order, rows=snapshot["rows"])
        ar = ledger["ar"]
        if not ar["issue"] and ar["net"] == snapshot["paid"]:
            verified_net = ar["verified_net"]
            verified = {p["id"] for p in ledger["payments"]
                        if p["direction"] != "实际支出" and p["verified"]}

    # One point per milestone (the latest saved entry in each group). Keep
    # distinct shipping stages. Never show post-contract trials as the quote.
    milestones = []
    for tab, title, scope in (
        ("contract", "签订合同", "sales"),
        ("plan", "工序排期", "production"),
        ("report", "生产日报", "production"),
        ("quality", "出货抽检", "production"),
        ("pack", "装箱", "production"),
        ("payment", "收支登记", ""),
        ("release", "放单记录", ""),
    ):
        rows = groups.get(tab)
        if rows:
            milestones.append(dict(row=rows[-1], title=title, tab=tab, count=len(rows), scope=scope))
    stages = {r.details.get("stage"): r for r in groups["ship"]}
    for title, row in stages.items():
        milestones.append(dict(row=row, title=title, tab="ship"))
    milestones.sort(key=lambda entry: entry["row"].pk)
    for entry in milestones:
        entry["shipping"] = entry["tab"] in ("quality", "pack", "ship", "payment", "release")

    # Reuse the production calendar's existing forecast only for unfinished
    # work. A forecast is not a reported completion or a delivery date.
    late_plans = [plan for plan in snapshot.get("plans", {}).values()
                  if getattr(plan, "finish", None) and plan.left and plan.finish > order.due]
    late_plans.sort(key=lambda plan: (plan.finish, plan.pk))

    # A re-inspection supersedes the older decision for that style only.
    # Counts from multiple processes or inspections are not unique pieces.
    inspections = {r.details.get("item"): r for r in groups["quality"]}
    latest_checks = sorted(inspections.values(), key=lambda row: row.pk, reverse=True)
    cases = sorted(snapshot.get("complaints", {}).values(), key=lambda row: row.pk, reverse=True)
    reports = groups["report"]
    notes = [row for row in reversed(reports) if row.details.get("note")]
    leads = groups.get("lead", [])
    last_lead = leads[-1] if leads else None
    stopped = last_lead and last_lead.details.get("stage") in ("暂停", "拒绝联系")
    return dict(
        delivery=_delivery(order, snapshot, today), milestones=milestones,
        late_plans=late_plans, has_customer_cash=bool(customer_cash), verified_net=verified_net,
        verified_count=len(verified), customer_rows=[
            dict(row=row, verified=row.pk in verified) for row in reversed(customer_cash)
        ],
        inspections=latest_checks, waiting=sum(r.details["decision"] == "待返工" for r in latest_checks),
        rework=sum(r.details.get("report_kind") == "返工" for r in reports), reports=len(reports),
        notes=notes, cases=cases, open_cases=sum(r.details["status"] != "已结案" for r in cases),
        lead=last_lead, stopped=stopped,
    )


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
    return dict(board=_review_board(order, snapshot),
                quote_cost=quote_cost, quote_spread=quote_spread, styles=styles, missing_styles=list(missing),
                style_issues=list(missing.items()),
                received=snapshot["paid"] + refunds, refunds=refunds,
                cash=snapshot["net"] if groups["payment"] else None,
                expenses=expenses, missing_notes=missing_notes, unpriced=unpriced, matched=matched,
                incomplete=sum(bool(line["gaps"]) for line in expenses),
                budget=budget, comparable=comparable, variance=comparable - budget if matched else None,
                supplier_adjustment_hold=supplier_hold,
                supplier_open=sum(b["open"] for b in bills.values()) if bills and not supplier_hold else None,
                wage_total=wage_total, pending_wages=pending)
