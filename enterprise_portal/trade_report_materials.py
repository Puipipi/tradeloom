"""Explicit, first-use quantities on append-only reports. Never infer the source of an issue."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext
import re

from django.core.exceptions import ValidationError

from .trade_inspection import accepted_quantity, credited_quantity


def _check(condition, message):
    if not condition:
        raise ValidationError("用料归属：" + message)


def _inputs(data):
    code, unit, lot = (data.pop(key, "") for key in ("usage_material", "usage_unit", "usage_lot"))
    other = data.pop("usage_other", "")
    checked = data.pop("usage_confirm", False)
    if not (code or unit or lot or other or checked):
        return
    _check(code and unit and lot and checked, "请填齐物料编号、库存单位和验收批号并确认，或将本栏全部留空。")
    yield code, unit, lot, data["used"], data["waste"]
    seen = {code}
    for n, line in enumerate(other.splitlines(), 1):
        if not line.strip():
            continue
        fields = [v.strip() for v in line.split("|")]
        msg = f"请核对其他物料第 {n} 行，每种物料限一行，投入和报废须为非负数量，报废不能超过投入。"
        _check(len(fields) == 5 and all(fields), msg)
        code, unit, lot, used, waste = fields
        _check(code not in seen and all(re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", v)
                                        for v in (used, waste)) and Decimal(waste) <= Decimal(used), msg)
        seen.add(code)
        yield code, unit, lot, Decimal(used), Decimal(waste)


def attributed(rows):
    """Only entries confirmed through the report form carry this structure."""
    for row in rows:
        if row.details.get("usage_checked") is True:
            for part in row.details.get("usage_rows", []):
                yield row, part


def _covered(timeline, *, since=None):
    balance = Decimal(0)
    for day in sorted(timeline):
        balance += timeline[day]
        if balance < 0 and (since is None or day >= since):
            return False
    return True


def issue_covered(groups, data):
    """A backdated issue must leave free stock nonnegative on every affected day."""
    by_day = defaultdict(Decimal)
    code = data["material"]
    credited_lots = set()
    for row in groups["stock"]:
        d = row.details
        if d["material"] != code:
            continue
        if not d.get("day"):
            return False
        movement = d["movement"]
        if movement == "到货验收":
            by_day[d["day"]] += credited_quantity(d, credited_lots)
        elif movement in ("余料转入", "余料退库"):
            by_day[d["day"]] += Decimal(d["amount"])
        elif movement == "生产领料":
            by_day[d["day"]] -= Decimal(d["amount"])
    # Recounts replace the previous reservation. A transfer also removes physical stock.
    reserved = defaultdict(Decimal)
    for row in groups["remnant"]:
        d = row.details
        if d["material"] != code:
            continue
        if not d.get("day"):
            return False
        tag = d["tag"].casefold()
        remaining = Decimal(d["remaining"])
        by_day[d["day"]] += reserved[tag] - remaining - Decimal(d.get("sent") or 0)
        reserved[tag] = remaining
    day = data["day"].isoformat()
    by_day[day] -= data["amount"]
    return _covered(by_day, since=day)


def return_covered(stock, data, uses):
    """The proposed return changes balances on its own day and all later days."""
    by_day = defaultdict(Decimal)
    for row in stock:
        d = row.details
        if d["material"] != data["material"] or d["movement"] not in ("生产领料", "余料退库"):
            continue
        if not d.get("day"):
            return False
        by_day[d["day"]] += Decimal(d["amount"]) * (1 if d["movement"] == "生产领料" else -1)
    for when, amount in uses:
        if not when:
            return False
        by_day[when] -= amount
    # An older, explained variance may have been cleared by a later issue.
    # Carry the net balance forward without re-rejecting the historical exception.
    day = data["day"].isoformat()
    by_day[day] -= data["amount"]
    return _covered(by_day, since=day)


def _within_issues(stock, reports, code, receipt, day, used):
    """Necessary stock bounds, without assigning any issue to a guessed receipt."""
    by_day = defaultdict(Decimal)
    claims = [(int(p["receipt"]), r.details["day"], Decimal(p["used"]))
              for r, p in attributed(reports) if p["material"] == code]
    claims.append((receipt.pk, day, used))
    # Preserve per-receipt issue windows, but share the physical lot's ceiling.
    lot = receipt.details["lot"].casefold()
    lot_receipts = set()
    for _, when, amount in claims:
        by_day[when] -= amount
    arrivals, issues = {}, []
    for row in stock:
        d = row.details
        if d["material"] != code:
            continue
        if d["movement"] in ("生产领料", "余料退库") and not d.get("day"):
            return False
        if d["movement"] == "生产领料":
            by_day[d["day"]] += Decimal(d["amount"])
            issues.append((row.pk, d["day"], Decimal(d["amount"])))
        elif d["movement"] == "到货验收" and d.get("day"):
            arrivals[row.pk] = d["day"]
            if (d.get("lot") or "").casefold() == lot:
                lot_receipts.add(row.pk)
        elif d["movement"] == "余料退库":
            by_day[d["day"]] -= Decimal(d["amount"])
    if sum(amount for pk, _, amount in claims if pk in lot_receipts) > accepted_quantity(receipt.details):
        return False
    if not _covered(by_day) or any(pk not in arrivals for pk, _, _ in claims):
        return False
    if not any(pk > receipt.pk and receipt.details["day"] <= when <= day for pk, when, _ in issues):
        return False
    # For each receipt window containing this claim, compare all lots that could
    # only draw on that window. An issue after a report cannot cover it.
    for start in {pk for pk, _, _ in claims if pk <= receipt.pk}:
        first = min(arrivals[start], receipt.details["day"])
        window = defaultdict(Decimal)
        for pk, when, amount in issues:
            if pk > start and when >= first:
                window[when] += amount
        for pk, when, amount in claims:
            if pk >= start and arrivals[pk] >= first:
                window[when] -= amount
        if not _covered(window):
            return False
    return True


def record_usage(plan, data, snapshot):
    inputs = list(_inputs(data))
    if not inputs:
        return
    facts = []
    stock = snapshot["groups"]["stock"]
    reports = snapshot["groups"]["report"]
    day = data["day"].isoformat()
    for code, unit, lot, used, waste in inputs:
        material = snapshot["materials"].get(code)
        mismatch = "请核对本款物料、库存单位和已验收批号，领料须在验收后且不晚于生产日期。"
        _check(material and material.details["item"] == plan.details["item"] and material.details["unit"] == unit,
               mismatch)
        # An issue has no lot ID. Require the operator's confirmation and check both ceilings.
        receipt = next((row for row in reversed(stock) if row.details["material"] == code
                        and (row.details.get("lot") or "").casefold() == lot.casefold()), None)
        _check(receipt and receipt.details["movement"] == "到货验收" and receipt.details["lot"] == lot
               and receipt.details.get("day") and receipt.details["day"] <= day, mismatch)
        _check(accepted_quantity(receipt.details) > 0, mismatch)
        _check(_within_issues(stock, reports, code, receipt, day, used),
               "累计投入超过批次合格量或已领数量，请核实批号、退库和重复报工。")
        facts.append(dict(material=code, unit=unit, lot=lot, receipt=str(receipt.pk), used=str(used), waste=str(waste)))
    data.update(usage_rows=facts, usage_checked=True)


def repair_index(rows):
    repairs = defaultdict(list)
    for row in rows:
        if row.details.get("report_kind") == "返工":
            repairs[row.details["first_report"]].append(row)
    return repairs


def recovery_rows(snapshot, reporter=None):
    reports = snapshot["groups"]["report"]
    repairs = repair_index(reports)
    for row in reversed(reports):
        d = row.details
        if d.get("report_kind") != "首报" or (reporter is not None and row.actor_id != reporter.pk):
            continue
        plan = snapshot["plans"][d["plan"]].details
        good, bad = int(d["good"]), int(d["bad"])
        total = good + bad
        linked = repairs[str(row.pk)]
        recovered = sum(int(r.details["good"]) for r in linked)
        yield dict(first=row, plan=plan, total=total, remaining=bad - recovered,
                   recovered=recovered, repairs=linked, passed=good + recovered,
                   initial_rate=f"{Decimal(100) * good / total:.1f}%",
                   cumulative_rate=f"{Decimal(100) * (good + recovered) / total:.1f}%")


def first_options(snapshot, reporter):
    for result in recovery_rows(snapshot, reporter):
        plan, first = result["plan"], result["first"]
        if result["remaining"]:
            yield (str(first.pk), f'#{first.pk} · {plan["item"]} · {plan["process"]} / {plan["station"]}'
                   f' · {first.details["day"]} · 未转合格 {result["remaining"]} 件')


def link_repair(data, snapshot):
    key = data.get("first_report")
    if data.get("report_kind") != "返工":
        _check(not key, "只有返工可指定首报。")
        data.pop("first_report", None)
        if not data.get("report_kind"):
            data.pop("report_kind", None)
        return
    origin = next((r for r in recovery_rows(snapshot) if str(r["first"].pk) == key), None)
    _check(origin and origin["first"].details["plan"] == data["plan"], "请选择本工序的原首报。")
    latest = max(r.details["day"] for r in [origin["first"], *origin["repairs"]])
    _check(data["day"].isoformat() >= latest, "返工日期不能早于首报或上次返工。")
    _check(data["good"] + data["bad"] <= origin["remaining"],
           f'本次返工件数超过该首报未转合格的 {origin["remaining"]} 件。')


def _amount(value):
    return format(value.normalize(), "f") if value else "0"


def _variance(label, delta, basis, unit):
    if not delta:
        return f"{label}与{basis}相同"
    return f"{label}{'高' if delta > 0 else '低'}于{basis} {_amount(abs(delta))} {unit}"


def _quote_material(estimate, offers, supplies, design):
    if not estimate or estimate.pk <= design.pk:
        return None
    cost = estimate.details
    offer = offers.get(cost.get("offer"))
    if (not offer or offer.get("item") != cost["item"] or not offer.get("vendor")
            or not offer.get("unit") or not cost.get("usage") or cost.get("loss") in ("", None)):
        return None
    try:
        usage, loss = Decimal(cost["usage"]), Decimal(cost["loss"])
        if not usage.is_finite() or not loss.is_finite() or usage <= 0 or loss < 0:
            return None
        matches = [d["material"] for d in supplies if d.get("vendor") == offer["vendor"]
                   and d.get("unit") == offer["unit"] and d.get("usage") and Decimal(d["usage"]) == usage]
    except (InvalidOperation, TypeError):
        return None
    return matches[0] if len(matches) == 1 else None


def batch_lines(snapshot, rows, supplies, estimate, offers, design):
    """Separate quantities per operation, confirmed receipt and unit, never price a pooled average."""
    grouped = defaultdict(list)
    operations = defaultdict(set)
    for row, part in attributed(rows):
        plan = row.details["plan"]
        code = part["material"]
        operations[code].add(plan)
        grouped[plan, code, part["unit"], part["lot"], part["receipt"]].append((row, part))
    match = _quote_material(estimate, offers, supplies, design)
    repairs = repair_index(rows)
    materials = {d["material"]: d for d in supplies}
    for (plan, code, unit, lot, receipt), entries in grouped.items():
        process = snapshot["plans"][plan].details
        # Consumption follows its own receipt. Recovered output belongs only to the
        # original cohort, including a repair with no additional material at all.
        originals = [r for r, _ in entries if r.details.get("report_kind") != "返工"]
        firsts = [r for r in originals if r.details.get("report_kind") == "首报"]
        links = [r for first in firsts for r in repairs[str(first.pk)]]
        recovered = sum(int(r.details["good"]) for r in links)
        initial_good = sum(int(r.details["good"]) for r in firsts)
        total = initial_good + sum(int(r.details["bad"]) for r in firsts)
        good = sum(int(r.details["good"]) for r in originals) + recovered
        attempts = sum(int(r.details["good"]) for r, _ in entries)
        bad = sum(int(r.details["bad"]) for r, _ in entries)
        used = sum(Decimal(part["used"]) for _, part in entries)
        waste = sum(Decimal(part["waste"]) for _, part in entries)
        rate = f" {100 * waste / used:.1f}%" if used else "待核对"
        yield_rate = f"{Decimal(100) * attempts / (attempts + bad):.1f}%" if attempts + bad else "待核对"
        sources = "、".join(f"#{row.pk}" for row, _ in entries[:5]) + (" 等" if len(entries) > 5 else "")
        summary = (f'{process["sequence"]} {process["process"]} · {code} · 批号 {lot}（验收 #{receipt}） · '
                   f'日报 {sources}，合格 {attempts} 件，合格率 {yield_rate} · '
                   f'投入 {_amount(used)} {unit}，报废 {_amount(waste)} {unit}，报废占投入{rate}。')
        material = materials.get(code, {})
        if material:
            summary += f'{material.get("category", "")} · {material.get("name", code)}。'
        if total:
            summary += (f"明确首报 {total} 件，首次合格率 {Decimal(100)*initial_good/total:.1f}%，"
                        f"返工合格 {recovered} 件，累计合格率 {Decimal(100)*(initial_good+recovered)/total:.1f}%。")
        if links or len(originals) != len(entries):
            summary += f"按原批归属合格 {good} 件；返工新增耗料按实报批号另计。"
        if len(operations[code]) > 1:
            yield summary + "同物料跨工序，未拆分报价预留，不重复套用。"
            continue
        if code != match:
            summary += "报价依据待核对，未找到唯一同口径物料。"
        if not good or not used:
            yield summary + "合格件或投入为零，暂不比较报价预留。"
            continue
        if material.get("unit") != unit or not material.get("usage"):
            yield summary
            continue
        with localcontext() as ctx:
            ctx.prec = 64
            usage = Decimal(material["usage"])
            if not usage.is_finite() or usage <= 0:
                yield summary + "标准用量待核对。"
                continue
            standard = good * usage
            loss = Decimal(estimate.details["loss"]) if code == match else None
            if loss is not None:
                allowance = standard * loss / 100
                summary += (f"测算 #{estimate.pk} · 每件 {_amount(usage)} {unit}，"
                            f"标准 {_amount(standard)} {unit}，报价预留 {_amount(allowance)} {unit}（标准的 {_amount(loss)}%）。"
                            f"报废占标准 {100 * waste / standard:.1f}%，"
                            + _variance("报废", waste - allowance, "预留", unit) + "；"
                            + _variance("投入", used - standard - allowance, "标准加预留", unit) + "。")
                if waste > allowance:
                    summary += "高损耗 · 超报价预留。"
            if loss != 3:
                reference = standard * Decimal("0.03")
                summary += (f"按备料定额 {_amount(standard)} {unit} 的 3% 参考线 {_amount(reference)} {unit}（仅试算，非报价）。"
                            + _variance("报废", waste - reference, "参考线", unit) + "。")
                if waste > reference:
                    summary += "高损耗 · 超参考线。"
        yield summary
