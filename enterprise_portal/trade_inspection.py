"""Quality records remain separate for each style and material batch."""
from decimal import Decimal, ROUND_CEILING

from django.core.exceptions import ValidationError
from .trade_packing import BARCODES, barcode


CHECKS = {
    "match_sample": "与确认样、色号一致",
    "joints": "接头数量符合约定",
    "wire": "铁丝边完好，无爆边",
    "clean_surface": "表面无脏污",
    "length_ok": "长度足码",
    "disc_ok": "圆片粘贴端正",
    "tape_ok": "美纹胶纸牢固",
    "marks_ok": "箱唛与客户要求一致",
}
CHECK_FIELDS = (*CHECKS, "scan_code", "scan_carton_code", "measured_gross")
_PASSED = ("验收通过", "复检通过")
_LOT_FIELDS = ("lot", "lot_units", "draw_pct", "drawn", "failed", "allowed_bad", "inspection_rule")


def _has_plan(entry):
    return any(entry.get(k) not in (None, "") for k in _LOT_FIELDS)


def _disposition(entry):
    if entry.get("movement") == "整批退回":
        return "已退回"
    status = entry.get("inspection")
    if status in _PASSED or status == "已退回":
        return status
    # A tagged receipt needs a decision. Preserve legacy count-only receipts.
    return "待复检" if status or _has_plan(entry) else None


def accepted_quantity(entry):
    if _disposition(entry) in ("待复检", "已退回"):
        return Decimal(0)
    return Decimal(str(entry["amount"])) - Decimal(str(entry["bad"]))


def credited_quantity(entry, credited_lots):
    """Count a positive receipt once per order, material and tagged lot."""
    amount = accepted_quantity(entry)
    lot = entry.get("lot")
    if not lot or amount <= 0:
        return amount
    key = entry["material"], lot.casefold()
    if key in credited_lots:
        return Decimal(0)
    credited_lots.add(key)
    return amount


def inspection_lots(stock):
    return {(r.details["material"], r.details["lot"].casefold()): dict(r.details, inspection=_disposition(r.details))
            for r in stock if r.details.get("lot")}


def inspect_receipt(data, snapshot):
    """A sample unit (roll or box) need not be the stock unit (metres or kg)."""
    receipt = data["movement"] == "到货验收"
    material = data["material"]
    lots = snapshot["inspection_lots"]
    if data["movement"] == "整批退回":
        previous = lots.get((material, data["lot"].casefold()))
        if not previous or previous["inspection"] != "待复检":
            raise ValidationError("只能退回本物料待复检且尚未入库的整批，请填写原批号。")
        if not previous.get("day") or not previous.get("amount"):
            raise ValidationError("原批缺少抽检日期或实点数量，请先核对退回依据。")
        if data["day"].isoformat() < previous["day"] or data["amount"] != Decimal(previous["amount"]):
            raise ValidationError("退回日期不能早于上次抽检，退回数量须等于该批实点数量。")
        if data["bad"] or any(data[k] not in (None, "") for k in _LOT_FIELDS[1:]):
            raise ValidationError("退回时请将不合格数量填 0，抽检栏只填原批号。")
        data.update(inspection="已退回", result=f'{previous["lot"]} · 整批已退回，未计入库存')
        return
    if not _has_plan(data):
        if receipt and any(k[0] == material for k in lots):
            raise ValidationError("该物料已按批抽检，请继续填写批号和抽检信息。")
        return
    if not receipt:
        raise ValidationError("只有到货验收可填抽检批次，领料与退库请留空。")
    if any(data.get(k) in (None, "") for k in _LOT_FIELDS):
        raise ValidationError("请补齐批号、批量、抽检比例、实抽、发现问题、允许数和检验依据。")
    units, drawn = data["lot_units"], data["drawn"]
    needed = int((units * data["draw_pct"] / 100).to_integral_value(rounding=ROUND_CEILING))
    if not needed <= drawn <= units:
        raise ValidationError(f"按本批约定至少抽 {needed} 个，实抽不能超过 {units} 个。")
    if data["failed"] > drawn or data["allowed_bad"] > drawn:
        raise ValidationError("有问题的个数和约定允许数不能超过实抽数。")
    prior = lots.get((material, data["lot"].casefold()))
    if prior:
        if prior["inspection"] != "待复检":
            raise ValidationError("该批已处理，不能重复验收。新批请换批号。")
        basis = ("amount", "lot_units", "draw_pct", "allowed_bad")
        if not prior.get("day") or any(prior.get(k) in (None, "") for k in basis):
            raise ValidationError("原批抽检依据不完整，请先核对原始记录，不可直接复检入库。")
        if data["day"].isoformat() < prior["day"]:
            raise ValidationError("复检日期不能早于上次检查。")
        if any(Decimal(str(prior[k])) != data[k] for k in basis):
            raise ValidationError("同批复检请保持原实点数量、抽检单位总数、比例和允许数。")
    held = data["failed"] > data["allowed_bad"]
    if not held and data["failed"] and not data["bad"]:
        raise ValidationError("抽检发现问题，请按库存单位填写实际不合格数量，不可直接全部入库。")
    status = "待复检" if held else "复检通过" if prior else "验收通过"
    data.update(inspection=status, required_draw=needed)
    unit = snapshot["materials"][material].details["unit"]
    data["result"] = (f'{data["lot"]} · {status} · 至少抽 {needed} 个，实抽 {drawn} 个，'
                      f'合格入库 {accepted_quantity(data):f} {unit}')


def standard_items(groups):
    """One joint allowance per style, shared between in-process and outgoing checks."""
    limits = {}
    for group, flag in (("quality", "standard_check"), ("floor_check", "process_plan")):
        for row in groups.get(group, []):
            if row.details.get(flag):
                limits.setdefault(row.details["item"], row.details["joint_limit"])
    return limits


def agreed_joints(data, item, groups):
    limit = standard_items(groups).get(item)
    if limit is not None and data.get("joint_limit") != limit:
        raise ValidationError(f"本款请保持原接头上限，每件最多 {limit} 个。")


def standard_limit(limit):
    return min(limit, Decimal(16)) if limit is not None else Decimal(16)


def check_joints(data):
    if data.get("joint_limit") is None or data.get("joint_max") is None:
        raise ValidationError("请填写约定和实查单件最多接头数，无接头填 0。")
    actual = "不符合" if data["joint_max"] > data["joint_limit"] else "符合"
    if data.get("joints") != actual:
        raise ValidationError(f"请核对接头数量，按实测结果应选「{actual}」。")


def check_details(data, design, limit, pending):
    if data.get("standard_check"):
        check_joints(data)
        if data.get("marks_ok") == "不适用":
            raise ValidationError("标准抽检请实际核对箱唛。")
        limit = standard_limit(limit)
    evidence_required = limit is not None or any(barcode(design.get(field)) for field, _ in BARCODES)
    # A scan or weight alone can satisfy an explicit requirement without starting a full checklist.
    checklist = any(data.get(k) for k in CHECKS)
    if not checklist and any(r.details.get("inspected") for r in pending):
        raise ValidationError("本轮返工使用了逐项核对表，复检时请继续逐项填写。")
    if not any(data.get(k) not in (None, "") for k in CHECK_FIELDS):
        if not evidence_required or data["decision"] == "待返工":
            return
    if (checklist or not evidence_required) and any(not data.get(k) for k in CHECKS):
        raise ValidationError("请逐项选择检查结果，确实无此要求时选不适用。")
    if data["match_sample"] == "不适用":
        raise ValidationError("请实际核对本款确认样。")
    problems = [label for key, label in CHECKS.items() if data[key] == "不符合"]
    for field, label in BARCODES:
        actual = barcode(data["scan_" + field])
        expected = barcode(design.get(field))
        if expected and not actual:
            raise ValidationError(f"请扫描或填写本款{label}。")
        if actual != expected:
            problems.append(label + "与款式记录不符")
        data["scan_" + field] = actual
    if limit is not None:
        if not data["measured_gross"]:
            raise ValidationError("本单有限重，请填写抽检箱中最重一箱的毛重。")
        if data["measured_gross"] > limit:
            problems.append("实测毛重超过本单限重")
    if problems and data["decision"] != "待返工":
        raise ValidationError("以下项目未通过，请登记待返工：" + "、".join(problems))
    if problems and not data["defects"]:
        raise ValidationError("发现不合格项目，请填写实际不合格件数。")
    data.update(inspected=checklist, check_problems=problems)


def outgoing_inspection(data, snapshot, limit):
    item = data["item"]
    plans = snapshot["plans"]
    groups = snapshot["groups"]
    day = data["day"].isoformat()
    if any(r.details["day"] > day and plans[str(r.details["plan"])].details["item"] == item
           for r in groups["report"]):
        raise ValidationError("出货抽检日期不能早于最后报工日期。")
    pending = []
    for row in reversed(groups["quality"]):
        if row.details["item"] != item:
            continue
        if row.details["day"] > day:
            raise ValidationError("检查日期不能早于该款上次检查。")
        if row.details["decision"] != "待返工":
            break
        pending.append(row)
    if item in standard_items(groups) and not data.get("standard_check"):
        raise ValidationError("本款已启用标准抽检，请继续勾选并逐项核对。")
    if data.get("standard_check"):
        from django.utils import timezone
        if data["day"] > timezone.localdate():
            raise ValidationError("检查日期不能晚于今天。")
        agreed_joints(data, item, groups)
        if any(r.details.get("process_plan") and r.details["item"] == item and r.details["day"] > day
               for r in groups.get("floor_check", [])):
            raise ValidationError("出货抽检日期不能早于本款过程抽检。")
        data["inspection_limit"] = str(standard_limit(limit))
    elif any(data.get(k) is not None for k in ("joint_max", "joint_limit")):
        raise ValidationError("已填接头数，请勾选标准抽检。")
    else:
        for key in ("standard_check", "joint_max", "joint_limit"):
            data.pop(key, None)
    check_details(data, snapshot["items"][item].details, limit, pending)
    decision = data["decision"]
    design = snapshot["items"][item]
    required = getattr(design, "proof_ids", [])
    passed = set(data.pop("checked_proof", []))
    if passed.difference(required):
        raise ValidationError("请只核对本次抽检的款号，不要勾选其他款。")
    if required:
        if len(passed) != len(required) and decision != "待返工":
            raise ValidationError("本款的产前样核对点尚未逐项通过，请核对或登记待返工。")
        data["proof_results"] = [(check, key in passed) for key, check in zip(required, design.proof_checks)]
    if decision == "复检通过":
        if not pending:
            raise ValidationError("该款没有待返工记录，首次抽检合格请选择通过。")
        minimum = max(int(r.details["defects"]) for r in pending)
        if data["checked"] < minimum:
            raise ValidationError(f"请覆盖本轮发现的不合格件，至少复检 {minimum} 件。")
        data["rework_from"] = pending[-1].pk
        data["result"] = f'复检通过 · 对应返工记录 #{pending[-1].pk} · 复检 {data["checked"]} 件'
    elif pending and decision == "通过":
        raise ValidationError("本款有待返工记录，合格后需选择复检通过。")
    elif decision == "待返工":
        data["result"] = f'待返工 · 抽检 {data["checked"]} 件 · 发现 {data["defects"]} 件不合格'
