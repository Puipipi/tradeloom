"""Supplier terms and acceptance dates for one internal order."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
from .trade_inspection import credited_quantity

from django.core.exceptions import ValidationError


def _held(holds, key):
    return holds == "*" or "*" in holds or key in holds


def adjust_bills(bills, adjustments):
    """Apply verified reductions to a native projection, never to the source terms or links."""
    reductions = adjustments.get("ap", {})
    holds = adjustments.get("ap_hold", set())
    zero = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 64
        for key, bill in bills.items():
            held = _held(holds, key)
            reduction = reductions.get(key, zero)
            if "total" not in bill:
                if held or key in reductions:
                    bill["adjustment_hold"] = True
                    if "cleared" in bill:
                        bill["cleared"] = False
                continue
            previous = bill["total"]
            gross = bill.setdefault("gross_total", previous)
            if (not isinstance(reduction, Decimal) or not reduction.is_finite()
                    or reduction < 0 or reduction > gross):
                held = True
            if held:
                reduction = zero
            if not reduction and not held and "adjustment_hold" not in bill:
                continue
            # Recompute from original facts even when projecting the same bill again.
            total = gross - reduction
            paid = bill.get("paid")
            if paid is None and "open" in bill:
                paid = previous - bill["open"] + bill.get("adjustment_excess", zero)
            advance = bill.get("advance")
            if advance is None and "remaining" in bill:
                advance = previous - bill["remaining"]
            verified = bill.get("verified_paid")
            excess = max(zero, (paid or zero) - total)
            held = held or excess > 0 or (verified is not None and verified > total)
            bill.update(total=total, adjustment=reduction, adjustment_hold=held, adjustment_excess=excess)
            if "open" in bill:
                bill["open"] = max(zero, total - paid)
            if "remaining" in bill:
                bill["remaining"] = max(zero, total - advance)
            if "balance_open" in bill:
                if paid is not None and advance is not None:
                    bill["balance_open"] = max(zero, total - max(advance, paid))
                else:
                    bill["balance_open"] = max(zero, bill["balance_open"] + total - previous)
            if "advance_open" in bill and advance is not None and paid is not None:
                bill["advance_open"] = max(zero, min(advance, total) - paid)
            if "cleared" in bill:
                bill["cleared"] = not held and paid == verified == total
    return bills


def purchases(materials):
    grouped = {}
    for code, row in materials.items():
        d = row.details
        if not d.get("vendor") or not d.get("purchase"):
            continue
        key = d["vendor"], d["purchase"]
        group = grouped.setdefault(key, dict(label=" · ".join(key), vendor=key[0], purchase=key[1],
                                             lines={}, reference=Decimal(0)))
        group["lines"][code] = format(row.required, "f")
        group["reference"] += row.billable * Decimal(str(d.get("unit_price", 0)))
        group["id"] = str(row.pk)
    return {value["id"]: value for value in grouped.values()}


def record_terms(data, snapshot):
    group = snapshot["purchases"][data["purchase_group"]]
    if not snapshot["approved"]:
        raise ValidationError("请先核对通过本单的生产指令。")
    if data["advance"] > data["total_cny"]:
        raise ValidationError("采购定金不能大于约定总额。")
    old = snapshot["obligations"].get((group["vendor"], group["purchase"]))
    if old and data["total_cny"] < old["paid"]:
        raise ValidationError("新总额低于已核对的付款，请先核对流水。")
    if data["advance"] and not data.get("advance_due"):
        raise ValidationError("请填写采购定金到期日。")
    if not data["advance"]:
        data["advance_due"] = None
    data.update(vendor=group["vendor"], purchase=group["purchase"], lines=group["lines"],
                result=group["label"] + " · 已登记采购账期")


def split_bills(bills):
    """Only unpaid POs that can be matched together in this order."""
    unpaid = [b for b in bills if not b.get("adjustment_hold") and b["open"] > 0]
    counts = Counter(b["vendor"] for b in unpaid)
    return {"share_" + str(b["id"]): b for b in unpaid if counts[b["vendor"]] > 1}


def _matchable_bills(snapshot):
    """Reject stale projections if the current review differs from the bill used for matching."""
    review = snapshot.get("adjustments")
    for key, bill in snapshot["obligations"].items():
        if bill.get("adjustment_hold"):
            continue
        if review is not None and (_held(review.get("ap_hold", set()), key)
                                   or review.get("ap", {}).get(key, 0) != bill.get("adjustment", 0)):
            continue
        yield bill


def record_match(data, snapshot, currency):
    payment = snapshot["disbursements"][data["transaction_ref"]]
    previous = snapshot["links"].get(data["transaction_ref"])
    shares = {}
    for key in list(data):
        if key.startswith("share_"):
            amount = data.pop(key)
            if amount is not None:
                shares[key] = amount
    if shares and data["target_bill"] != "split":
        raise ValidationError("已填分配金额，请选择分到多张采购单，或先清空分配金额。")
    if data["target_bill"] == "undo":
        if not previous or previous["target_bill"] == "undo":
            raise ValidationError("这笔流水尚未关联，无需撤回。")
        data.update(vendor=previous["vendor"], purchase=previous["purchase"], amount_cny=None,
                    result=f'已撤回 {payment["ref"]} 与 {previous["label"]} 的关联，原流水保留。')
        return
    if previous and previous["target_bill"] != "undo":
        raise ValidationError("这笔支出已经核对过，请先撤回原关联。")
    if currency == "CNY":
        # Match valid_payment and order totals for historical JSON numbers.
        actual = Decimal(str(payment["amount"]))
        if data.get("amount_cny") is not None and data["amount_cny"] != actual:
            raise ValidationError("人民币订单直接采用原流水金额，请勿改写。")
        data["amount_cny"] = actual
    elif not data.get("amount_cny"):
        raise ValidationError("外币订单请填写凭证上的实际人民币金额，并注明折算依据。")
    bills = _matchable_bills(snapshot)
    if data["target_bill"] == "split":
        options = split_bills(bills)
        if len(shares) < 2 or not shares.keys() <= options.keys():
            raise ValidationError("请在同一供应商的至少两张待付采购单上填写金额。")
        vendors = {options[k]["vendor"] for k in shares}
        if len(vendors) != 1:
            raise ValidationError("一笔付款只能分给同一供应商的采购单。")
        if sum(shares.values()) != data["amount_cny"]:
            raise ValidationError(f'分配合计必须等于这笔支出的人民币金额 {data["amount_cny"]} 元。')
        allocations = []
        labels = []
        for key, amount in shares.items():
            bill = options[key]
            if not 0 < amount <= bill["open"]:
                raise ValidationError(f'{bill["label"]} 的分配金额须大于 0 且不超过待付的 {bill["open"]} 元。')
            allocations.append(dict(vendor=bill["vendor"], purchase=bill["purchase"], amount_cny=str(amount)))
            labels.append(f'{bill["purchase"]} {amount} 元')
        vendor = vendors.pop()
        label = vendor + " · " + "、".join(labels)
        data.update(vendor=vendor, purchase="", allocations=allocations, label=label,
                    result=f'流水 {payment["ref"]} 已分配至 {label}，合计 {data["amount_cny"]} 元。')
        return
    bill = next((b for b in bills if b["id"] == data["target_bill"]), None)
    if bill is None:
        raise ValidationError("采购单或应付调整待复核，请刷新后重新核对。")
    if not 0 < data["amount_cny"] <= bill["open"]:
        raise ValidationError("本笔超过该采购单待付金额，请核对流水和采购单。")
    data.update(vendor=bill["vendor"], purchase=bill["purchase"], label=bill["label"],
                result=f'流水 {payment["ref"]} 已核对至 {bill["label"]}，计 {data["amount_cny"]} 元。')


def acceptance_basis(data, snapshot):
    # After the first stock record no material/quantity changes are permitted.
    # Keep the approved quantities per PO once, even if its terms predate edits.
    code = data["material"]
    material = snapshot["materials"][code].details
    if not material.get("vendor") or not material.get("purchase"):
        return
    vendor, ref = material["vendor"], material["purchase"]
    data.update(accepted_vendor=vendor, accepted_purchase=ref)
    if not any(r.details.get("accepted_vendor") == vendor and r.details.get("accepted_purchase") == ref
               for r in snapshot["groups"]["stock"]):
        group = next(g for g in snapshot["purchases"].values() if code in g["lines"])
        data["accepted_lines"] = group["lines"]


def obligations(terms, stock, links):
    latest = {(d["vendor"], d["purchase"]): d for d in terms}
    if not latest:
        return {}
    payments = defaultdict(Decimal)
    for d in links.values():
        if d["target_bill"] != "undo":
            for part in d["allocations"] if d["target_bill"] == "split" else [d]:
                payments[(part["vendor"], part["purchase"])] += Decimal(part["amount_cny"])
    arrivals = defaultdict(list)
    approved_lines = {}
    for entry in stock:
        if entry["movement"] != "到货验收":
            continue
        key = None
        if "accepted_vendor" in entry or "accepted_purchase" in entry:
            key = entry.get("accepted_vendor"), entry.get("accepted_purchase")
            if not all(key):
                continue
            # A held first batch still records the approved quantities for the whole PO.
            if entry.get("accepted_lines"):
                approved_lines.setdefault(key, entry["accepted_lines"])
        arrivals[entry.get("material")].append((key, entry))
    # Old unlinked receipts can support only one unambiguous purchase line.
    candidates = Counter(code for key, d in latest.items() for code in approved_lines.get(key, d["lines"]))
    result = {}
    for (vendor, ref), d in latest.items():
        completed = []
        key = (vendor, ref)
        lines = approved_lines.get(key, d["lines"])
        for code, need in lines.items():
            remaining = Decimal(need)
            # Select the same positive lot credit as stock in record order.
            # Only then sort by day. A backdated repeat cannot replace that credit.
            receipts, counted = [], set()
            for source, entry in arrivals[code]:
                if source != key and not (source is None and candidates[code] == 1):
                    continue
                amount = credited_quantity(entry, counted)
                if amount <= 0:
                    continue
                try:
                    when = date.fromisoformat(entry.get("day") or "")
                except (TypeError, ValueError):
                    continue
                receipts.append((when, amount))
            for when, amount in sorted(receipts, key=lambda row: row[0]):
                remaining -= amount
                if remaining <= 0:
                    completed.append(when)
                    break
        full = max(completed) if completed and len(completed) == len(lines) else None
        total = Decimal(d["total_cny"])
        advance = Decimal(d["advance"])
        paid = payments[(vendor, ref)]
        result[(vendor, ref)] = dict(id=d["purchase_group"], vendor=vendor, purchase=ref,
                                     label=f"{vendor} · {ref}", total=total, advance=advance,
                                     changed=lines != d["lines"],
                                     paid=paid, open=total-paid, advance_open=max(advance-paid, 0),
                                     balance_open=total-max(advance, paid),
                                     advance_due=d.get("advance_due"), full=full, remaining=total-advance,
                                     due=full+timedelta(days=int(d["credit_days"])) if full else None)
    return result
