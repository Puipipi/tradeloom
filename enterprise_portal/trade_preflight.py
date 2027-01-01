"""Owner's export review notes, tied to the actual revisions of the styles."""
import re

from django.core.exceptions import ValidationError


FINISHES = (
    ("铁丝边", r"铁丝|金属丝|钢丝边|(?<![a-z])wired?[\s‐‑–—-]*edge(?:d|s)?(?![a-z])"),
    ("亮片或闪粉", r"亮片|金葱|闪光?粉|glitter|sequin"),
    ("油墨、印花或烫金", r"油墨|印花|丝印|数码印|满版印|定位印|烫金|(?<![a-z])(?:inks?|inkjet|(?:screen|silk)?print(?:ed|ing|s)?|foil(?:ed|ing)?)(?![a-z])"),
    ("植绒或贴合", r"植绒|贴合|裱合|粘合|胶水|flock|adhesive"),
)
WOOD = re.compile(r"实木|木托|木箱|木质?包装|垫木|木垫|胶合板|人造板|夹板|"
                  r"plywood|dunnage|(?<![a-z])(?:osb|mdf|(?:wood(?:en)?|timber)[\s-]*(?:packaging|pallets?|crates?|box(?:es)?))(?![a-z])", re.I)
TOPICS = {"composition_note": "材质与化学品", "packing_note": "包装责任",
          "origin_note": "原产地与清关单证", "pallet_note": "木质包装"}


def description(row):
    return " ".join(str(row.details.get(k) or "") for k in (
        "name", "spec", "width", "request", "print_note", "options", "fabric", "finishes",
        "critical_process", "paper"))


def finish_hints(items):
    for code, row in items.items():
        words = description(row)
        yield code, [label for label, pattern in FINISHES if re.search(pattern, words, re.I)]


def region_warning(last):
    """Flag conflicting clues, never set an import region from a market or company name."""
    selected = last.get("region")
    if selected not in {"欧盟", "北爱尔兰", "英国大不列颠"}:
        return ""
    text = last.get("destination", "")
    found = set()
    # Consume Northern Ireland first so it cannot also match Ireland.
    for region, pattern in (
        ("北爱尔兰", r"北爱尔兰|贝尔法斯特|(?<![a-z])(?:northern[\s-]+ireland|belfast)(?![a-z])"),
        ("英国大不列颠", r"大不列颠|英格兰|苏格兰|威尔士|伦敦|(?<![a-z])(?:great britain|gb|england|scotland|wales|london)(?![a-z])"),
        ("欧盟", r"欧盟|德国|法国|爱尔兰|(?<![a-z])(?:eu|european union|germany|france|ireland)(?![a-z])"),
    ):
        text, count = re.subn(pattern, " ", text, flags=re.I)
        if count:
            found.add(region)
    uk = re.search(r"英国|联合王国|(?<![a-z])(?:u\.?k\.?|united kingdom)(?![a-z])", text, re.I)
    if found and (found != {selected} or (uk and "欧盟" in found)):
        return "核对地区与目的地可能不一致，请向进口方核实实际进口地，再核对材质依据。"
    if not found and uk:
        return "目的地只写了英国，请区分大不列颠与北爱尔兰，再核对材质依据。"
    return ""


def record(data, items, prior):
    if not items:
        raise ValidationError("请先登记本单款式，再按实际材质核对。")
    if data["wood"] == "待确认" and data["pallet_note"]:
        raise ValidationError("登记木包装依据前，请先确认是否使用木托盘、木箱或垫木。")
    if prior:
        old = prior[-1].details
        changed = any(data[k] != old[k] for k in ("region", "destination", "wood"))
        reused = any(data[k] and data[k] == old[k] for k in TOPICS)
        if changed and reused and not data["same_basis"]:
            raise ValidationError("目的地或木包装已变，请重填说明，或核实后勾选沿用。")
    missing = [label for field, label in TOPICS.items() if not data[field]]
    data.update(designs=sorted(r.pk for r in items.values()), missing=missing,
                result="待补依据 · " + "、".join(missing) if missing else "四类说明已填，仍需人工复核")


def review(snapshot):
    items = snapshot["items"]
    records = snapshot["groups"]["precheck"]
    last = records[-1].details if records else {}
    current = bool(last and last["designs"] == sorted(r.pk for r in items.values()))
    seed = {field: last[field] for field in ("region", "destination") if field in last}
    if current:
        seed.update({k: last[k] for k in (*TOPICS, "wood")})
    return dict(hints=list(finish_hints(items)), latest=last, current=current,
                wood_codes=[code for code, row in items.items() if WOOD.search(description(row))],
                region_warning=region_warning(last),
                updated=records[-1].created if records else None, previous=records[:-1][::-1], seed=seed)
