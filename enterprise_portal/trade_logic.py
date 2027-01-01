"""Order arithmetic and checkpoints. No provider calls or external actions."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from math import ceil
import re

from django.core.exceptions import ValidationError
from django.utils import timezone
from .supplier_checks import offer_block, process_block, process_costs, process_requirements
from .trade_remnants import count_lot, counted_lots
from .trade_report_materials import attributed, batch_lines, issue_covered, link_repair, record_usage, return_covered
from .trade_packing import carton_marks, validate_barcodes
from .trade_units import arrival_issue, compare_yard_price, minimum_issue, offer_billable, purchase_unit
from .trade_process_fees import cost_processes
from .trade_attributes import confirm_attributes
from .trade_payment_review import review_state, save_review
from .trade_payment_check import valid_payment
from .trade_samples import parcel_status, proof_status, validate_parcel, validate_proof, validate_sample
from .trade_claims import claim_status, complaints, validate_claim, validate_complaint, validate_link
from .trade_inspection import credited_quantity, inspect_receipt, inspection_lots, outgoing_inspection, standard_items, standard_limit
from .trade_transport import current_transit, freight_quote, transit_alerts, transport_alerts, update_transit, validate_transport
from .trade_calendar import ShiftCalendar, share_shift
from .trade_buyer import current_shipping_documents
from .trade_payables import purchases, record_terms, record_match, obligations, acceptance_basis



def require(condition, message):
    if not condition:
        raise ValidationError(message)


def dec(value):
    return Decimal(str(value or 0))


def contract_total(contract):
    """Use the contract entry rule for historical amounts. Missing is not paid in full."""
    from .trade_forms import SECTIONS
    if not isinstance(contract, dict):
        return None
    try:
        return SECTIONS["contract"][1]["amount"].clean(contract.get("amount"))
    except ValidationError:
        return None


def checked_arrival_fees(offer):
    """Validate historical fees with the offer form before using either amount."""
    from .trade_forms import SECTIONS

    fields = SECTIONS["offer"][1]
    basis = offer.get("tax")
    if not fields["tax"].valid_value(basis):
        raise ValidationError("请先确认税费及运费口径。")
    try:
        tax = fields["charge_tax"].clean(offer.get("charge_tax"))
        inbound = fields["inbound"].clean(offer.get("inbound"))
    except ValidationError:
        raise ValidationError("请核对供应商报价的另付税费和到厂运费金额。") from None
    if issue := arrival_issue(dict(tax=basis, charge_tax=tax, inbound=inbound)):
        raise ValidationError(issue)
    if (tax and "不含税" not in basis) or (inbound and "不含运" not in basis):
        raise ValidationError("税运口径与另列费用不符，请核对。")
    return tax or Decimal(0), inbound or Decimal(0)


def arrival_fees(offer):
    return sum(checked_arrival_fees(offer)) if offer else Decimal(0)


def show(value):
    return format(value, ".6f").rstrip("0").rstrip(".") or "0"


def _small_order_amount(value):
    text = show(value)
    return "低于 0.000001" if value > 0 and text == "0" else text


def recent(rows, key):
    return {row.details[key]: row for row in rows}


def percent(a, b):
    return f"{100 * dec(a) / dec(b):.1f}%" if b else "待补数量"


def quote_unit(cost, margin):
    return (cost/(1-margin/100)).quantize(Decimal("0.0001"), rounding=ROUND_CEILING)


def release_ready(ready, shipment, balance, released):
    return ready and shipment == "已交提单副本" and balance == 0 and not released


def _valid_copy(steps, today):
    """Check the latest recorded handoff against actual departure, not an estimate or older copy."""
    copy = steps[-1].details
    if not isinstance(copy.get("ref"), str) or not copy["ref"].strip():
        return False
    departure = next((r.details for r in reversed(steps) if r.details.get("stage") == "已出运"), {})
    try:
        return date.fromisoformat(departure["day"]) <= date.fromisoformat(copy["day"]) <= today
    except (KeyError, TypeError, ValueError):
        return False


def material_quantities(qty, details):
    base = dec(qty) * dec(details["usage"])
    spare = base * dec(details["spare"]) / 100
    # Older records included all spares in their reference price.
    required = base + spare
    billable = base if details.get("spare_pricing") == "free" else required
    return required, billable


def floor_checks(groups):
    checks = {str(row.pk): dict(original=row.details, history=[], status=row.details["result"])
              for row in groups["floor_check"]}
    for update in groups["floor_review"]:
        record = checks[update.details["issue"]]
        record["history"].append(update.details)
        record["status"] = update.details["decision"]
    return checks


def _both_suggested_today(first, second):
    # Like SupportReview.reserve, count today's unblocked work even if the
    # sequential forecast starts later (e.g. part of a batch is ready).
    return first.next_count > 0 and second.next_count > 0 and not first.work_note and not second.work_note


def state(order):
    from .bridge_effective import effects
    adjustments = effects(order)
    rows = list(order.steps.all())
    groups = defaultdict(list)
    payment_issue = ""
    for row in rows:
        if row.kind == "payment" and not valid_payment(row.details):
            # Keep the original history in rows. Never infer a balance from a subset.
            payment_issue = "流水待核对，请核实记账日、方向和金额。"
            continue
        groups[row.kind].append(row)
    recheck_documents = current_shipping_documents(groups)
    def last(kind):
        return groups[kind][-1].details if groups[kind] else {}
    items = recent(groups['design'], 'item')
    critical, process_hints = process_requirements(items)
    latest_vendor = set()
    for row in reversed(groups["offer"]):
        d = row.details
        code = d["item"]
        row.exclusion = offer_block(d, order.due)
        key = code, d["vendor"].strip().casefold()
        if code in critical:
            row.exclusion = row.exclusion or process_block(d, items[code])
            if key in latest_vendor:
                row.exclusion = "该厂已有更新的工艺回复，请以最新回复为准。"
        elif code not in items or d.get("design_id") != items[code].pk:
            row.exclusion = "请按当前版款式重新核实供应商报价。"
            continue
        else:
            # A rejected replacement also supersedes the previous reply, but only for its own tier.
            # A legacy row without a unit cannot identify or supersede another tier.
            unit = d.get("unit")
            if not isinstance(unit, str) or not unit.strip():
                continue
            key += (purchase_unit(unit), dec(d["need"]))
            if key in latest_vendor:
                row.exclusion = "同厂同一需求已有更新的回复，请以最新回复为准。"
        latest_vendor.add(key)
    verified = process_costs(critical, groups)
    unchecked = [code for code in critical if code not in verified]
    materials = recent(groups['material'], 'material')
    plans = {str(row.pk): row for row in groups['plan']}
    packs = recent(groups['pack'], 'item')
    quality = recent(groups['quality'], 'item')
    contract = last("contract")
    paid = outflow = dec(0)
    for row in groups['payment']:
        d = row.details
        if d['direction'] == '实际支出':
            outflow += dec(d['amount'])
        else:
            paid += dec(d['amount']) * (1 if d['direction'] == '客户到账' else -1)
    total = contract_total(contract) if contract else dec(0)
    contract_issue = total is None
    if contract_issue and not payment_issue:
        payment_issue = "合同总额待核对，暂不显示余额。"
    original_issue = payment_issue
    credit = adjustments["ar"]
    if not payment_issue and (adjustments["ar_hold"] or not 0 <= credit <= total):
        payment_issue = "销售调整回执待核对，请先回读 ERP 单据。"
    if original_issue:
        paid = outflow = balance = None
    elif payment_issue:
        balance = None
    else:
        balance = total - credit - paid
    today = timezone.localdate()
    alerts = []
    claims, claim_alerts = claim_status(groups, today)
    cases, case_alerts = complaints(groups, today)
    alerts.extend(case_alerts)
    alerts.extend(claim_alerts)
    process_open = bool(critical and not groups["stock"] and not groups["plan"])
    if process_open and unchecked:
        alerts.append("特殊工艺待核厂和核价 · " + "、".join(unchecked))
    lead = last("lead")
    parcels, follow_ups = parcel_status(groups, lead, today)
    alerts.extend(follow_ups)
    if lead.get("next_date") and lead["next_date"] <= today.isoformat() and lead["stage"] not in ("暂停", "拒绝联系"):
        alerts.append("跟进到期 · " + lead["action"])
    if contract and not payment_issue:
        if balance < 0:
            alerts.append(f"超收 {show(-balance)} {order.currency}，请核对到账和退款凭据")
        if contract.get("deposit_date") and contract["deposit_date"] <= today.isoformat() and paid < min(total - credit, dec(contract["deposit"])):
            alerts.append("定金未收齐")
        if balance > 0 and contract["balance_date"] <= today.isoformat():
            alerts.append("尾款到期")
    review = groups["review"][-1] if groups["review"] else None
    proofs, proof_pending = proof_status(groups, items)
    current_costs = {code: basis["cost"] for code, basis in verified.items()}
    approved = bool(review and review.details['decision'] == '核对通过'
                    and not proof_pending
                    and (not process_open or (not unchecked and review.details.get("process_costs") == current_costs))
                    and all(x.pk < review.pk for x in [*items.values(), *materials.values(), *proofs.values()]))
    if proof_pending:
        alerts.append("产前样待确认 · " + "、".join(proof_pending))
    inventory = defaultdict(lambda: [dec(0), dec(0)])
    reductions = defaultdict(list)
    credited_lots = set()
    delivered = set()
    carried, sent = defaultdict(Decimal), defaultdict(Decimal)
    for row in groups["remnant"]:
        sent[row.details["material"]] += dec(row.details.get("sent"))
    for step in groups["stock"]:
        d = step.details
        stock = inventory[d["material"]]
        if d["movement"] == "到货验收":
            delivered.add(d["material"])
            credited = credited_quantity(d, credited_lots)
            if adjustments["returns"]:
                returned = adjustments["returns"].get(step.pk)
                if returned is not None:
                    reductions[d["material"]].append((stock[0], credited, returned))
            stock[0] += credited
        elif d["movement"] == "余料转入":
            carried[d["material"]] += dec(d["amount"])
        elif d["movement"] in ("生产领料", "余料退库"):
            stock[1] += dec(d["amount"]) * (1 if d["movement"] == "生产领料" else -1)
    lots = inspection_lots(groups["stock"])
    awaiting_recheck = set()
    for entry in lots.values():
        if entry["inspection"] == "待复检":
            awaiting_recheck.add(entry["material"])
            alerts.append(f'{entry["material"]} · 批号 {entry["lot"]} 待复检，尚未入库')
    remnants, reserved = counted_lots(groups["remnant"])
    full = bool(materials)
    held_stock = adjustments["stock_hold"]
    if reductions or held_stock:
        # A gross replay can reuse prefetched TradeStep instances. Keep its
        # derived fields separate from this view's net limits and holds.
        from copy import copy
        materials = {code: copy(row) if code in reductions or "*" in held_stock or code in held_stock else row
                     for code, row in materials.items()}
    for code, row in materials.items():
        d = row.details
        row.received, row.issued = inventory[code]
        row.carried, row.sent = carried[code], sent[code]
        row.required, row.billable = material_quantities(items[d["item"]].details["qty"], d)
        row.stock_hold = "*" in held_stock or code in held_stock
        row.supplier_returned = paid_back = dec(0)
        for before, credited, returned in reductions.get(code, ()):
            # The purchase receipt allocates paid units before spare units. A
            # later free delivery cannot replace returned paid units on paper.
            paid = min(credited, max(dec(0), row.billable - before))
            if not 0 < returned <= credited or (0 < paid < credited and returned != credited):
                row.stock_hold = True
                continue
            row.supplier_returned += returned
            paid_back += min(returned, paid)
        row.net_received = row.received - row.supplier_returned
        row.available = row.net_received + row.carried - row.issued - row.sent
        row.reserved = reserved[code]
        if row.supplier_returned and row.available < row.reserved:
            row.stock_hold = True
        row.free = dec(0) if row.stock_hold else row.available - row.reserved
        row.shortage = max(dec(0), row.required - row.net_received - row.carried)
        if row.stock_hold:
            full = False
            alerts.append(f'{code} 供应商退货与库存待核对，请先刷新原单，暂不可领料或新增余料。')
        # Percentage spares can add decimals beyond the precision of individual receipts.
        row.required_text = format(row.required.normalize(), "f")
        row.billable_text = format(row.billable.normalize(), "f")
        row.shortage_text = format(row.shortage.normalize(), "f")
        # Stock carried from another order may cover production but is not a supplier receipt.
        if hasattr(row, "replenish"):
            del row.replenish
        if code in delivered and not row.stock_hold and row.net_received < row.required:
            outstanding = row.required - row.net_received
            paid_units = min(outstanding, max(dec(0), row.billable - row.received) + paid_back)
            row.replenish = dict(
                total=format(outstanding.normalize(), "f"),
                paid=format(paid_units.normalize(), "f"),
                free=format((outstanding - paid_units).normalize(), "f") if row.required > row.billable else "",
                held=code in awaiting_recheck,
            )
        if row.shortage:
            full = False
            if d["arrival"] <= today.isoformat():
                alerts.append(f'{code} 到货不足，缺 {row.shortage_text} {d["unit"]}')
    if items and not approved:
        alerts.append("生产指令待核对")
    done, done_today = defaultdict(int), defaultdict(int)
    def rollup():
        return [0, 0, dec(0), dec(0), dec(0), None]
    daily, weekly = defaultdict(rollup), defaultdict(rollup)
    process_names = Counter((p.details.get("item"), p.details.get("process")) for p in plans.values())
    for row in groups["report"]:
        d = row.details
        done[d["plan"]] += int(d["good"])
        task = plans[d["plan"]].details
        process = task["process"]
        if process_names[task["item"], process] > 1:
            process = f'{task["sequence"]} {process} · {task["station"]}'
        day = date.fromisoformat(d["day"])
        if day == today:
            done_today[d["plan"]] += int(d["good"])
        monday = day - timedelta(days=day.weekday())
        for report, start in ((daily, day), (weekly, monday)):
            # Keep the plan ID in the grouping key only. Display names can collide.
            totals = report[(start, d["operator"], task["item"], process, d["plan"])]
            for i,k in enumerate(("good","bad","hours")):
                totals[i] += dec(d[k])
            # A single waste percentage cannot represent multiple units, batches or unlinked reports.
            parts = d.get("usage_rows", [])
            basis = (d["plan"], parts[0]["receipt"]) if len(parts) == 1 else row.pk
            if len(parts) > 1 or totals[5] not in (None, basis):
                totals[5] = "mixed"
            else:
                totals[5] = basis
                totals[3] += dec(d["used"])
                totals[4] += dec(d["waste"])
    def summarize(data):
        return [(*key[:-1], show(good), show(bad), show(hours), show(good/hours), percent(good, good+bad),
                 "分批核对" if basis == "mixed" else (percent(waste, used) if used else "暂不可算"))
                for key,(good,bad,hours,used,waste,basis) in sorted(data.items(), reverse=True)]
    by_item = defaultdict(list)
    booking = defaultdict(list)
    for key,row in plans.items():
        d = row.details
        by_item[d["item"]].append(row)
        row.proof_checks = getattr(items[d["item"]], "proof_checks", [])
        row.done = done[key]
        row.done_today = done_today[key]
        row.calendar = ShiftCalendar(d)
        row.left = int(items[d["item"]].details["qty"]) - row.done
        row.days = ceil(dec(row.left) / (dec(d["machines"]) * dec(d["rate"])))
    for item, stages in by_item.items():
        stages.sort(key=lambda r:int(r.details["sequence"]))
        issued_capacity = min((int(m.issued / dec(m.details["usage"])) for m in materials.values()
                               if m.details["item"] == item), default=0)
        for i, row in enumerate(stages):
            successor = stages[i+1] if i+1 < len(stages) else None
            row.handoff = successor.details if successor else None
            row.handoff_key = str(successor.pk) if successor else None
            prev = stages[i-1] if i else None
            capacity = int(row.details["machines"]) * dec(row.details["rate"])
            row.waiting = max(0, prev.done - row.done) if prev else None
            row.queue_days = ceil(row.waiting / capacity) if row.waiting else 0
            if row.queue_days > 1:
                alerts.append(f'{item} · {row.details["process"]} 有 {row.waiting} 件尚未合格，'
                              f'按现有产能约需 {row.queue_days} 个生产日，请先核对待返工和可支援工位')
            # Compare the day's good output before limiting the next batch by stock or upstream work.
            configured = row.details.get("day_target")
            by_capacity = configured in (None, "")
            target = ceil(capacity) if by_capacity else max(0, int(configured))
            before_start = row.details["start"] > today.isoformat()
            scheduled = not before_start and row.calendar.allows(today)
            row.target_today = min(row.left + row.done_today, target) if scheduled else 0
            gap = row.target_today - row.done_today
            if row.target_today:
                row.target_basis = "按工位日产量" if by_capacity else ""
                if row.details.get("quota_uplift") is not None:
                    row.target_basis = f'按白班产能上浮 {row.details["quota_uplift"]}%'
                if row.target_today < target:
                    row.target_basis = "按日初剩余量"
                if gap > 0:
                    row.progress_text = f"还差 {gap} 件"
                elif gap < 0:
                    row.progress_text = f"超出目标 {-gap} 件"
                else:
                    row.progress_text = "正好达标"
            row.next_count = max(0, gap)
            if not row.left:
                row.work_note = "已完成"
            elif before_start:
                row.work_note = "未到计划开工日"
            elif not scheduled:
                row.work_note = "今日未排班"
            elif not row.target_today:
                row.work_note = "请核对每日目标"
            elif not row.next_count:
                row.work_note = "今日目标已完成"
            else:
                limits = [(row.next_count, ""), (max(0, issued_capacity-row.done), "请核对领料")]
                if prev:
                    limits.append((row.waiting, "等待上道工序"))
                row.next_count, row.work_note = min(limits, key=lambda pair: pair[0])
        deadline = order.due
        for row in reversed(stages):
            row.latest = row.calendar.nth(deadline, row.days, -1) if row.days else None
            if row.days:
                deadline = row.latest - timedelta(days=1)
        start = today
        for row in stages:
            d = row.details
            if not row.days:
                continue
            start = max(start, date.fromisoformat(d["start"]),
                        max((date.fromisoformat(m.details['arrival']) for m in materials.values()
                             if m.details["item"] == item and m.shortage), default=today))
            row.begin = row.calendar.nth(start, 1)
            if row.begin == today and row.done_today:
                capacity = int(d["machines"]) * dec(d["rate"])
                if row.done_today >= capacity:
                    row.begin = row.calendar.nth(today + timedelta(days=1), 1)
                else:
                    row.days = ceil(dec(row.left + row.done_today) / capacity)
            row.finish = row.calendar.nth(row.begin, row.days)
            if row.finish > order.due:
                warning = f'{item} · {d["process"]} 预计 {row.finish}，影响整单交期'
                if row.begin == today and row.done_today and row.latest == today:
                    warning += (f"。最晚开工按完整生产日倒推。计划日产 {show(capacity)} 件，"
                                f"今日已报合格 {row.done_today} 件，尚有 {row.left} 件待做。")
                alerts.append(warning)
            for key in ("station", "operator"):
                station = (key, d[key].casefold())
                if any(share_shift(prior, row) for prior in booking[station]):
                    alerts.append(f'{d[key]} 同期有多道工序，请核对人手和设备')
                elif any(_both_suggested_today(prior, row) for prior in booking[station]):
                    alerts.append(f'{d[key]} 今日有多道工序建议开工，请核对人手和设备')
                booking[station].append(row)
            start = row.finish + timedelta(days=1)
    open_checks = [c for c in floor_checks(groups).values() if c["status"] in ("待整改", "待复查")]
    holds = {c["original"]["item"] for c in open_checks if c["original"].get("process_plan")}
    standards = standard_items(groups)
    last_process = recent([r for r in groups["floor_check"] if r.details.get("process_plan")], "item")
    packing = []
    pending_standard = set()
    for code,item in items.items():
        stages = by_item[code]
        reasons = []
        if not any(m.details['item'] == code for m in materials.values()):
            reasons.append("缺物料清单")
        if any(m.shortage for m in materials.values() if m.details["item"] == code):
            reasons.append("到货不足")
        if any(m.stock_hold for m in materials.values() if m.details["item"] == code):
            reasons.append("供应商退货与库存待核对")
        if not stages or any(r.left for r in stages):
            reasons.append("工序未完成")
        inspection_issues = []
        if code in holds:
            inspection_issues.append("过程抽检待整改或待复查")
        if code not in quality or quality[code].details["decision"] == "待返工":
            inspection_issues.append("待检或待返工")
        elif code in standards and (not quality[code].details.get("standard_check")
                                    or code in last_process and last_process[code].pk > quality[code].pk):
            inspection_issues.append("待标准出货抽检")
        elif order.carton_limit is not None or code in standards:
            limit = standard_limit(order.carton_limit) if code in standards else order.carton_limit
            # An updated packing declaration cannot replace a measured inspection.
            measured = dec(quality[code].details.get("measured_gross"))
            if not 0 < measured <= limit:
                issue = "抽检毛重超过现限重，请重新称重" if measured > 0 else "已设限重，请补测箱重"
                inspection_issues.append(issue)
                alerts.append(f"{code} {issue}，并在出货抽检中登记")
        reasons.extend(inspection_issues)
        if code in standards and inspection_issues:
            pending_standard.add(code)
        if code not in packs:
            reasons.append("未装箱")
        elif not carton_fits(order, packs[code].details,
                             int(item.details["qty"]) % int(item.details["per_box"]), code in standards):
            reasons.append("超过毛重上限")
            alerts.append(f"{code} 超过本单每箱毛重上限，请重新装箱")
        item.pending = "、".join(reasons)
        if item.pending:
            packing.append(f"{code} · {item.pending}")
    if len(items)>1 and packing:
        alerts.append("多款同出，" + "，".join(packing[:5]))
    ready = bool(items and contract and approved and full and not packing)
    shipment = last("ship").get("stage","未订舱")
    transport = last("transport")
    transit = current_transit(groups)
    alerts[:0] = transit_alerts(transit, today)
    alerts[:0] = transport_alerts(transport, shipment, timezone.now())
    released = bool(groups["release"])
    bank_review = review_state(order, groups["bank_review"])
    if bank_review["note"] and not released:
        alerts.insert(0, bank_review["note"])
    copy_issue = shipment == "已交提单副本" and not _valid_copy(groups["ship"], today)
    can_release = (not payment_issue and not copy_issue and not bank_review["hold"]
                   and release_ready(ready, shipment, balance, released))
    pending_cash = []
    if released:
        reviewed = groups["cash_review"][-1].pk if groups["cash_review"] else groups["release"][-1].pk
        pending_cash = [r for r in groups["payment"] if r.pk > reviewed
                        and r.details["direction"] in ("客户到账", "客户退款")]
        if pending_cash:
            alerts.insert(0, f"放单后账款有变化，请复核 {len(pending_cash)} 笔流水")
        if balance:
            alerts.append("放单后仍有收款差额，请核对合同金额和实际到账")
    if today >= order.due and shipment not in ("已出运","已交提单副本"):
        alerts.append("交货日期已到，请核对出运状态")
    if payment_issue:
        alerts.insert(0, payment_issue)
        phase = "合同待核对" if contract_issue else "流水待核对"
    elif released:
        phase="已登记放单"
    elif copy_issue:
        phase="提单副本待核对"
    elif shipment=="已交提单副本":
        from .trade_bl_release import pending_phase
        phase = "待复核收款风险" if bank_review["hold"] else (
            pending_phase(order, rows, groups) if can_release else "待核收款")
    elif shipment in ("已报关","已出运") or ready:
        phase=shipment if shipment!="未订舱" else "可安排出运"
    elif not items:
        phase="待录款式"
    elif not contract:
        phase="询价与洽谈"
    elif not approved:
        phase="待核对指令"
    elif not full:
        phase="待齐料"
    elif not plans:
        phase="待排产"
    elif any(p.left for p in plans.values()) or any(not by_item[k] for k in items):
        phase="生产中"
    else:
        phase="抽检与装箱"
    links = recent(groups["settle"], "transaction_ref")
    links = {key: row.details for key, row in links.items()}
    bills = obligations((r.details for r in groups["payable"]), (r.details for r in groups["stock"]), links)
    from .trade_payables import adjust_bills
    adjust_bills(bills, adjustments)
    for bill in bills.values():
        if bill.get("adjustment_hold"):
            alerts.append(f'{bill["label"]} · 应付调整待复核，暂停新增付款关联')
            continue
        if bill["advance_open"] and bill["advance_due"] <= today.isoformat():
            alerts.append(f'{bill["label"]} · 定金待核对 {show(bill["advance_open"])} 元')
        if bill["balance_open"] and bill["due"] and bill["due"] <= today:
            alerts.append(f'{bill["label"]} · 尾款待核对 {show(bill["balance_open"])} 元')
    if open_checks:
        overdue = sum(c["original"]["due"] < today.isoformat() for c in open_checks)
        alerts.insert(0, f"现场巡检有 {len(open_checks)} 项待处理，逾期 {overdue} 项，请到生产日报核对")
    resolved = {r.details["signal"]: r for r in groups.get("erp_resolve", ())}
    signals = [(r, resolved.get(r.pk)) for r in groups.get("erp_signal", ())]
    open_signals = sum(answer is None for _, answer in signals)
    if open_signals:
        alerts.insert(0, f"{open_signals} 条车间异常待处理，请查看生产日报")
    notices = list(dict.fromkeys(alerts))
    return dict(phase=phase, joint_limits=standards, pending_standard=pending_standard, rows=rows, items=items, materials=materials, plans=plans, packs=packs, approved=approved,
                claims=claims, complaints=cases,
                critical=critical, process_hints=process_hints, verified=verified, unchecked=unchecked,
                floor_signals=signals, open_signals=open_signals,
                proofs=proofs, proof_pending=proof_pending,
                purchases=purchases(materials), parcels=parcels, inspection_lots=lots, remnants=remnants,
                adjustments=adjustments,
                obligations=bills, links=links,
                disbursements={str(r.pk): r.details for r in groups["payment"]
                               if r.details["direction"] == "实际支出" and r.details.get("ref")},
                firm_costs=[r for r in groups["cost"] if r.details.get("source") == "供应商实报"],
                contract=contract, lead=lead, paid=paid, outflow=outflow, payment_issue=payment_issue,
                contract_issue=contract_issue, original_issue=original_issue, net=None if original_issue else paid-outflow,
                balance=balance, excess=None if payment_issue else max(-balance, 0), alerts=notices, daily=summarize(daily), weekly=summarize(weekly),
                difference_text="" if payment_issue else show(abs(balance)), copy_issue=copy_issue,
                copy_record=last("ship") if shipment == "已交提单副本" and not copy_issue else None,
                ready=ready, shipment=shipment, transport=transport, transit=transit, released=released,
                can_release=can_release, bank_review=bank_review, pending_cash=pending_cash,
                recheck_documents=recheck_documents, groups=groups)


def _unallocated_usage(s, stages, supplies, rows, returns, *, linked=False):
    """Reconcile the stock ledger separately from reports that have no material or unit key."""
    # Match check_return: successive operations can handle the same pieces.
    good = max(stage.done for stage in stages)
    basis = f"按各工序最高累计合格数 {good} 件核对定额" if good else "暂无合格件，定额待核对"
    if linked:
        yield f"按已核对的日报分批比较，同一成品在各物料行的件数不相加。{basis}。净领用不等于实耗。"
    else:
        yield (f"涉及多道工序或多种材料，未拆分用料，不合并比较。{basis}。"
               "净领用可能包含在制品和余料，不能据此认定损耗。各物料损耗率和报价差异待核对。")
    for material in supplies:
        code, unit = material["material"], material.get("unit") or "（单位待核对）"
        net = s["materials"][code].issued
        returned = returns[code]
        line = (f'{material.get("category") or "物料"} {code} · {material["name"]} · 领料 {show(net + returned)} {unit}，'
                f'退库 {show(returned)} {unit}，净领用 {show(net)} {unit}。')
        if good and material.get("unit") and dec(material.get("usage")) > 0:
            standard = good * dec(material["usage"])
            gap = net - standard
            difference = "净领与定额相同"
            if gap:
                difference = f'净领{"多" if gap > 0 else "少"} {show(abs(gap))} {unit}'
            line += f"定额 {show(standard)} {unit}，{difference}。"
        yield line

    # "used" and "waste" share a unit only inside one report. Never pool them across reports.
    if not rows:
        return
    yield "以下日报未核实物料、单位和批号，投入与报废按原记录逐笔列示。"
    for row in rows:
        d = row.details
        stage = s["plans"][d["plan"]].details
        passed = int(d["good"])
        used = dec(d["used"]) if d.get("used") not in (None, "") else None
        waste = dec(d["waste"]) if d.get("waste") not in (None, "") else None
        share = f" {percent(waste, used)}" if used and waste is not None else "待核对"
        used_text = show(used) if used is not None else "待核对"
        waste_text = show(waste) if waste is not None else "待核对"
        yield (f'日报 #{row.pk} · {d["day"]} · {stage["sequence"]} {stage["process"]} · '
               f'合格率 {percent(passed, passed + int(d["bad"]))} · '
               f'未分配投入 {used_text}，报废 {waste_text}，报废占投入{share}。')


def usage_comparison(s):
    """Compare against the last actual estimate before work began, by item only."""
    stages, supplies, reports = defaultdict(list), defaultdict(list), defaultdict(list)
    for plan in s["plans"].values():
        stages[plan.details["item"]].append(plan)
    for mat in s["materials"].values():
        supplies[mat.details["item"]].append(mat.details)
    for row in s["groups"]["report"]:
        reports[s["plans"][row.details["plan"]].details["item"]].append(row)
    offers = {str(r.pk): r.details for r in s["groups"]["offer"]}
    estimates = {}
    for row in s["groups"]["cost"]:
        item = row.details["item"]
        if reports.get(item) and row.details["source"] == "供应商实报" and row.pk < reports[item][0].pk:
            estimates[item] = row
    returns = defaultdict(Decimal)
    for step in s["groups"].get("stock", ()):
        if step.details["movement"] == "余料退库":
            returns[step.details["material"]] += dec(step.details["amount"])
    for item, rows in reports.items():
        if any(r.details.get("usage_checked") is True for r in rows):
            unknown = [r for r in rows if not r.details.get("usage_checked")]
            for line in _unallocated_usage(s, stages[item], supplies[item], unknown, returns, linked=True):
                yield item, line
            for line in batch_lines(s, rows, supplies[item], estimates.get(item), offers, s["items"][item]):
                yield item, line
            continue
        if len(stages[item]) != 1 or len(supplies[item]) != 1:
            for line in _unallocated_usage(s, stages[item], supplies[item], rows, returns):
                yield item, line
            continue
        estimate = estimates.get(item)
        if not estimate or estimate.pk < s["items"][item].pk:
            yield item, "缺少开工前同版款式的实报测算。"
            continue
        material = supplies[item][0]
        cost = estimate.details
        offer = offers.get(cost["offer"])
        if (not offer or offer["unit"] != material["unit"] or offer["vendor"] != material["vendor"]
                or dec(cost["usage"]) != dec(material["usage"])):
            yield item, "报价与备料的供应商、单位或每件用量不一致，待核对。"
            continue
        good = sum(int(r.details["good"]) for r in rows)
        if not good:
            yield item, "暂时没有合格件，无法计算每件用量。"
            continue
        base = good * dec(cost["usage"])
        allowed = base * dec(cost["loss"]) / 100
        actual = sum(dec(r.details["used"]) for r in rows)
        waste = sum(dec(r.details["waste"]) for r in rows)
        delta = actual - base - allowed
        unit = material["unit"]
        result = (f'{stages[item][0].details["process"]} · {material["name"]} · 对照测算 #{estimate.pk}。'
                  f'合格 {good} 件，标准用量 {show(base)} {unit}，报价另留 {show(allowed)} {unit}（{cost["loss"]}%）。'
                  f'实际投入 {show(actual)} {unit}，其中报废 {show(waste)} {unit}。')
        # The legacy single-operation, single-material comparison has a common unit.
        # Report an order share here without assigning a receipt or pooling daily lots.
        if actual and all(r.details.get(k) not in (None, "") for r in rows for k in ("used", "waste")):
            result += f"本款报废占投入 {percent(waste, actual)}（未分批）。"
        else:
            result += "本款报废占投入待核对。"
        if delta > 0:
            result += f"比预留后用量多 {show(delta)} {unit}，请查报废、返工或在制品。"
        elif actual < base:
            result += "低于标准用量，请核对余料、替代料或漏报。"
        else:
            result += "未超出预留用量。"
        yield item, result


def carton_fits(order, pack, tail, standard=False):
    limit = standard_limit(order.carton_limit) if standard else order.carton_limit
    return limit is None or (
        dec(pack["gross"]) <= limit and
        (not tail or 0 < dec(pack.get("tail_gross")) <= limit))


def check_carton_limit(order, pack, tail, standard=False):
    limit = standard_limit(order.carton_limit) if standard else order.carton_limit
    require(carton_fits(order, pack, tail, standard),
            f"超过本单每箱毛重上限 {show(limit or 0)} kg，请核对整箱和尾箱并重新装箱。")


def _free_on_day(s, data, amount):
    """Check a new issue or reservation without rewriting any receipt or WIP history."""
    from types import SimpleNamespace
    groups = s["groups"]
    returns = s.get("adjustments", {}).get("returns", {})
    if returns:
        # Only original receipt IDs and verified quantities are available here.
        # Reserve from that receipt day, never borrow a later lot. These outflows
        # are private to the daily free-stock calculation and are never persisted.
        stock = list(groups["stock"])
        for step in groups["stock"]:
            d = step.details
            if d["material"] == data["material"] and d["movement"] == "到货验收" and step.pk in returns:
                stock.append(SimpleNamespace(details=dict(material=d["material"], day=d.get("day"),
                                                         movement="生产领料", amount=returns[step.pk])))
        groups = dict(groups, stock=stock)
    return issue_covered(groups, dict(data, amount=amount))


def check_return(data, material, s):
    """A report's actual use is comparable only for a single material and operation."""
    item = material.details["item"]
    left = material.issued - data["amount"]
    stages = [r for r in s["plans"].values() if r.details["item"] == item]
    supplies = [m for m in s["materials"].values() if m.details["item"] == item]
    if len(stages) == len(supplies) == 1:
        uses = [(r.details.get("day"), dec(r.details["used"])) for r in s["groups"]["report"]
                if r.details["plan"] == str(stages[0].pk)]
        used = sum((amount for _, amount in uses), dec(0))
        available = max(dec(0), material.issued - used)
        require(left >= used, f'日报已投入 {show(used)} {material.details["unit"]}，最多可退 {show(available)}。请先核实领料和实耗。')
    else:
        uses = [(r.details.get("day"), dec(part["used"])) for r, part in attributed(s["groups"]["report"])
                if part["material"] == data["material"]]
        allocated = sum((amount for _, amount in uses), dec(0))
        require(left >= allocated, "退库后净领用少于日报已归属投入，请先核对本物料的领用与实耗。")
    require(return_covered(s["groups"]["stock"], data, uses),
            "请核对退库日期、数量和领料记录。从退库当天起，每天的累计领料都要够扣除退料和已核实的日报投入。")
    standard = max((r.done for r in stages), default=0) * dec(material.details["usage"])
    if left < standard:
        require(data.get("return_basis"), f"退库后净领用 {show(left)}，低于已完成件数对应定额 {show(standard)}。请核对并填写实耗差异依据。")
        data["result"] = f"退料后低于定额 {show(standard-left)} {material.details['unit']}，已附差异依据"
    else:
        data.pop("return_basis", None)


def report_usage_check(plan, data, s):
    """Check only comparable quantities. Successive stages handle the same pieces."""
    code = plan.details["item"]
    stages = [r for r in s["plans"].values() if r.details["item"] == code]
    supplies = [m for m in s["materials"].values() if m.details["item"] == code]
    completed = plan.done + data["good"]
    problems = []
    if completed > max(r.done for r in stages):
        if any(completed * dec(m.details["usage"]) > m.issued for m in supplies):
            problems.append("按累计合格件数计算，已有领料不足")
    # Keep the original cumulative checks for comparable single-material reports.
    if len(supplies) == len(stages) == 1:
        material = supplies[0]
        expected = data["good"] * dec(material.details["usage"])
        # Repaired pieces already had their initial input reported. Only new consumption is posted here.
        if data.get("report_kind") != "返工" and data["used"] - data["waste"] < expected:
            problems.append("本次投入扣除报废后，低于合格品标准用量")
        earlier = sum(dec(r.details["used"]) for r in s["groups"]["report"]
                      if r.details["plan"] == data["plan"])
        if earlier + data["used"] > material.issued:
            problems.append("累计投入超过实际领料")
    if not problems:
        data.pop("usage_reason", None)
        return
    message = "。".join(problems)
    if not data.get("usage_reason", "").strip():
        raise ValidationError({"usage_reason": message + "。请核对数量，确有差异请填写原因再保存。"})
    data["result"] = "耗料差异已说明 · " + message


def check_expense(data):
    if not any(data.get(k) not in ("", None) for k in
               ("expense_type", "container_no", "expense_budget", "expense_lines", "evidence")):
        return
    require(data["direction"] == "实际支出", "客户到账或退款不能填写费用拆分，请清空实际支出栏。")
    lines = []
    for index, line in enumerate(data.get("expense_lines", "").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        require(len(parts) == 2 and re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,6})?", parts[0])
                and dec(parts[0]) > 0, f"拆分第 {index} 行请填正数金额和用途，中间留空格。")
        lines.append(parts)
    notes = []
    if lines:
        total = sum(dec(amount) for amount, _ in lines)
        require(total == data["amount"], f"分项合计 {show(total)}，与流水金额不一致。")
        notes.append(f"分为 {len(lines)} 项，合计 {show(total)}")
    if data.get("expense_budget") is not None:
        diff = data["amount"] - data["expense_budget"]
        notes.append(("比预计多付 " if diff > 0 else "比预计少付 ") + show(abs(diff)) if diff else "与预计一致")
    data["result"] = "。".join(notes)


def posted_budget(data):
    """Invalid legacy estimates cannot be compared or erase an actual payment."""
    from .trade_forms import SECTIONS
    try:
        return SECTIONS["payment"][1]["expense_budget"].clean(data.get("expense_budget"))
    except ValidationError:
        return None


def expense_summary(payments):
    groups = {}
    for row in payments:
        d = row.details
        if d["direction"] != "实际支出":
            continue
        key = (d.get("container_no") or "未填柜号", d.get("expense_type") or "未分类")
        group = groups.setdefault(key, dict(container=key[0], category=key[1], total=dec(0),
                                             difference=dec(0), missing=0, count=0))
        group["total"] += dec(d["amount"])
        group["count"] += 1
        budget = posted_budget(d)
        if budget is None:
            group["missing"] += 1
            if d.get("expense_budget") not in (None, ""):
                group["invalid"] = True
        else:
            group["difference"] += dec(d["amount"]) - budget
    return list(groups.values())


def retail_range(data, currency):
    costs = ("price_tax", "retail_min", "retail_max", "channel_fee", "overseas", "domestic", "import_duty", "duty_base")
    detailed = any(data.get(k) not in (None, "") for k in costs)
    share = any(data.get(k) is not None for k in ("low", "high"))
    if not detailed and not share and data.get("retail") is None:
        return
    require(data["retail"] and data["source_price"], "反推需填写正数零售价、价格依据和采集日期。")
    if not detailed:
        require(data["low"] is not None and data["high"] is not None and data["low"] <= data["high"],
                "反推需填写零售价、合理的上下限和来源。")
        bounds = [data["retail"] * data[k] / 100 for k in ("low", "high")]
    else:
        require(not share, "按费用反推时，请留空采购占比，避免混用两种算法。")
        require(all(data[k] not in (None, "") for k in costs), "请补齐毛利、税费、运费和计税范围，没有的填 0。")
        require(data["retail_min"] <= data["retail_max"], "零售毛利率下限不能大于上限。")
        net = data["retail"] / (1 + data["price_tax"] / 100)
        included = data["overseas"] if data["duty_base"] == "landed" else dec(0)
        bounds = []
        for margin in (data["retail_max"], data["retail_min"]):
            budget = net * (100 - margin - data["channel_fee"]) / 100
            rest = budget - data["domestic"] - (data["overseas"] - included)
            price = rest / (1 + data["import_duty"] / 100) - included
            require(price > 0, "扣除费用后采购预算不足，请核对零售价、毛利和费用单位。")
            bounds.append(price)
        data["net_retail"] = _small_order_amount(net)
    data["result"] = "采购价假设区间 " + " 至 ".join(_small_order_amount(v) for v in bounds) + " " + currency


def validate(order, data, kind, s):
    g, items, materials, plans = s["groups"], s["items"], s["materials"], s["plans"]
    if kind in ("payment", "settle", "release", "cash_review"):
        issue = s.get("payment_issue")
        if kind in ("payment", "settle"):
            issue = s.get("original_issue", issue)
        require(not issue, "本单流水待核对，请联系负责人。")
    item = data.get("item")
    qty = int(items[item].details["qty"]) if item in items else 0
    # Document corrections append a proof only. They cannot change production, cargo or release.
    if kind not in {"lead","sample","parcel","payment","payable","settle","assign","release","transit","bank_review","cash_review",
                    "booking_info","invoice_info","customs_info","remnant","claim","lot_link","complaint"}:
        require(s["shipment"] not in ("已出运", "已交提单副本") or kind == "ship", "已出运，不能再改动这批货的生产记录。")
    if kind == "bank_review":
        save_review(data, s)
    elif kind == "precheck":
        from .trade_preflight import record
        record(data, items, g["precheck"])
    elif kind == "lead":
        if data["stage"] in ("暂停","拒绝联系"):
            data["next_date"] = None
        else:
            require(data["next_date"] and data["action"], "请选择下次跟进日期和下一步行动。")
        retail_range(data, order.currency)
    elif kind == "parcel":
        validate_parcel(data, s)
    elif kind == "sample":
        validate_sample(data, qty, s)
    elif kind == "proof":
        validate_proof(data, s)
    elif kind == "trial":
        from .trade_trial import record_trial
        record_trial(data,s)
    elif kind == "design":
        confirm_attributes(data)
        require(not g["stock"] and not g["plan"] and not g["pack"], "已经排产、收货或装箱，变更请另开修订单。")
        require(len(items)<500 or item in items, "本单最多 500 个款号。")
        validate_barcodes(data, items)
        if item in items:
            if items[item].details.get("critical_process") and not data.get("critical_process"):
                raise ValidationError("原款含必核工艺，改款请保留或更新核实要求。")
            require(data["request"] and data["spec"], "修改款式需要保留客户原话及工厂做法。")
        data["result"] = f'共 {ceil(data["qty"]/data["per_box"])} 箱，未满箱件数 {data["qty"]%data["per_box"]}'
    elif kind == "offer":
        require(not data.get("design_stars") or data.get("novelty"), "请在新样栏说明设计评分依据。")
        require(not data.get("response_stars") or data.get("reliability"), "请说明配合度评分依据。")
        data["design_id"] = items[item].pk
        exclusion = offer_block(data, order.due) or process_block(data, items[item])
        if exclusion:
            data["result"] = "仅留档 · " + exclusion
        else:
            billed = offer_billable(data)
            data["billed_quantity"] = format(billed, "f")
            data.update(compare_yard_price(data))
            if data["need"] < data["moq"] and data["extra"] is None:
                data["result"] = "低于起订量，待供应商确认补价"
            else:
                data["result"] = "本批参考价 " + _small_order_amount(billed*data["price"] + dec(data["extra"])) + " 元"
            if data["need"] < data["moq"]:
                gap = data["moq"] - data["need"]
                data["result"] += f'。差 {show(gap)} {data["unit"]} 达到起订量'
                if not data.get("billing_pack"):
                    data["result"] += f'，按原单价补足数量需多购 {_small_order_amount(gap * data["price"])} 元材料'
                if data["extra"] is not None:
                    data["result"] += (f'。按实际需求分摊，补价及其他费用为'
                                       f' {_small_order_amount(data["extra"] / data["need"])} 元/{data["unit"]}')
    elif kind == "labor":
        rate = 3600 * data["pieces"] / data["seconds"] * data["factor"]/100
        unit = data["wage"]/rate
        data.update(unit_cost=str(unit), result=f"每小时 {show(rate)} 件，每件 {show(unit)} 元")
        if data["actual"] is not None:
            data["result"] += f'，实际每件差 {show(data["actual"]-unit)} 元'
    elif kind == "cost":
        roll = bool(data.get("roll_basis"))
        reverse = data["source"] == "反推估价"
        require(bool(data.get("roll_reverse")) == (roll and reverse), "请明确整卷反推的价格依据。")
        picked = next((row for row in g["offer"] if str(row.pk)==data["offer"]), None)
        offer = picked.details if picked else None
        require(offer or (reverse and not data["offer"]), "正向测算请选择有效的供应商报价。")
        if offer:
            require(not picked.exclusion, picked.exclusion)
            require(offer["item"]==item, "报价和款号不符。")
            require(not data.get("reverse_unit") and data.get("reverse_extra") is None,
                    "已选择供应商报价，将采用原报价的单位和补价，请清空无实报时的两项。")
        if not reverse:
            require(data.get("target") is None, "要按目标售价反推，请选择反推估价。")
        require(order.currency!="CNY" or data["exchange"]==1, "人民币结算时汇率应为 1。")
        from .trade_make_buy import operation
        # Use the same process identity as timed comparisons. Keep unnamed list markers distinct.
        labor = {}
        for measurement in g["labor"]:
            if measurement.details["item"] == item:
                label = measurement.details["process"]
                labor[operation(label) or label] = measurement
        require(labor, "请先录入这款的工时测算。")
        use = (qty*data["usage"]*(1+data["loss"]/100)).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
        if offer:
            require(use==dec(offer["need"]), f"计入损耗后需要 {show(use)}，与询价量不符，请按实际用量重新询价。")
            if issue := minimum_issue(offer):
                raise ValidationError(issue)
            extra, unit = dec(offer.get("extra")), offer["unit"]
        else:
            unit, extra = data.get("reverse_unit"), data.get("reverse_extra")
            require(unit and extra is not None, "无实报反推时请填写采购单位和预计整批补价，无补价填 0。")
        billed = offer_billable(offer) if offer else use
        arrival = arrival_fees(offer)
        if arrival:
            require(data.get("arrival_costs"), f"供应商另列税运费共 {show(arrival)} 元，请展开到厂费用，选择带入或已含。")
        elif data.get("arrival_costs"):
            raise ValidationError("本次没有另列税运费，请将到厂费用改回「未另列」。")
        carried = arrival if data.get("arrival_costs") == "include" else dec(0)
        pieces = sum(dec(row.details["unit_cost"]) for row in labor.values())
        packing = sum(data[k] for k in ("tube","disc","bag","other"))
        overhead = 0 if roll else sum(data[k] for k in ("rent","freight","customs")) + extra + carried
        process_fees = cost_processes(data, items[item].details, qty, use, unit)
        fee_summary = "。工艺明细：" + data["fee_note"] if data.get("fee_note") else ""
        cartons = ceil(qty/int(items[item].details["per_box"])) * data["carton"]
        if roll and reverse:
            from .trade_roll_reverse import reverse_cost
            from .trade_roll_cost import labor_rows
            data.update(reverse_cost(data, order.currency, offer, items[item].details["per_box"],
                                     labor_rows(labor, data["roll_labor"]), qty, carried, process_fees, use))
            data["result"] += fee_summary
            return {k:str(v) if isinstance(v,Decimal) else v for k,v in data.items()}
        if reverse:
            target = data.get("target") or data.get("old")
            require(target and target > 0, "请填写反推目标售价或正数历史成交单价。")
            budget = target * data["exchange"] * qty * (1 - data["margin"] / 100)
            non_material = (pieces + packing) * qty + cartons + overhead + process_fees
            left = budget - non_material
            data.update(qty=qty, target=target, budget=budget, non_material=non_material, material_budget=left)
            if left <= 0:
                data["result"] = f"目标售价不足以覆盖材料，请复核费用或售价。材料可用金额 {show(left)} 元"
            else:
                from .trade_roll_reverse import checked_limit
                ceiling, checked, above = checked_limit(data, target, lambda bid:
                    (billed*bid + overhead + cartons + process_fees)/qty + pieces + packing)
                if above is not None:
                    data["next_quote"] = above
                if not ceiling:
                    data["result"] = "目标不足以支持最小正数原料单价，请复核费用或售价"
                else:
                    data.update(max_price=ceiling, checked_quote=checked)
                    data["result"] = (f"按 {show(target)} {order.currency}/件反推，采购上限 {ceiling:f} 元/{unit}"
                                      f"，正向复核 {checked:f} {order.currency}/件")
                    if above is None:
                        data["result"] += "，已达供应商单价录入上限"
                    if offer and dec(offer["price"]) > ceiling:
                        data["result"] += "，现有报价超出上限"
            data["result"] += f"。总成本上限 {show(budget)} 元，扣除非材料费用及补价 {show(non_material)} 元，含损耗需 {show(use)} {unit}。仅供询价。"
            if arrival:
                data["result"] += f"。本次另计税运费 {show(carried)} 元"
            data["result"] += fee_summary
            return {k:str(v) if isinstance(v,Decimal) else v for k,v in data.items()}
        if roll:
            from .trade_roll_cost import compute, labor_rows
            data.update(compute(data, offer, items[item].details["per_box"],
                                labor_rows(labor, data["roll_labor"]), qty, carried, process_fees))
            cost = dec(data["cost_cny"])
        else:
            cost = ((billed*dec(offer["price"])+overhead+cartons+process_fees)/qty + pieces + packing)
        fx = cost / data["exchange"]
        rounded_cost = fx.quantize(Decimal("0.00000001"),rounding=ROUND_CEILING)
        quote = quote_unit(rounded_cost, data["margin"])
        data.update(qty=qty, unit_cost=format(rounded_cost,"f"), cost_cny=format(cost, "f"),
                    result=f"每件成本 {show(cost)} 元，建议单价 {quote} {order.currency}")
        data["break_even"] = rounded_cost.quantize(Decimal("0.0001"), rounding=ROUND_CEILING)
        data["result"] += f'，保本单价 {data["break_even"]} {order.currency}'
        if roll:
            data["result"] = (f'{data["roll_trace"]["口径"]} · 每卷成本 {_small_order_amount(cost)} 元，'
                              f'建议单价 {quote} {order.currency}/卷，保本单价 {data["break_even"]} {order.currency}/卷。'
                              f'整柜杂费采用 {data["fob_selected"]} 元，申报与明细相差 {data["fob_gap"]} 元。')
        if arrival:
            data["result"] += f"。本次另计税运费 {show(carried)} 元"
        if use < dec(offer["moq"]):
            data["result"] += f"。低于起订量，补价及其他费用分摊每件 {_small_order_amount(extra / qty)} 元"
        if not roll:
            data["breakdown"] = {
                "材料": _small_order_amount(billed * dec(offer["price"]) / qty),
                "人工": show(pieces + data["other"]),
                "包装": show(packing - data["other"] + ceil(qty / int(items[item].details["per_box"])) * data["carton"] / qty),
                "补价、分摊与运输": show(overhead / qty),
            }
        if fee_summary:
            if not roll:
                data["breakdown"]["工艺加价"] = show(process_fees / qty)
            data["result"] += fee_summary
        if data["old"] is not None:
            data["result"] += f'，比上次每件差 {show(quote-data["old"])}'
            if data["old"] < fx:
                data["result"] += f'。按历史价成交，本批预计亏损 {show((fx-data["old"])*qty)} {order.currency}'
            elif data["old"] < quote:
                data["result"] += "。历史价可保本，低于目标报价"
    elif kind == "contract":
        require(not s["contract"],"本单已有合同，不能重复登记。")
        if s["unchecked"]:
            raise ValidationError("签约前请先按本版特殊工艺核厂并按供应商实报核价：" + "、".join(s["unchecked"]))
        if s["verified"]:
            data["process_basis"] = s["verified"]
        from .supplier_checks import confirm_quantity
        confirm_quantity(order, s, data)
        require(data["deposit"]<=data["amount"] and (not data["deposit"] or data["deposit_date"] and data["deposit_date"]<=data["balance_date"]), "核对定金、定金到期日和尾款到期日。")
    elif kind == "material":
        require(not g["stock"] and not g["plan"],"已收料或排产，不能替换物料清单。")
        key = data["material"]
        require(key not in materials or materials[key].details['item']==item, "跨款物料请使用不同批号。")
        if data["spare"]:
            require(data.get("spare_pricing") in ("free", "paid"), "请按合同选择备品计费方式，免费或按采购单价计费。")
        else:
            data["spare_pricing"] = ""
        need, billable = material_quantities(qty, data)
        unit = data["unit"]
        total = billable * data["unit_price"]
        data.update(billable=format(billable, "f"), reference_total=format(total, "f"),
                    result=f"应到 {need.normalize():f} {unit}，计费 {billable.normalize():f} {unit}，参考总价 {show(total)} 元")
    elif kind == "review":
        if data["decision"] == "核对通过" and s["proof_pending"]:
            raise ValidationError("请先确认本版产前样：" + "、".join(s["proof_pending"]))
        if data["decision"] == "核对通过" and s["critical"]:
            if s["unchecked"]:
                raise ValidationError("请联系负责人先核对当前款式的承接工厂和价格：" + "、".join(s["unchecked"]))
            data["process_costs"] = {key: basis["cost"] for key, basis in s["verified"].items()}
        require(not data.get("placed") or data["placed"] <= min(timezone.localdate(), order.due),
                "下单日期不能晚于今天或交期。")
        if data.get("start_box"):
            boxes = sum(ceil(int(r.details["qty"])/int(r.details["per_box"])) for r in items.values())
            require(data["start_box"] + boxes - 1 <= 99999999, "顺延后的箱号超过可登记范围，请核对首箱编号。")
        require(items and all(any(m.details["item"]==code for m in materials.values()) for code in items), "请给每一款补齐物料后再核对。")
        require(not g["stock"] and not g["plan"],"已经安排生产或收货，核对结论已锁定。")
    elif kind == "remnant":
        mat = materials[data["material"]]
        existing = s["remnants"].get((data["material"], data["tag"].casefold()))
        extra = data["remaining"] - (dec(existing.details["remaining"]) if existing else 0)
        if extra > 0:
            require(not getattr(mat, "stock_hold", False), "供应商退货待核对，暂不可新增余料。")
            if getattr(mat, "supplier_returned", 0):
                require(_free_on_day(s, data, extra), "扣除供应商退货后，盘点当日或之后的可用库存不足。")
        count_lot(data, s)
    elif kind == "claim":
        validate_claim(data, s)
    elif kind == "lot_link":
        validate_link(data, s)
    elif kind == "complaint":
        validate_complaint(data, s, order.currency)
    elif kind == "stock":
        require(s["approved"], "请先核对通过生产指令。")
        mat = materials[data["material"]]
        if data["movement"] != "余料退库":
            data.pop("return_basis", None)
        inspect_receipt(data, s)
        if data["movement"]=="到货验收":
            require(data["bad"]<=data["amount"],"不合格数量不能大于到货数。")
            acceptance_basis(data, s)
        elif data["movement"] != "整批退回":
            require(not data["bad"],"仅到货验收填写不合格数。")
            if data["movement"] == "生产领料":
                require(not getattr(mat, "stock_hold", False), "供应商退货待核对，暂不可领料。")
            limit = mat.free if data["movement"]=="生产领料" else mat.issued
            require(data["amount"]<=limit, f"超过可用数量 {show(limit)}。")
            if data["movement"] == "余料退库":
                check_return(data, mat, s)
            elif data["movement"] == "生产领料" and (
                    getattr(mat, "supplier_returned", 0) or data["day"] < timezone.localdate()):
                require(_free_on_day(s, data, data["amount"]), "请核对领料日期和数量。从领料当天起，每天都要有足够的可用库存。")
    elif kind == "plan":
        ShiftCalendar(data)
        if data.get("quota_uplift") is not None:
            require(not data.get("day_target"), "每日目标和上浮比例不能同时填写。")
            daily = data["machines"] * data["rate"]
            target = int(daily * (100 + data["quota_uplift"]) / 100)
            require(1 <= target <= 99999999, "上浮后整件数须在 1 至 99999999 之间。")
            data["day_target"] = target
        else:
            data.pop("quota_uplift", None)
        pieces, cycles = data.get("batch_pieces"), data.get("daily_cycles")
        if pieces or cycles:
            require(pieces and cycles and pieces * cycles == data["rate"],
                    "请同时填写每次合格件数和白班次数，乘积须等于单工位日产量。")
        else:
            data.pop("batch_pieces", None)
            data.pop("daily_cycles", None)
        require(s["approved"], "请先完成指令核对。")
        require(len(plans)<160, "本单工序过多，请分单。")
        require(not g['report'], "已有日报，工序顺序已锁定。")
        require(not any(r.details["item"]==item and int(r.details["sequence"])==data["sequence"] for r in plans.values()),"同一款的工序顺序不能重复。")
        require(not any(r.details["item"]==item and r.details["process"]==data["process"] and r.details["station"]==data["station"] for r in plans.values()),"这项工序已经安排在该工位，请先核对已排的工作。")
        require(data["machines"]*data["rate"]*3650>=qty and 2000<=data["start"].year<=2100, "排期跨度过大，请检查产能和日期。")
    elif kind == "report":
        plan=plans[data["plan"]]
        code=plan.details["item"]
        require(data["good"]+data["bad"]>0 and data["waste"]<=data["used"], "请核对产量和材料损耗。")
        require(data["good"]<=plan.left, "超过该工序剩余数量。")
        require(all(m.issued>0 for m in materials.values() if m.details["item"]==code), "本款还有物料未领用。")
        require(all(r.done>=plan.done+data['good'] for r in plans.values() if r.details["item"]==code
                    and int(r.details["sequence"])<int(plan.details["sequence"])), "超过前一道工序已完成数量。")
        link_repair(data, s)
        record_usage(plan, data, s)
        report_usage_check(plan, data, s)
    elif kind == "quality":
        require(any(r.details["item"]==item for r in plans.values()) and not any(r.left for r in plans.values() if r.details["item"]==item),"请先完成该款工序。")
        require(data["defects"]<=data["checked"]<=qty and (not data["defects"] or data["decision"]=="待返工"), "请核对抽检数量，有不合格件时先登记待返工。")
        if data["decision"] != "待返工":
            require(not any(c["original"].get("process_plan") and c["original"]["item"] == item
                            and c["status"] in ("待整改", "待复查") for c in floor_checks(g).values()),
                    "过程抽检待整改或待复查，请先完成现场复查。")
        outgoing_inspection(data, s, order.carton_limit)
    elif kind == "pack":
        tail = qty % int(items[item].details["per_box"])
        boxes = ceil(qty/int(items[item].details["per_box"]))
        require(data["gross"]>=data["net"],"毛重不能小于净重。")
        require(not tail or (data["tail_gross"] and data["tail_net"] and data["tail_gross"]>=data["tail_net"]),"非整箱需要核实尾箱净重和毛重。")
        check_carton_limit(order, data, tail, item in standard_items(g))
        require(item not in s.get("pending_standard", ()), "请先完成本款标准出货抽检。")
        end = data["first"]+boxes-1
        for key,r in s["packs"].items():
            require(key==item or end<int(r.details["first"]) or data["first"]>int(r.details["end"]),"箱号已被其他款使用。")
        volume = data["length"]*data["width"]*data["height"]/1000000
        data.update(end=end, boxes=boxes, cbm=volume*boxes)
        data["mark_rows"] = carton_marks(items[item].details, data)
        for k in ("net","gross"):
            data["sum_"+k] = data[k]*(boxes-int(bool(tail))) + (data["tail_"+k] if tail else 0)
        data["result"] = (f'箱号 {data["first"]}–{end}，{boxes} 箱，{show(volume*boxes)} m³，'
                          f'净重 {show(data["sum_net"])} kg，毛重 {show(data["sum_gross"])} kg')
        if data["volume"]:
            data["result"]+=f'，按体积估算每柜最多 {int(data["volume"]/volume)} 箱'
    elif kind == "transit":
        update_transit(data, s)
    elif kind == "freight":
        freight_quote(data)
    elif kind == "customs_info":
        data["design_ids"] = [items[code].pk for code in data["styles"]]
        data["result"] = f'{data["goods_code"]} · {len(data["styles"])} 款'
    elif kind == "invoice_info":
        from .trade_dispatch import invoice_total
        require(items and s["contract"], "请先登记合同和款式。")
        require(g["booking_info"], "请先在订舱资料中填写收发货人和成交条件。")
        require(data["issued"] <= timezone.localdate(), "开票日不能晚于今天。")
        require(not (data["extra"] or data["deduction"]) or data["breakdown"], "请说明另列费用或折扣。")
        require(not s.get("contract_issue"), "合同总额待核对，暂不能确认成交价。")
        total = invoice_total(s, data)
        require(total == dec(s["contract"]["amount"]),
                f'核得 {show(total)} {order.currency}，与合同总额 {s["contract"]["amount"]} 不符，请核对各款成交价和费用。')
        data.update(booking_id=g["booking_info"][-1].pk, result=f'{data["invoice_no"]} · {show(total)} {order.currency}')
    elif kind == "booking_info":
        require(data["load_port"].casefold() != data["unload_port"].casefold(), "请核对装货港和卸货港，两个港口相同。")
        data["result"] = f'{data["load_port"]} → {data["unload_port"]} · {data["equipment"]}'
    elif kind == "transport":
        validate_transport(data, s)
    elif kind == "ship":
        require(not s.get("pending_standard"), "请先完成各款标准出货抽检。")
        standards = standard_items(g)
        for key, pack in s["packs"].items():
            design = items[key].details
            check_carton_limit(order, pack.details, int(design["qty"]) % int(design["per_box"]), key in standards)
        steps=["未订舱","已订舱","已报关","已出运","已交提单副本"]
        require(steps.index(data["stage"])==steps.index(s["shipment"])+1,"按订舱、报关、出运、交提单副本的顺序记录。")
        require(data["stage"] not in steps[2:] or s["ready"],"请先完成合同、各款备料、生产、质检和装箱。")
        require(not g["ship"] or data["day"].isoformat()>=g["ship"][-1].details["day"],"进度日期不能早于上一步。")
        if data["stage"] == "已出运":
            # Only actual pre-sailing handoffs on the latest revision constrain the departure day.
            for key, label in (("gate_in", "实际进仓"), ("weighed", "实际过磅")):
                value = s["transport"].get(key)
                if not value:
                    continue
                try:
                    when = datetime.fromisoformat(value)
                    observed = timezone.localdate(when) if timezone.is_aware(when) else when.date()
                except (TypeError, ValueError, OverflowError):
                    raise ValidationError(f"请先核对交仓与截期中的{label}时间。") from None
                require(data["day"] >= observed, f"出运日不能早于{label}日（{observed}），请核对交仓与截期。")
    elif kind == "payable":
        record_terms(data, s)
    elif kind == "settle":
        record_match(data, s, order.currency)
    elif kind == "payment":
        require(s["contract"] or (s["obligations"] and data["direction"] == "实际支出"), "请先登记合同。")
        check_expense(data)
        require(not any(str(r.details.get("ref") or "").casefold()==data["ref"].casefold() for r in g["payment"]), "该流水号已登记。")
        if data["direction"]=="客户退款":
            require(data["amount"]<=s["paid"], "退款超过累计实收。")
            on_day = data["day"].isoformat()
            ledger = defaultdict(Decimal)
            for row in g["payment"]:
                entry = row.details
                if entry["direction"] != "实际支出":
                    ledger[entry["day"]] += dec(entry["amount"]) * (1 if entry["direction"] == "客户到账" else -1)
            ledger[on_day] -= data["amount"]
            available = Decimal(0)
            for when in sorted(ledger):
                available += ledger[when]
                if when >= on_day:
                    require(available >= 0, f"退款后 {when} 的累计实收会小于零，请核对到账日、退款日和金额。")
    elif kind == "cash_review":
        require(s["released"] and s["pending_cash"], "没有待复核的放单后收款流水。")
        require(data["received_total"] == s["paid"], "银行实收净额与登记结果不符，请核对各笔流水后再确认。")
        data.update(payments=[r.pk for r in s["pending_cash"]], balance=s["balance"],
                    result=f'核对 {len(s["pending_cash"])} 笔 · 累计实收 {show(s["paid"])} {order.currency}')
    elif kind == "release":
        require(not s["bank_review"]["hold"], "收款风险复核中，暂停放单。")
        require(s["can_release"],"出运资料、抽检或收款尚未核清，或已登记放单。")
        copy = g["ship"][-1].details
        data.update(copy_ref=copy["ref"], copy_day=copy["day"], paid_at_release=s["paid"],
                    result=f'放单时实收 {show(s["paid"])} {order.currency} · 副本 {copy["ref"]} · {copy["day"]}')
    if 'day' in data:
        require(data["day"]<=timezone.localdate(),"实际发生日期不能晚于今天。")
    return {k:str(v) if isinstance(v,(Decimal,date)) else v for k,v in data.items()}

def assigned_machine(plan):
    """A station or a reusable code cannot identify an individual machine."""
    saved = plan.details.get("machine_snapshot")
    key = saved.get("id") if isinstance(saved, dict) else None
    return key if type(key) is int and key > 0 else None


def schedule_collisions(order, snapshot, *, observe=None):
    from .models import MachineOutage, TradeOrder
    others = (TradeOrder.objects.filter(owner=order.owner,steps__kind="plan")
              .exclude(pk=order.pk).exclude(steps__kind="release").distinct().prefetch_related("steps"))
    alerts = set()
    assigned = {assigned_machine(p) for p in snapshot["plans"].values() if p.left}
    assigned.discard(None)
    if (assigned and not snapshot["released"] and snapshot["shipment"] not in ("已出运", "已交提单副本")
            and MachineOutage.objects.filter(machine__owner_id=order.owner_id, machine_id__in=assigned,
                                             resumed=None).exists()):
        alerts.add("指定设备停机中，请核对未完工序和交期，原排期未改。")
    for other in others.iterator(chunk_size=25):
        other_state = state(other)
        if observe:
            observe(other_state)
        for stage in other_state["plans"].values():
            if not stage.left:
                continue
            for current in snapshot["plans"].values():
                if not current.left:
                    continue
                today = _both_suggested_today(stage, current)
                if not today and (stage.begin > current.finish or stage.finish < current.begin):
                    continue
                # Keep the original station warning. A moved unit can also conflict across stations.
                machine = assigned_machine(current)
                if (machine and machine == assigned_machine(stage)
                        and current.details["station"].casefold() != stage.details["station"].casefold()
                        and other_state["shipment"] not in ("已出运", "已交提单副本")):
                    if share_shift(stage, current):
                        alerts.add(f'指定设备 与 {other.number} 排期重叠，请核实可用产能')
                    elif today:
                        alerts.add(f'指定设备 与 {other.number} 今日建议任务重叠，请核实可用产能')
                for key in ("station", "operator"):
                    name = current.details[key]
                    if stage.details[key].casefold() != name.casefold():
                        continue
                    if share_shift(stage, current):
                        alerts.add(f'{name} 与 {other.number} 排期重叠，请核实可用产能')
                    elif today:
                        alerts.add(f'{name} 与 {other.number} 今日建议任务重叠，请核实可用产能')
    return sorted(alerts)
