"""Read-only projection of TradeLoom operations and ERPNext Manufacture plans.

Transfers into and out of WIP belong to bridge_stock. A TradeStep's 'used'
already includes waste. Only an entire inspected style has an unambiguous
allocation of earlier operations to finished stock.
"""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape


class _Review(ValueError):
    """Expected business ambiguity. Never send the partially built document."""


def _check(condition, reason):
    if not condition:
        raise _Review(reason)


def _qty(value):
    amount = Decimal(str(value))
    _check(amount.is_finite() and amount >= 0, "请核对数量和单位。")
    return amount


def _text(value):
    return format(_qty(value), "f")


def _pieces(value):
    qty = _qty(value)
    _check(qty == int(qty), "请核对整件数量。")
    return int(qty)


def _day(value):
    return date.fromisoformat(str(value)).isoformat()


def _mapped(values, key, description):
    value = (values or {}).get(key)
    _check(isinstance(value, str) and value.strip(), f"请确认{description}映射。")
    return value.strip()


def _native(snapshot, name, kind, key):
    rows = snapshot.get("groups", {}).get(kind, ())
    return snapshot.get(name) or {step.details[key]: step for step in rows}


def job_progress(order, snapshot):
    """Read-only operation journal for the order-scoped UI, also before QA.

    'waiting' counts pieces awaiting a good result at this operation. A bad
    attempt is not a scrapped finished item. No personal notes are exported.
    """
    groups = snapshot.get("groups", {})
    operations = groups.get("plan") or (snapshot.get("plans") or {}).values()
    stages = {}
    for step in operations:
        _check(getattr(step, "order_id", order.pk) == order.pk, "混入其他订单工序，请核对。")
        d = step.details
        stages[str(step.pk)] = dict(plan=step.pk, item=d["item"], sequence=_pieces(d["sequence"]),
                                    process=d["process"], station=d["station"], reports=[])
    seen = set()
    for row in groups.get("report", ()):
        d = row.details
        stage = stages.get(str(d.get("plan")))
        _check(stage and row.pk not in seen and getattr(row, "order_id", order.pk) == order.pk,
               "日报重复或不属于本单工序，请核对。")
        seen.add(row.pk)
        kind = d.get("report_kind") or "未区分"
        parts = []
        _check(not d.get("usage_rows") or d.get("usage_checked") is True, "日报投入未分配，请核对用料归属。")
        if d.get("usage_checked") is True:
            for part in d.get("usage_rows", ()):
                parts.append(dict(material=part["material"], unit=part["unit"], lot=part["lot"],
                                  receipt=str(part["receipt"]), used=_text(part["used"]),
                                  waste=_text(part["waste"])))
        stage["reports"].append(dict(source=row.pk, day=_day(d["day"]), kind=kind,
                                     first_report=str(d.get("first_report") or ""),
                                     hours=_text(d["hours"]), good=_pieces(d["good"]), bad=_pieces(d["bad"]),
                                     used=_text(d["used"]), waste=_text(d["waste"]), inputs=parts,
                                     attributed=d.get("usage_checked") is True))
    ordered = sorted(stages.values(), key=lambda op: (op["item"], op["sequence"], op["plan"]))
    previous = {}
    for op in ordered:
        upstream = previous.get(op["item"])
        op["good"] = sum(r["good"] for r in op["reports"])
        op["waiting"] = None if upstream is None else max(0, upstream - op["good"])
        previous[op["item"]] = op["good"]
    return ordered


def _operations(stages, target):
    _check(target > 0 and len({s["sequence"] for s in stages}) == len(stages),
           "请核对款式数量和工序顺序。")
    lines = []
    for stage in stages:
        bad = recovered = reworked = 0
        hours = Decimal(0)
        first = {}
        for r in stage["reports"]:
            _check(r["good"] + r["bad"] and _qty(r["hours"]) > 0, "请核对日报件数和投入人时。")
            if r["kind"] == "返工":
                key = r["first_report"]
                count = r["good"] + r["bad"]
                _check(key in first and count <= first[key][0] and r["day"] >= first[key][1],
                       "请核对返工所对应的本工序首报、日期和不良件数。")
                first[key] = first[key][0] - r["good"], r["day"]
                reworked += count
                recovered += r["good"]
            else:
                _check(r["kind"] in ("首报", "未区分") and not r["first_report"], "请核对日报性质和返工关联。")
                if r["kind"] == "首报":
                    first[str(r["source"])] = r["bad"], r["day"]
            bad += r["bad"]
            hours += _qty(r["hours"])
        good = stage["good"]
        _check(good == target, "请核对各道工序的累计合格数，未全部完成暂不入库。")
        lines.append(f'工序 {stage["sequence"]} {escape(stage["process"])} / {escape(stage["station"])}'
                     f'（#{stage["plan"]}）合格 {good} 件，不良记录 {bad} 件次，'
                     f'返工 {reworked} 件次（转合格 {recovered} 件），{hours:f} 人时')
        for r in stage["reports"]:
            origin = f'（首报 #{r["first_report"]}）' if r["first_report"] else ""
            lines.append(f'日报 #{r["source"]} · {r["day"]} · {r["kind"]}{origin} · '
                         f'合格 {r["good"]}，不良 {r["bad"]}，{r["hours"]} 人时')
    return lines


def _release(order, snapshot, code, reports, target):
    groups = snapshot["groups"]
    _check(snapshot.get("approved"), "请先核对通过当前生产指令。")
    quality = next((q for q in reversed(groups.get("quality", ())) if q.details["item"] == code), None)
    _check(quality and quality.details.get("decision") in ("通过", "复检通过")
           and quality.pk > max(r["source"] for r in reports)
           and 0 < _pieces(quality.details["checked"]) <= target and not _pieces(quality.details["defects"]),
           "请在全部报工后完成本款出货抽检，待返工或待检不能入库。")
    day = _day(quality.details["day"])
    _check(day >= max(r["day"] for r in reports), "抽检日期早于日报，请核对。")
    _check(code not in snapshot.get("pending_standard", ()), "请完成本款标准出货抽检。")
    limit = getattr(order, "carton_limit", None)
    if limit is not None:
        _check(0 < _qty(quality.details.get("measured_gross") or 0) <= limit, "请复核本款抽检箱重。")
    reviews = {str(r.details["issue"]): r.details["decision"] for r in groups.get("floor_review", ())}
    for check in groups.get("floor_check", ()):
        d = check.details
        if d.get("item") == code and d.get("process_plan"):
            _check(reviews.get(str(check.pk), d["result"]) not in ("待整改", "待复查"), "请完成过程抽检整改复查。")


def _consumption(stages, reports, materials, stock):
    """Keep a lot audit without inventing an ERP batch number or a conversion."""
    receipts = {str(s.pk): s.details for s in stock if s.details["movement"] == "到货验收"}
    by_lot = defaultdict(Decimal)
    used, waste = defaultdict(Decimal), defaultdict(Decimal)
    events = defaultdict(lambda: defaultdict(Decimal))
    # trade_logic.usage_comparison has one comparable legacy case only.
    legacy = len(stages) == len(materials) == 1 and not any(r["attributed"] for r in reports)
    for r in reports:
        parts = r["inputs"]
        _check(_qty(r["waste"]) <= _qty(r["used"]), "报废超过实际投入，请核对日报。")
        if r["attributed"]:
            _check(parts and all(_qty(parts[0][k]) == _qty(r[k]) for k in ("used", "waste")),
                   "日报首项投入或报废与已确认物料不一致。")
        elif _qty(r["used"]):
            _check(legacy, f'日报 #{r["source"]} 投入未分配，请核对物料、单位和批次，不能重复计入转序用料。')
            parts = [dict(material=next(iter(materials)), used=r["used"], waste=r["waste"])]
        seen = set()
        for part in parts:
            code = part["material"]
            amount, loss = _qty(part["used"]), _qty(part["waste"])
            _check(code in materials and code not in seen and loss <= amount, "请核对日报物料归属、投入和报废。")
            seen.add(code)
            if r["attributed"]:
                receipt = receipts.get(part["receipt"])
                _check(receipt and receipt["material"] == code and part["unit"] == materials[code]["unit"]
                       and part["lot"] and receipt.get("lot") == part["lot"]
                       and receipt.get("inspection") in ("验收通过", "复检通过")
                       and _day(receipt["day"]) <= r["day"], "请核对用料单位和已验收批号。")
                lot = (code, part["lot"].casefold())
                by_lot[lot] += amount
                _check(by_lot[lot] <= _qty(receipt["amount"]) - _qty(receipt["bad"]),
                       "累计投入超过批次合格量，请核对。")
            used[code] += amount
            waste[code] += loss
            events[code][r["day"]] -= amount
    _check(used and any(used.values()), "未记录实际投入，不能用定额或领料数代替。")
    _check(used.keys() == materials.keys(), "有物料未核实实际投入，请逐项核对，不能用净领用代替。")
    return used, waste, events


def _check_entry(link, payload):
    """Compare identity and quantities independent of ERP row order and numeric formatting."""
    transfer = payload["purpose"] == "Material Transfer"
    reason = "请核对 ERP 领退料回读与在制仓数量。" if transfer else "ERP 完工单已变化或撤销，请人工核对，勿重复入库。"
    _check(link and link.get("name") and link.get("docstatus") in ((1,) if transfer else (0, 1)), reason)
    data = link.get("data") or {}
    _check(data.get("name", link["name"]) == link["name"]
           and data.get("docstatus", link["docstatus"]) == link["docstatus"]
           and data.get("company") == payload["company"] and data.get("purpose") == payload["purpose"]
           and data.get("stock_entry_type", payload["stock_entry_type"]) == payload["stock_entry_type"]
           and data.get("posting_date", payload["posting_date"]) == payload["posting_date"]
           and (data.get("work_order") or "") == payload.get("work_order", "")
           and (data.get("bom_no") or "") == payload.get("bom_no", ""), reason)

    def signature(item):
        qty = _qty(item["qty"])
        _check(_qty(item.get("transfer_qty", qty)) == qty and _qty(item.get("conversion_factor", 1)) == 1
               and item.get("stock_uom", item["uom"]) == item["uom"],
               "库存单位或换算数量不一致，请先核对。")
        expected_finished = int(not transfer and bool(item.get("t_warehouse")))
        _check(_qty(item.get("is_finished_item", expected_finished)) == expected_finished
               and not _qty(item.get("is_scrap_item", 0)), reason)
        return item["item_code"], item["uom"], qty, item.get("s_warehouse") or "", item.get("t_warehouse") or ""

    _check(Counter(map(signature, data.get("items") or ())) == Counter(map(signature, payload["items"])), reason)
    if not transfer and "fg_completed_qty" in data:
        header = _qty(data["fg_completed_qty"])
        _check(header == _qty(payload["items"][-1]["qty"]) or (not header and not payload.get("work_order")), reason)


def _material_code(mapping, code, details):
    # trade_erp.before_save preserves the master when it prefixes a style's lot.
    master = details.get("erp_master") or code
    item = _mapped(mapping, master if master in mapping else code, f"物料 {code}")
    if master != code and code in mapping:
        _check(_mapped(mapping, code, f"物料 {code}") == item, f"请统一 {code} 的主编码和批号映射。")
    return item


def _inputs(cfg, links, transfers, materials, used, waste, events, notes):
    raw = _mapped(cfg, "warehouse", "原料仓")
    wip = _mapped(cfg, "wip_warehouse", "在制仓")
    _check(raw != wip, "请区分原料仓和在制仓，核对领退料。")
    codes = {k: _material_code(cfg.get("materials") or {}, k, d) for k, d in materials.items()}
    units = {k: _mapped(cfg.get("uoms"), d["unit"], f'单位 {d["unit"]}') for k, d in materials.items()}
    names = Counter(link.get("name") for key, link in links.items() if key.startswith("issue:") and link)
    for step in transfers:
        d = step.details
        code, qty = d["material"], _qty(d["amount"])
        when = _day(d["day"])
        issue = d["movement"] == "生产领料"
        source, dest = (raw, wip) if issue else (wip, raw)
        events[code][when] += qty if issue else -qty
        link = links.get(f"issue:{step.pk}")
        _check(link and link.get("docstatus") == 1, f"请先核实并提交领退料单 #{step.pk}。")
        _check(link.get("name") and names[link["name"]] == 1 and qty > 0, "领退料单重复或数量有误，请核对。")
        expected = dict(company=cfg["company"], purpose="Material Transfer", stock_entry_type="Material Transfer",
                        posting_date=when, items=[dict(item_code=codes[code], uom=units[code], qty=qty,
                                                      s_warehouse=source, t_warehouse=dest)])
        _check_entry(link, expected)

    quantities = defaultdict(Decimal)
    stock_units = {}
    for code in materials:
        balance = Decimal(0)
        for when, delta in sorted(events[code].items()):
            balance += delta
            _check(balance >= 0, f"{code} 当日净领用不足以覆盖实际投入，请核对领退料及日报日期。")
        item, unit = codes[code], units[code]
        _check(stock_units.setdefault(item, unit) == unit, "同一 ERP 物料对应不同单位，请先核对。")
        quantities[item] += used[code]
        notes.append(f'{escape(code)} 投入 {used[code]:f} {escape(materials[code]["unit"])}'
                     f'（含报废 {waste[code]:f}）')
    return [dict(item_code=item, qty=_text(qty), uom=stock_units[item], s_warehouse=wip)
            for item, qty in quantities.items() if qty]


def _work_order(cfg, links, design, payload, posted):
    """Only bind a submitted WO using already transferred WIP, never draft one."""
    code = design.details["item"]
    mapping = (cfg.get("order") or {}).get("work_orders") or {}
    key = f"wo:{design.pk}"
    if code not in mapping and key not in links:
        return
    name = _mapped(mapping, code, "本款 ERP 工单")
    _check(sum(value == name for value in mapping.values()) == 1, "同一 ERP 工单关联多款，请核对工单。")
    link = links.get(key) or {}
    wo = link.get("data") or {}
    output = payload["items"][-1]
    target = _qty(output["qty"])
    _check(link.get("name") == name and link.get("docstatus") == 1 and wo.get("docstatus", 1) == 1
           and wo.get("name", name) == name and wo.get("company") == payload["company"]
           and wo.get("production_item") == output["item_code"] and wo.get("stock_uom") == output["uom"]
           and wo.get("bom_no") and _qty(wo["qty"]) == target
           and wo.get("fg_warehouse") == output["t_warehouse"] and wo.get("wip_warehouse") == cfg["wip_warehouse"],
           "请回读本款已提交的 ERP 工单，核对公司、物料清单、成品、数量、单位和仓库。")
    _check(wo.get("skip_transfer") == 1 and wo.get("from_wip_warehouse") == 1
           and _qty(wo["material_transferred_for_manufacturing"]) == 0,
           "此工单另有转料流程，请核对在制仓，避免重复领料。")
    _check(wo.get("status") in (("Completed",) if posted else ("Not Started", "In Process"))
           and _qty(wo["produced_qty"]) == (target if posted else 0),
           "ERP 工单状态或已完工数不符，请核对原单。")
    _check(all(op.get("status") == "Completed" and _qty(op["completed_qty"]) == target
               for op in wo["operations"]), "请核对工单各工序和工序卡的实际完工数。")
    required = wo["required_items"]
    _check(Counter((m["item_code"], m["stock_uom"], _qty(m["consumed_qty"])) for m in required) ==
           Counter((m["item_code"], m["uom"], _qty(m["qty"]) if posted else 0) for m in payload["items"][:-1]),
           "请核对 ERP 工单原料和已消耗数量，避免重复扣料。")
    payload.update(work_order=name, bom_no=wo["bom_no"], from_bom=1)


def _proposal(source, code, requires, reason=""):
    return dict(key=f"produce:{source}", source=source, doctype="Stock Entry",
                label=f"完工入库 · {code}", payload={}, requires=requires, reason=reason)


def _completion(order, snapshot, cfg, links, stages):
    code = stages[0]["item"]
    design = _native(snapshot, "items", "design", "item").get(code)
    final = [r for r in stages[-1]["reports"] if r["good"]]
    if not final:
        return None
    target = _pieces(design.details["qty"]) if design else 0
    if stages[-1]["good"] < target:
        return None
    source = final[-1]["source"]
    reports = [r for stage in stages for r in stage["reports"]]
    materials = {k: m.details for k, m in _native(snapshot, "materials", "material", "material").items()
                 if m.details["item"] == code}
    stock = [s for s in snapshot["groups"].get("stock", ()) if s.details["material"] in materials]
    transfers = [s for s in stock if s.details["movement"] in ("生产领料", "余料退库")]
    result = _proposal(source, code, [f"issue:{s.pk}" for s in transfers])
    try:
        _check(not any(f'produce:{r["source"]}' in links for r in reports if r["source"] != source),
               "本款其他日报已关联完工单，请核对，勿重复入库。")
        company = _mapped(cfg, "company", "公司")
        notes = _operations(stages, target)
        _release(order, snapshot, code, reports, target)
        # Inspection releases the production event. Re-inspection must not move it.
        day = final[-1]["day"]
        _check(all(r["day"] <= day for r in reports), "末道完工日期早于其他日报，请核对。")
        used, waste, events = _consumption(stages, reports, materials, stock)
        inputs = _inputs(cfg, links, transfers, materials, used, waste, events, notes)
        output = dict(item_code=_mapped(cfg.get("items"), code, f"成品 {code}"), qty=str(target),
                      uom=_mapped(cfg.get("product_uoms"), code, "成品单件单位"),
                      t_warehouse=_mapped(cfg, "finished_warehouse", "成品仓"), is_finished_item=1)
        _check(output["t_warehouse"] != cfg["wip_warehouse"]
               and all(m["item_code"] != output["item_code"] for m in inputs),
               "请区分在制仓和成品仓，核对原料与成品编码。")
        remarks = "\n".join([f"织贸 · 末道日报 #{source} · 合格 {target} 件", *notes])
        payload = dict(company=company, stock_entry_type="Manufacture", purpose="Manufacture",
                       posting_date=day, set_posting_time=1, fg_completed_qty=str(target),
                       items=[*inputs, output], remarks=remarks)
        own = links.get(result["key"]) or {}
        _work_order(cfg, links, design, payload, own.get("docstatus") == 1)
        # ERPNext v16 clears this BOM-only field in a standalone manufacture entry.
        # Each finished row and stock transfer quantity is still matched exactly.
        if not payload.get("work_order"):
            payload.pop("fg_completed_qty")
        if result["key"] in links:
            _check(sum(link.get("name") == own.get("name") for k, link in links.items()
                       if k.startswith("produce:") and link) == 1, "ERP 完工单重复关联，请核对。")
            _check_entry(own, payload)
        result["payload"] = payload
    except _Review as exc:
        result["reason"] = str(exc)
    except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation):
        result["reason"] = "本款用料、抽检或 ERP 回读字段不完整，请核对后再试。"
    return result


def plans(order, snapshot, cfg, links):
    """Propose one stock event per completed style, never per operation or retry."""
    groups = snapshot.get("groups") or {}
    rows = groups.get("report")
    if not rows:
        return []
    try:
        for kind in ("plan", "design", "material", "stock", "quality", "floor_check", "floor_review"):
            _check(all(getattr(step, "order_id", order.pk) == order.pk for step in groups.get(kind, ())),
                   "混入其他订单记录，请重新核对本单。")
        by_item = defaultdict(list)
        for stage in job_progress(order, snapshot):
            by_item[stage["item"]].append(stage)
        result = []
        for stages in by_item.values():
            plan = _completion(order, snapshot, cfg or {}, links or {}, stages)
            if plan:
                result.append(plan)
        return result
    except _Review as exc:
        reason = str(exc)
    except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation):
        reason = "日报、工序、用料或 ERP 回读字段不完整，请核对后再试。"
    return [_proposal(rows[-1].pk, "待核对", [], reason)]
