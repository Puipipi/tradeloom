"""Conservative exclusions. Unknown free text is never proof of feasibility."""
import re
from django.utils import timezone


def lead_days(data):
    if data.get("lead") is not None:
        return int(data["lead"])
    match = re.fullmatch(r"\s*(\d{1,6})\s*(?:天|日|days?)\s*", data.get("lead_time", ""), re.I)
    return int(match[1]) if match else None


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
