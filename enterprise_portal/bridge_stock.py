"""Read-only ERPNext stock proposals for an approved TradeLoom order."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from heapq import heappop, heappush

from django.utils import timezone

from .trade_inspection import credited_quantity


class _Blocked(Exception):
    """One proposal needs review. Do not infer a replacement document."""


def _check(ok, message):
    if not ok:
        raise _Blocked(message)


def _number(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise _Blocked("请核对物料数量、单价和单位。") from None
    _check(number.is_finite() and abs(number.as_tuple().exponent) <= 28,
           "请核对物料数量、单价和单位。")
    return number


def _day(value):
    try:
        day = date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise _Blocked("请核对收发日期。") from None
    _check(day == str(value), "请使用年-月-日格式登记收发日期。")
    return day


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _material(cfg, material):
    d = material.details
    codes = _mapping(cfg.get("materials"))
    master, lot = codes.get(d.get("erp_master")), codes.get(d["material"])
    _check(not (master and lot and master != lot), "主料号和批号指向不同物料，请核对映射。")
    item, unit = master or lot, _mapping(cfg.get("uoms")).get(d.get("unit"))
    _check(all(map(_text, (cfg.get("company"), cfg.get("warehouse"), item, unit))),
           "请关联公司、原料仓、物料和库存单位。")
    return item, unit


def _unique_links(links):
    """Never let two local movements draw on the same remote document."""
    types = {"po": "po", "pr": "pr", "pr-return": "pr", "issue": "stock", "produce": "stock"}
    ids = {key: (types[key.partition(":")[0]], link["name"].strip().casefold())
           for key, link in links.items() if key.partition(":")[0] in types and _text(_mapping(link).get("name"))}
    count = Counter(ids.values())
    return {key: links[key] for key, identity in ids.items() if count[identity] == 1}


def _submitted(links, key, company, is_return=False):
    link = _mapping(links.get(key))
    data = _mapping(link.get("data"))
    name = link.get("name")
    _check(link.get("docstatus") == 1 and data.get("docstatus", 1) == 1 and _text(name)
           and data.get("name", name) == name and data.get("company") == company
           and data.get("status") not in ("Closed", "Cancelled", "On Hold", "Stopped")
           and data.get("is_return") in ((1, "1") if is_return else (None, 0, "0")),
           "请核对并提交同一公司的前置单据，再刷新。")
    rows = data.get("items")
    _check(isinstance(rows, list) and rows and all(isinstance(r, dict) and _text(r.get("name"))
           and r.get("parent", name) == name for r in rows)
           and len({r["name"] for r in rows}) == len(rows), "请刷新前置单据，核对明细行编号。")
    return name, data


def _same_unit(row, unit):
    return (row.get("uom") == unit and row.get("stock_uom", unit) == unit
            and _number(row.get("conversion_factor", 1)) == 1)


def _receipt(material, entry, accepted, before, cfg, links, po_key):
    d = material.details
    code, unit = _material(cfg, material)
    vendor = _mapping(cfg.get("suppliers")).get(d.get("vendor"))
    _check(_text(vendor) and _text(d.get("purchase")), "请核对供应商映射和采购单号。")
    _check(cfg.get("currency") == "CNY", "物料单价以人民币登记，请先核对公司本位币。")
    if "accepted_vendor" in entry or "accepted_purchase" in entry:
        _check((entry.get("accepted_vendor"), entry.get("accepted_purchase")) == (d["vendor"], d["purchase"]),
               "验收依据与采购单或供应商不一致，请核对。")
    required = _number(getattr(material, "required", None))
    billable = _number(getattr(material, "billable", None))
    price = _number(d.get("unit_price"))
    _check(0 < billable <= required and price > 0 and before + accepted <= required,
           "请核对采购单价、计费数量及累计合格入库量，不能超单收货。")
    if "accepted_lines" in entry:
        _check(_number(_mapping(entry["accepted_lines"]).get(d["material"])) == required,
               "验收依据与本批采购数量不符，请核对。")
    po, data = _submitted(links, po_key, cfg["company"])
    _check(data.get("supplier") == vendor and data.get("currency") == "CNY",
           "请核对采购单供应商和人民币计价。")
    # TradeLoom's replenish calculation allocates paid units first, even over several receipts.
    paid = min(accepted, max(Decimal(0), billable - before))
    portions = [(billable, price, paid)]
    if required > billable:
        _check(d.get("spare_pricing") == "free", "请确认备品计费方式。")
        portions.append((required - billable, Decimal(0), accepted - paid))
    reason = "请核对采购明细、数量、单价、仓库和单位，免费备品须有独立的零价赠品行。"
    _check(len(data["items"]) == len(portions), reason)
    items = []
    for qty, rate, received in portions:
        flags = (1, "1") if not rate else (0, "0", None)
        matches = [r for r in data["items"] if r.get("item_code") == code and _same_unit(r, unit)
                   and r.get("warehouse") == cfg["warehouse"] and _number(r.get("qty")) == qty
                   and _number(r.get("rate")) == rate and r.get("is_free_item", 0) in flags]
        _check(len(matches) == 1, reason)
        if received:
            amount = format(received, "f")
            line = dict(item_code=code, uom=unit, conversion_factor="1", warehouse=cfg["warehouse"],
                        qty=amount, received_qty=amount, rate=format(rate, "f"),
                        purchase_order=po, purchase_order_item=matches[0]["name"])
            if not rate:
                line.update(is_free_item=1, allow_zero_valuation_rate=1)
            items.append(line)
    return dict(company=cfg["company"], supplier=vendor, currency="CNY", posting_date=_day(entry.get("day")),
                set_posting_time=1, items=items)


def _readback(plan, links):
    expected = plan["payload"]
    _check(expected, "请先处理本物料的前置收发记录。")
    name, data = _submitted(links, plan["key"], expected["company"], expected.get("is_return"))
    reason = "前置收发单据与本单记录不符，请核对并刷新。"
    for field in ("supplier", "currency", "return_against"):
        if field in expected:
            _check(data.get(field) == expected[field], reason)
    if "purpose" in expected:
        purposes = [data[k] for k in ("purpose", "stock_entry_type") if k in data]
        _check(purposes and all(value == expected["purpose"] for value in purposes), reason)
    _check(data.get("posting_date", expected["posting_date"]) == expected["posting_date"]
           and len(data["items"]) == len(expected["items"]), reason)
    matched = []
    for item in expected["items"]:
        rows = [row for row in data["items"] if _same_unit(row, item["uom"]) and all(
            row.get(k) == item[k] for k in ("item_code", "warehouse", "purchase_order", "purchase_order_item",
                                           "purchase_receipt_item", "s_warehouse", "t_warehouse") if k in item)]
        _check(len(rows) == 1, reason)
        row = rows[0]
        _check(_number(row.get("qty")) == _number(item["qty"]), reason)
        if "s_warehouse" in item:
            _check(_number(row.get("transfer_qty", row["qty"])) == _number(item["qty"]), reason)
        if "rate" in item:
            _check(_number(row.get("rate")) == _number(item["rate"])
                   and _number(row.get("is_free_item") or 0) == item.get("is_free_item", 0)
                   and _number(row.get("received_qty", row["qty"])) == _number(item["qty"])
                   and _number(row.get("rejected_qty", 0)) == 0, reason)
        matched.append(row)
    return name, matched


def _transfer(material, entry, amount, cfg):
    code, unit = _material(cfg, material)
    source, target = cfg["warehouse"], cfg.get("wip_warehouse")
    _check(_text(target) and source.strip().casefold() != target.strip().casefold(), "请分别关联原料仓和在制品仓。")
    if entry["movement"] == "余料退库":
        source, target = target, source
    return dict(company=cfg["company"], stock_entry_type="Material Transfer", purpose="Material Transfer",
                posting_date=_day(entry.get("day")), set_posting_time=1,
                items=[dict(item_code=code, qty=format(amount, "f"), uom=unit, conversion_factor="1",
                            s_warehouse=source, t_warehouse=target)])


def _supplier_return(receipt, evidence, available, references, links):
    # A claim or a held lot sent back before admission is never a purchase return.
    ref = evidence.get("reference")
    _check(evidence.get("confirmed") is True and _text(ref) and len(ref) <= 140 and ref.isprintable()
           and "<" not in ref and ">" not in ref and references[ref.strip().casefold()] == 1,
           "请确认实际退货并核对唯一的交接凭据。")
    qty = _number(evidence.get("qty"))
    day = _day(evidence.get("day"))
    name, rows = _readback(receipt, links)
    original = receipt["payload"]
    total = sum(_number(row["qty"]) for row in rows)
    _check(day >= original["posting_date"] and 0 < qty <= min(total, available),
           "请核对退货日期、已验收入库量和当前可退数量。")
    _check(len(rows) == 1 or qty == total, "本批含免费备品，部分退货请先核清计费行和赠品行。")
    items = []
    for item, row in zip(original["items"], rows):
        amount = format(-_number(item["qty"]) if len(rows) > 1 else -qty, "f")
        items.append(dict(item, qty=amount, received_qty=amount, purchase_receipt_item=row["name"]))
    payload = dict(original, items=items, is_return=1, return_against=name, posting_date=day,
                   remarks=f"供应商退货交接凭据：{ref.strip()}")
    # A freshly submitted return can change the original PR's returned_qty. Only accept
    # that change when the same return and all of its child references read back exactly.
    if any(_number(row.get("returned_qty") or 0) for row in rows):
        _check(all(abs(_number(row.get("returned_qty") or 0)) == -_number(item["qty"])
                   for row, item in zip(rows, items)), "原收货单已有其他退货，请核对退货明细。")
        _readback({"key": f"pr-return:{receipt['source']}", "payload": payload}, links)
    return payload


def _check_dependencies(dependencies, links, returns, refs):
    for prior in dependencies:
        _, rows = _readback(prior, links)
        if prior["key"].startswith("pr:") and any(_number(row.get("returned_qty") or 0) for row in rows):
            # A later return may have updated a receipt backing a historical transfer.
            # Require its exact submitted counterpart even when replaying earlier records.
            evidence = _mapping(returns.get(str(prior["source"])))
            _supplier_return(prior, evidence, sum(_number(row["qty"]) for row in rows), refs, links)


def _dated_events(stock, returns):
    """Keep native append order. Reserve confirmed dispatches before later issues of that material."""
    queues = defaultdict(list)
    for step in stock:
        entry = step.details
        queue = queues[entry.get("material")]
        while queue and queue[0][0] <= str(entry.get("day")):
            _, _, source, evidence = heappop(queue)
            yield source, evidence
        yield step, None
        if entry.get("movement") == "到货验收" and str(step.pk) in returns:
            evidence = _mapping(returns[str(step.pk)])
            heappush(queue, (str(evidence.get("day")), step.pk, step, evidence))
    for queue in queues.values():
        while queue:
            _, _, source, evidence = heappop(queue)
            yield source, evidence


def _events(stock, returns, links, materials):
    """Protect posted movements when a newly entered document is backdated.

    Append order alone misses a return entered later against an earlier receipt.
    Date order alone lets a new deduction move ahead of an already posted one.
    Check both the dated physical balance and the existing posting chain.
    """
    if not returns and not any(key.startswith("pr-return:") for key in links):
        for step in stock:
            yield step, None, False
        return
    stock = tuple(stock)
    affected = {r.details.get("material") for r in stock if r.details.get("movement") == "到货验收"
                and (_mapping(returns.get(str(r.pk))).get("confirmed") is True or f"pr-return:{r.pk}" in links)}
    if not affected:
        for step, evidence in _dated_events(stock, returns):
            yield step, evidence, False
        return

    events = list(_dated_events(stock, returns))
    today = timezone.localdate().isoformat()
    days = defaultdict(lambda: defaultdict(Decimal))
    running = defaultdict(Decimal)
    unsafe, tags, pending, last = set(), set(), set(), {}
    for i, (step, evidence) in enumerate(events):
        d = step.details
        code, kind = d.get("material"), d.get("movement")
        if code not in affected or kind not in ("到货验收", "生产领料", "余料退库"):
            continue
        receipt = kind == "到货验收" and evidence is None
        prefix = "pr:" if receipt else ("pr-return:" if evidence is not None else "issue:")
        key = prefix + str(step.pk)
        posted = _mapping(links.get(key)).get("docstatus") == 1
        if not receipt:
            if posted:
                last[code] = i
            else:
                pending.add(i)
        try:
            if evidence is not None:
                day, delta = _day(evidence.get("day")), -_number(evidence.get("qty"))
                if evidence.get("confirmed") is not True or delta >= 0:
                    unsafe.add(code)
                    continue
            elif receipt:
                if str(step.pk) not in returns and f"pr-return:{step.pk}" in links:
                    unsafe.add(code)
                day, delta = _day(d.get("day")), credited_quantity(d, tags)
            else:
                day, delta = _day(d.get("day")), _number(d.get("amount"))
                if delta <= 0:
                    unsafe.add(code)
                    continue
                if kind == "生产领料":
                    delta = -delta
            if day > today:
                unsafe.add(code)
            # A planned receipt or reverse transfer cannot fund another deduction.
            if delta < 0 or posted:
                days[code][day] += delta
                # Daily close alone would miss an overdrawn issue followed
                # by a reverse transfer later on that same business day.
                running[code] += delta
                if running[code] < 0:
                    unsafe.add(code)
        except (_Blocked, InvalidOperation, KeyError, TypeError, ValueError):
            unsafe.add(code)

    for code, timeline in days.items():
        balance = Decimal(0)
        for day in sorted(timeline):
            balance += timeline[day]
            if balance < 0:
                unsafe.add(code)
        material = materials.get(code)
        try:
            if balance < _number(getattr(material, "sent", 0)) + _number(getattr(material, "reserved", 0)):
                unsafe.add(code)
        except _Blocked:
            unsafe.add(code)

    deferred = defaultdict(list)
    for i, (step, evidence) in enumerate(events):
        code = step.details.get("material")
        event = step, evidence, i in pending and code in unsafe
        if i in pending and i < last.get(code, -1):
            deferred[code].append(event)
        else:
            yield event
        if last.get(code) == i:
            yield from deferred.pop(code, ())


def _proposal(key, source, label, requires, doctype="Purchase Receipt"):
    return dict(key=key, source=source, doctype=doctype, label=label, requires=requires, payload={}, reason="")


def plans(order, snapshot, cfg, links):
    """Return stable proposals in append order. Never read balances from a later delivery."""
    links = _unique_links(links)
    result, receipts, tags = [], {}, set()
    received, issued, returned = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    pending = defaultdict(list)
    materials = snapshot.get("materials", {})
    returns = _mapping(_mapping(cfg.get("order")).get("supplier_returns"))
    refs = Counter(r["reference"].strip().casefold() for r in returns.values()
                   if isinstance(r, dict) and _text(r.get("reference")))
    for step, evidence, unsafe in _events(snapshot.get("groups", {}).get("stock", ()), returns, links, materials):
        entry = step.details
        kind, code = entry.get("movement"), entry.get("material")
        if kind not in ("到货验收", "生产领料", "余料退库"):
            continue
        material = materials.get(code)
        if evidence is not None:
            if step.pk not in receipts:
                continue
            receipt = receipts[step.pk]
            prior = [p for p in pending[code] if p is not receipt]
            requires = [receipt["key"], *(p["key"] for p in prior)]
            plan = _proposal(f"pr-return:{step.pk}", step.pk, f"供应商退货 · {code}", requires)
            try:
                _check(not unsafe, "退货后库存不足或有待核记录，请核对已领用、已退和留用数量。")
                _check_dependencies(prior, links, returns, refs)
                available = (received[code] - issued[code] - returned[code]
                             - _number(getattr(material, "sent", 0)) - _number(getattr(material, "reserved", 0)))
                plan["payload"] = _supplier_return(receipt, evidence, available, refs, links)
                returned[code] += _number(evidence["qty"])
            except _Blocked as exc:
                plan["reason"] = str(exc)
            result.append(plan)
            pending[code] = [plan]
            continue
        if kind == "到货验收":
            requires = [f"po:{material.pk}"] if material else []
            plan = _proposal(f"pr:{step.pk}", step.pk, f"合格入库 · {code}", requires)
        else:
            requires = [p["key"] for p in pending[code]]
            plan = _proposal(f"issue:{step.pk}", step.pk, f"{kind} · {code}", requires, "Stock Entry")
        try:
            amount, bad = _number(entry.get("amount")), _number(entry.get("bad"))
            _check(amount > 0 and 0 <= bad <= amount, "请核对实点数量和不合格数。")
            if kind == "到货验收":
                _check(isinstance(entry.get("lot") or "", str) and _text(code), "请核对物料及验收批号。")
                amount = credited_quantity(entry, tags)
                if not amount:
                    continue
                receipts[step.pk] = plan
                received[code] += amount
            _check(material and material.details.get("material") == code and snapshot.get("approved"),
                   "请核对本单物料和生产指令审批。")
            if kind == "到货验收":
                plan["payload"] = _receipt(material, entry, amount, received[code] - amount, cfg, links, requires[0])
            else:
                _check(not unsafe or kind == "余料退库", "扣除退货和留用数量后库存不足，请核对领料日期和原单。")
                balance = issued[code] + (amount if kind == "生产领料" else -amount)
                _check(not bad and 0 <= balance <= received[code] - returned[code],
                       "请核对已收货和领退数量，跨单余料不能重复入库或自动代替本单收货凭据。")
                _check_dependencies(pending[code], links, returns, refs)
                plan["payload"] = _transfer(material, entry, amount, cfg)
                issued[code] = balance
        except _Blocked as exc:
            plan["reason"] = str(exc)
        result.append(plan)
        # Each transfer is a checkpoint for the earlier transfers and receipts it requires.
        if kind != "到货验收":
            pending[code].clear()
        pending[code].append(plan)

    return result
