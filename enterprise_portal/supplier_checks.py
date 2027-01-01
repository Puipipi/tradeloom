"""Conservative exclusions. Unknown free text is never proof of feasibility."""
import re
from decimal import Decimal, DecimalException, localcontext
from django.core.exceptions import ValidationError
from django.utils import timezone


def lead_days(data):
    if data.get("lead") is not None:
        return int(data["lead"])
    match = re.fullmatch(r"\s*(\d{1,6})\s*(?:天|日|days?)\s*", data.get("lead_time", ""), re.I)
    return int(match[1]) if match else None


def quantity_review(order, snapshot):
    """Check actual demand against supplier units, never against the number of finished rolls."""
    from .trade_price_trial import checked_cost_basis
    from .trade_quote import linked_source

    items = snapshot["items"]
    if not items:
        return []
    groups = snapshot["groups"]
    linked = linked_source(order) if getattr(order, "quote_revision_id", None) else None
    reduced = (linked and linked["quote"]["quote_unit"] in ("pc", "件")
               and sum(int(row.details["qty"]) for row in items.values()) < Decimal(linked["tier"]["quantity"]))
    offers = {str(r.pk): r for r in groups["offer"]}
    revisions, high, short, changed, costs = {}, {}, set(), {}, {}
    for row in groups["design"]:
        d = row.details
        revisions[row.pk] = int(d["qty"])
    for row in offers.values():
        d = row.details
        code = d["item"]
        high[code] = max(high.get(code, 0), revisions.get(d.get("design_id"), 0))
        if code in items and d.get("design_id") == items[code].pk:
            try:
                if Decimal(str(d.get("need"))) < Decimal(str(d.get("moq"))):
                    short.add(code)
            except DecimalException:
                short.add(code)
    for kind in ("labor", "offer"):
        for row in groups[kind]:
            code = row.details["item"]
            changed[code] = max(changed.get(code, 0), row.pk)
    for row in groups["cost"]:
        if row.details.get("source") == "供应商实报":
            costs[row.details["item"]] = row
    result = []
    for code, design in items.items():
        qty = int(design.details["qty"])
        reduction = high.get(code, 0) > qty
        if not (reduced or reduction or code in short):
            continue
        reason = (f"原询价对应 {high[code]} 件，现为 {qty} 件" if reduction else
                  "本单件数低于关联报价档" if reduced else "询价量低于起订量")
        line = dict(item=code, qty=qty, design=design.pk, reason=reason, issue="")
        cost = costs.get(code)
        offer = offers.get(str(cost.details.get("offer"))) if cost else None
        if not (offer and cost.pk > max(design.pk, changed.get(code, 0))
                and offer.details.get("design_id") == design.pk):
            line["issue"] = "请按当前数量重新询价，核实补价和交期，再按供应商实报重算。"
        elif offer.exclusion:
            line["issue"] = offer.exclusion
        else:
            data = offer.details
            try:
                with localcontext() as context:
                    context.prec = 64
                    basis, _, _ = checked_cost_basis(cost.details, data, design, currency=order.currency)
                    # An unused alternative may have a higher minimum than the chosen supplier.
                    if not reduced and not reduction and Decimal(data["need"]) >= Decimal(data["moq"]):
                        continue
                    line.update(offer=offer.pk, cost=cost.pk, unit=data["unit"], need=data["need"],
                                moq=data["moq"], extra=data.get("extra"), lead=data.get("lead"),
                                subtotal=format(basis["unit_cost"] * qty, "f"))
                    if data.get("delivery_status") != "possible":
                        line["issue"] = "请向供应商确认可以按期交货，登记最新回复并重算。"
            except (ValidationError, DecimalException, TypeError, KeyError, ValueError):
                line["issue"] = "原报价的用量、费用或计价依据不完整，请重新核价。"
        result.append(line)
    return result


def confirm_quantity(order, snapshot, data):
    rows = quantity_review(order, snapshot)
    if not rows:
        data.pop("loss_confirm", None)
        data.pop("quantity_note", None)
        return
    for row in rows:
        if row["issue"]:
            raise ValidationError(f'签约前核对减量或小单。{row["item"]}，{row["issue"]}')
    if not data.get("quantity_note"):
        raise ValidationError("请填写减量或小单的补价、交期与利润复核依据。")
    data["quantity_basis"] = rows
    difference = Decimal(0)
    if len(rows) == len(snapshot["items"]):
        with localcontext() as ctx:
            ctx.prec = 64
            difference = data["amount"] - sum(Decimal(row["subtotal"]) for row in rows)
        if difference < 0 and not data.get("loss_confirm"):
            raise ValidationError(f"合同金额低于测算成本 {abs(difference):f} {order.currency}。请调整金额或明确确认差额。")
        data["quantity_difference"] = format(difference, "f")
    if difference >= 0:
        data.pop("loss_confirm", None)


def process_requirements(items):
    """Explicitly flagged work requires evidence. Keywords invite human review only."""
    critical, suggestions = {}, {}
    for code, design in items.items():
        d = design.details
        if d.get("critical_process"):
            critical[code] = d["critical_process"]
            continue
        text = " ".join(d.get(k) or "" for k in ("name", "spec", "options", "request", "print_note"))
        hits = [term for term in ("植绒", "提花", "定位印", "加硬底布", "不掉亮片") if term in text]
        if hits:
            suggestions[code] = "、".join(hits)
    return critical, suggestions


def process_block(offer, design):
    if not design.details.get("critical_process"):
        return ""
    if offer.get("design_id") != design.pk:
        return "请对当前版款式重新核实工艺和价格。"
    missing = []
    if not offer.get("capability"):
        missing.append("实际承接工厂及试做凭据")
    if offer.get("sample_status") != "passed":
        missing.append("合格样品")
    if offer.get("delivery_status") != "possible":
        missing.append("可按期交货的结论")
    if offer["tax"] == "待确认":
        missing.append("税运口径")
    return "特殊工艺待核实 · " + "、".join(missing) if missing else ""


def process_costs(critical, groups):
    """A newer design, estimate basis or supplier reply needs a new costing."""
    if not critical:
        return {}
    offers = {str(r.pk): r for r in groups["offer"]}
    changed = {}
    for kind in ("design", "labor", "offer"):
        for row in groups[kind]:
            code = row.details["item"]
            changed[code] = max(changed.get(code, 0), row.pk)
    checked = {}
    for cost in groups["cost"]:
        d = cost.details
        code = d["item"]
        if code not in critical or d.get("source") != "供应商实报" or cost.pk <= changed[code]:
            continue
        row = offers.get(str(d.get("offer")))
        if row and not row.exclusion and row.details["item"] == code:
            offer = row.details
            checked[code] = dict(process=critical[code], design=offer["design_id"], vendor=offer["vendor"],
                                 capability=offer["capability"], offer=row.pk, cost=cost.pk)
    return checked


def offer_block(data, due=None):
    text = "；".join(data.get(k) or "" for k in (
        "source", "lead_time", "sample_terms", "reliability", "novelty", "reference", "quality"))
    compact = re.sub(r"\s+", "", text)
    if (data.get("sample_status") == "failed" or
            re.search(r"(?:打样|试样|样品|样板|样衣|小样|确认样|验样|送样|样).{0,6}(?:未通过|没通过|不通过|不合格|失败|被拒|不达标)", compact)
            or re.search(r"\bsample\s+(?:failed|rejected|not approved)\b", text, re.I)):
        return "样品未通过，请复样并登记新回复。"
    if (data.get("delivery_status") == "impossible" or
            re.search(r"赶不上|来不及交|无法按(?:时|期)|不能按(?:时|期)|交期不符|无法交货|无法满足.{0,5}(?:交期|船期)", compact)
            or re.search(r"\bcannot meet (?:the )?(?:deadline|delivery date)\b", text, re.I)):
        return "无法按期交货，请重新确认交期。"
    days = lead_days(data)
    if due and days is not None and days > (due - timezone.localdate()).days:
        return "交货天数超过本单剩余时间，请重新询价。"
    if data.get("valid_until") and data["valid_until"] < timezone.localdate().isoformat():
        return "供应商回复已过期，请重新询价。"
    return ""
