"""Deterministic native order proposals. No ERP calls, writes or payment effects."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext


class _Review(Exception):
    pass


def _need(ok, reason):
    if not ok:
        raise _Review(reason)


def _text(value, reason):
    _need(isinstance(value, str) and value.strip() and value == value.strip()
          and all(c.isprintable() for c in value), reason)
    return value


def _number(raw, reason, *, zero=False, whole=False):
    _need(not isinstance(raw, bool) and isinstance(raw, (str, int, float, Decimal))
          and len(str(raw)) <= 64 and "_" not in str(raw), reason)
    try:
        n = Decimal(str(raw))
    except InvalidOperation:
        raise _Review(reason) from None
    _need(n.is_finite() and n.adjusted() <= 25 and n.as_tuple().exponent >= -24
          and (n >= 0 if zero else n > 0) and (not whole or n == n.to_integral_value()), reason)
    return n


def _fixed(n):
    return format(n.normalize(), "f")


def _day(raw, reason):
    if type(raw) is date:
        return raw.isoformat()
    try:
        parsed = date.fromisoformat(raw)
    except (ValueError, TypeError):
        raise _Review(reason) from None
    _need(parsed.isoformat() == raw, reason)
    return raw


def _entered(step):
    # Local registration date, not the promised arrival, payment or departure.
    when = getattr(step, "created", None)
    if isinstance(when, datetime):
        if when.tzinfo:
            when = when.astimezone(timezone(timedelta(hours=8)))
        return when.date()
    return None


def _last(groups, kind):
    rows = groups.get(kind)
    return rows[-1] if rows else None


def _latest(groups, kind, field):
    return {row.details[field]: row for row in groups.get(kind, ())}


def _base(cfg, currency, buying=False):
    _need(cfg.get("currency") == currency and isinstance(currency, str)
          and len(currency) == 3 and currency.isascii() and currency.isalpha() and currency.isupper(),
          "请核对交易币种与公司本位币。未确认汇率，不能换算。")
    _need(not cfg.get("order", {}).get("taxes"), "已另列税费，请先核对税项与对应金额，不能按无调整金额生成。")
    data = dict(company=_text(cfg.get("company"), "请映射本单公司。"), currency=currency,
                conversion_rate="1", ignore_pricing_rule=1)
    price = "buying_price_list" if buying else "price_list"
    if cfg.get(price):
        data[price if buying else "selling_price_list"] = _text(cfg[price], "请核对价格表。")
    return data


def _approved(s):
    groups = s["groups"]
    review = _last(groups, "review")
    _need(s.get("approved") is True and review and review.details.get("decision") == "核对通过"
          and not s.get("proof_pending") and not s.get("unchecked"),
          "请先完成当前款式、样品和物料的生产指令核对。")
    items, materials = s.get("items", {}), s.get("materials", {})
    _need(items and materials and {m.details.get("item") for m in materials.values()} == set(items)
          and all(row.pk < review.pk for row in (*items.values(), *materials.values())),
          "物料或款式已更新，请重新核对生产指令。")
    # Orders that opted into PMC have an extra, version-specific approval.
    if groups.get("erp_bom"):
        boms = _latest(groups, "erp_bom", "item")
        stamp = [[code, row.pk, items[code].pk] for code, row in boms.items() if code in items]
        decision, stop = _last(groups, "erp_pmc"), _last(groups, "erp_cancel")
        _need(set(boms) == set(items) and decision and decision.details.get("decision") == "核对通过"
              and decision.details.get("basis") == stamp and review.details.get("erp_pmc") == decision.pk
              and all(boms[k].pk == r.details.get("erp_bom") and boms[k].pk < r.pk < decision.pk
                      for k, r in items.items())
              and (not stop or stop.pk < _last(groups, "erp_bom").pk)
              and all(m.details.get("erp_pmc") == decision.pk and decision.pk < m.pk for m in materials.values()),
              "请核对当前标准物料、生产单和 PMC 审核版本。")
    return review


def _sale(order, s, cfg, step):
    groups, items = s["groups"], s.get("items", {})
    contract = step.details
    _need(len(groups["contract"]) == 1 and not s.get("contract_issue")
          and isinstance(contract.get("contract"), str) and contract["contract"].strip()
          and s.get("contract", contract) == contract and items,
          "请核对唯一的已登记销售合同、金额和款式。")
    for line in contract.get("quantity_basis", ()):
        design = items.get(line["item"])
        _need(design and design.pk == line.get("design") and not line.get("issue")
              and str(design.details["qty"]) == str(line.get("qty")),
              "签约时核对的减量或小单依据已变，请按当前款式重新核实合同。")
    _need(not s.get("unchecked"), "请先核对当前款式的特殊工艺和供应商报价。")
    if groups.get("review") or groups.get("erp_bom"):
        _approved(s)
    amount = _number(contract.get("amount"), "请核对合同总额。")
    data = _base(cfg, order.currency)
    customer = _text(cfg.get("customers", {}).get(order.customer), "请映射本单客户。")
    warehouse = _text(cfg.get("finished_warehouse"), "请映射成品仓库。")
    settings = cfg.get("order", {})
    review = _last(groups, "review")
    placed = review.details.get("placed") if review else None
    date_source = placed or settings.get("sales_date") or _entered(step)
    start = _day(date_source, "请核对本单销售日期。")
    due = _day(order.due, "请核对本单交期。")
    _need(start <= due, "销售日期晚于交期，请核对下单日期。")
    data.update(customer=customer, transaction_date=start, delivery_date=due, items=[])
    if review and review.details.get("buyer_po"):
        data["po_no"] = _text(review.details["buyer_po"], "请核对客户采购单号。")
        if placed:
            data["po_date"] = start
    rates = settings.get("rates", {})
    invoice = _last(groups, "invoice_info")
    if invoice:
        booking = _last(groups, "booking_info")
        bill = invoice.details
        _need(booking and bill.get("booking_id") == booking.pk and booking.pk < invoice.pk
              and step.pk < invoice.pk and isinstance(bill.get("sale_source"), str) and bill["sale_source"].strip(),
              "商业发票缺少成交依据或订舱资料已变，请重新核对。")
        for field in ("extra", "deduction"):
            _need(_number(bill.get(field), "请核对商业发票的费用与折扣。", zero=True) == 0,
                  "商业发票另列费用或折扣，未明确 ERP 分项前不能摊入单价。")
    else:
        _need(set(rates) == set(items), "请在商业发票核对成交单价，或确认本单每款单价。合同总额不能当作单价。")
        # A code alone cannot bind a pre-existing rate to a replacement design.
        for old in groups.get("design", ()):
            current = items[old.details["item"]]
            _need(current.pk <= step.pk or old.pk == current.pk,
                  "签约后款式已改版，请用当前版商业发票核实各款成交价。")
    total = Decimal(0)
    codes = set()
    for item, design in items.items():
        _need(design.details.get("item") == item, "款式版本不一致，请刷新订单。")
        qty = _number(design.details.get("qty"), "请核对各款订单件数。", whole=True)
        if invoice:
            _need(design.pk < invoice.pk, "款式已变，请按当前版本核对商业发票。")
            rate = _number(bill.get(f"sale_{design.pk}"), "商业发票没有本版款式的有效成交单价。")
            if item in rates:
                _need(_number(rates[item], "请核对本单确认单价。") == rate,
                      "本单确认单价与商业发票不同，请先核对。")
        else:
            rate = _number(rates[item], "请核对本单确认单价。")
        code = _text(cfg.get("items", {}).get(item), "请映射每款成品编码。")
        unit = _text(cfg.get("product_uoms", {}).get(item), "请确认每款成品一件对应的 ERP 单位。")
        _need(code not in codes, "多款映射到同一成品编码，无法唯一对应销售明细。")
        codes.add(code)
        data["items"].append(dict(item_code=code, uom=unit, qty=_fixed(qty), rate=_fixed(rate),
                                  delivery_date=due, warehouse=warehouse))
        total += qty * rate
    _need(total == amount, "各款件数乘成交单价的合计与合同金额不同，请核对单价、数量及调整项。")
    return data


def _units(row, items):
    d = row.details
    issue = "请核对采购用量、备品计费方式和物料数量。"
    qty = _number(items[d["item"]].details.get("qty"), issue, whole=True)
    base = qty * _number(d.get("usage"), issue)
    spare = _number(d.get("spare"), issue, zero=True)
    _need(spare <= 100 and (not spare or d.get("spare_pricing") in ("free", "paid")), issue)
    required = base * (100 + spare) / 100
    billable = base if d.get("spare_pricing") == "free" else required
    rate = _number(d.get("unit_price"), "请核对采购单价，不能把未填或零价作为已确认采购。")
    for evidence, expected in ((getattr(row, "required", None), required),
                               (getattr(row, "billable", None), billable),
                               (d.get("billable"), billable),
                               (d.get("reference_total"), billable * rate)):
        if evidence is not None:
            _need(_number(evidence, issue) == expected, issue)
    return required, billable, rate


def _agreement(s, vendor, ref):
    review = _approved(s)
    groups = s["groups"]
    rows = {k: m for k, m in s["materials"].items()
            if m.details.get("vendor") == vendor and m.details.get("purchase") == ref}
    terms = next((t for t in reversed(groups.get("payable", ()))
                  if t.details.get("vendor") == vendor and t.details.get("purchase") == ref), None)
    _need(terms and terms.pk > review.pk, "请按当前已核对的物料登记供应商账期和双方约定金额。")
    bill = terms.details
    reason = "供应商账期与当前采购单的物料、数量或约定总额不符，请重新核对。"
    # trade_payables.purchases identifies a group by its last material row.
    _need(bill.get("purchase_group") == str(next(reversed(rows.values())).pk)
          and set(bill.get("lines", {})) == set(rows)
          and not s.get("obligations", {}).get((vendor, ref), {}).get("changed"), reason)
    _need(isinstance(bill.get("terms_proof"), str) and bill["terms_proof"].strip(),
          "请补充本次供应商付款约定的核对依据。")
    total = Decimal(0)
    units = {}
    for k, row in rows.items():
        required, paid, price = units[k] = _units(row, s["items"])
        _need(_number(bill["lines"][k], reason) == required, reason)
        total += paid * price
    _need(total == _number(bill.get("total_cny"), reason), reason)
    advance = _number(bill.get("advance"), "请核对采购定金。", zero=True)
    days = _number(bill.get("credit_days"), "请核对合格收齐后的付款天数。", zero=True, whole=True)
    _need(advance <= total and days <= 3650, "请核对采购定金及付款账期。")
    _need(not advance or len(rows) == 1, "多行采购的定金未分配，不能重复列入各行采购单。")
    terms_text = ""
    if advance:
        due = _day(bill.get("advance_due"), "请核对采购定金到期日。")
        terms_text = f"定金 {_fixed(advance)} 元，{due} 到期。"
    if advance < total:
        terms_text += f"合格货物收齐后 {_fixed(days)} 个自然日内支付余款。"
    return units, terms_text


def _purchase(s, cfg, links, step, agreements):
    d = step.details
    code, vendor, ref = d["material"], d.get("vendor"), d.get("purchase")
    _need(code and vendor and ref and s["materials"][code].pk == step.pk,
          "请核对物料、供应商和采购单号。")
    _need(not any(r.pk != step.pk and r.details.get("material") == code and f"po:{r.pk}" in links
                  for r in s["groups"].get("material", ())), "旧物料版本已关联 ERP 采购单，请先核对原单，避免重复采购。")
    if (vendor, ref) not in agreements:
        agreements[vendor, ref] = _agreement(s, vendor, ref)
    units, terms_text = agreements[vendor, ref]
    required, paid, price = units[code]
    data = _base(cfg, "CNY", buying=True)
    supplier = _text(cfg.get("suppliers", {}).get(vendor), "请映射本单供应商。")
    warehouse = _text(cfg.get("warehouse"), "请映射原料仓库。")
    mappings = cfg.get("materials", {})
    master = d.get("erp_master")
    mapped = {mappings[k] for k in (code, master) if k and k in mappings}
    _need(len(mapped) == 1, "请核对物料主码与批号映射，确保只对应一种 ERP 物料。")
    item = _text(mapped.pop(), "请映射采购物料。")
    uom = _text(cfg.get("uoms", {}).get(d.get("unit")), "请确认采购单位对应的 ERP 单位。")
    scheduled = _day(d.get("arrival"), "请核对本批物料计划到货日。")
    dates = cfg.get("order", {}).get("purchase_dates", {})
    start = _day(dates.get(code, _entered(step)), "请核对本批物料采购日期。")
    _need(start <= scheduled, "采购日期晚于计划到货日，请核对原采购日期。")
    common = dict(item_code=item, uom=uom, schedule_date=scheduled, warehouse=warehouse)
    lines = [dict(common, qty=_fixed(paid), rate=_fixed(price))]
    if required > paid:
        # Only explicit free terms can produce a different approved quantity.
        # Never spread the paid price over all pieces or rely on row order.
        _need(d.get("spare_pricing") == "free", "请核实免费备品的约定。")
        lines[0]["is_free_item"] = 0
        lines.append(dict(common, qty=_fixed(required - paid), rate="0", price_list_rate="0", is_free_item=1))
    data.update(supplier=supplier, transaction_date=start, schedule_date=scheduled, terms=terms_text, items=lines)
    return data


def _link(link, doctype, submitted=False):
    reason = "请先核对 ERP 原单和当前提交状态，不能重复生成。"
    _need(isinstance(link, dict) and isinstance(link.get("data"), dict), reason)
    raw = link["data"]
    status = link.get("docstatus")
    _need(raw.get("doctype", doctype) == doctype and type(status) is int and status in (0, 1)
          and type(raw.get("docstatus", status)) is int and raw.get("docstatus", status) == status
          and not (status == 1 and raw.get("status") == "Draft")
          and raw.get("name", link.get("name")) == link.get("name")
          and raw.get("status") not in ("Cancelled", "Closed", "On Hold", "Stopped"), reason)
    _text(link.get("name"), reason)
    _need(not submitted or status == 1, "请先提交并回读前置 ERP 单据。")
    return raw


def _matched(link, proposed, doctype, *, submitted=False):
    raw = _link(link, doctype, submitted)
    reason = "ERP 原单与本单的往来单位、金额或明细不一致，请核对原单，勿重复生成。"
    for field in ("company", "currency", "customer", "supplier"):
        if field in proposed:
            _need(raw.get(field) == proposed[field], reason)
    for field in ("transaction_date", "delivery_date", "schedule_date", "posting_date", "terms", "po_no", "po_date"):
        if field in raw and field in proposed:
            _need(raw[field] == proposed[field], reason)
    _need(_number(raw.get("conversion_rate", 1), reason) == 1, reason)
    items = raw.get("items")
    _need(isinstance(items, list) and len(items) == len(proposed["items"]), reason)
    rows = {}
    for r in items:
        flag = r.get("is_free_item", 0)
        _need(flag in (0, 1, "0", "1"), reason)
        rows[r["item_code"], int(flag)] = r
    _need(len(rows) == len(items) and len({_text(r.get("name"), reason) for r in items}) == len(items), reason)
    total = Decimal(0)
    for item in proposed["items"]:
        free = item.get("is_free_item", 0)
        row = rows.get((item["item_code"], free))
        _need(row and all(row.get(k) == item[k] for k in ("uom", "warehouse")), reason)
        _need(_number(row.get("qty"), reason) == Decimal(item["qty"])
              and _number(row.get("rate"), reason, zero=bool(free)) == Decimal(item["rate"]), reason)
        if "amount" in row:
            _need(_number(row["amount"], reason, zero=bool(free)) == Decimal(item["qty"]) * Decimal(item["rate"]),
                  reason)
        _need(_number(row.get("conversion_factor", 1), reason) == 1, reason)
        for key in ("against_sales_order", "so_detail"):
            if key in item:
                _need(row.get(key) == item[key], reason)
        for key in ("delivery_date", "schedule_date"):
            if key in item and key in row:
                _need(row[key] == item[key], reason)
        total += Decimal(item["qty"]) * Decimal(item["rate"])
    _need(_number(raw.get("grand_total"), reason) == total, reason)
    return rows


def _production(s, step):
    """Only positive output of the last operation contributes finished stock."""
    stages = defaultdict(dict)
    qty_issue = "请核对各款末道工序的合格数量、抽检和装箱件数。"
    groups = s["groups"]
    for plan in groups.get("plan", ()):
        d = plan.details
        seq = _number(d.get("sequence"), qty_issue, whole=True)
        _need(seq not in stages[d["item"]], qty_issue)
        stages[d["item"]][seq] = plan
    quality = _latest(groups, "quality", "item")
    packs = _latest(groups, "pack", "item")
    outputs = defaultdict(list)
    needs = {}
    for row in groups.get("report", ()):
        outputs[str(row.details.get("plan"))].append(row)
    for item, design in s["items"].items():
        _need(stages[item] and item in quality and item in packs and not getattr(design, "pending", ""), qty_issue)
        checked, packed = quality[item], packs[item]
        _need(checked.details.get("decision") in ("通过", "复检通过") and checked.pk < step.pk
              and _number(checked.details.get("defects"), qty_issue, zero=True) == 0
              and packed.pk < step.pk and design.pk < min(checked.pk, packed.pk), qty_issue)
        qty = _number(design.details["qty"], qty_issue, whole=True)
        _need(_number(checked.details.get("checked"), qty_issue, whole=True) <= qty, qty_issue)
        per_box = _number(design.details.get("per_box"), qty_issue, whole=True)
        boxes = _number(packed.details.get("boxes"), qty_issue, whole=True)
        _need(boxes == (qty + per_box - 1) // per_box, qty_issue)
        final = stages[item][max(stages[item])]
        good, last_positive = Decimal(0), None
        for report in outputs[str(final.pk)]:
            amount = _number(report.details.get("good"), qty_issue, zero=True, whole=True)
            _need(final.pk < report.pk < checked.pk, qty_issue)
            if amount:
                last_positive = report.pk
                good += amount
        # Factory issues one aggregate entry per inspected style. An earlier
        # partial report or a later zero-output report cannot identify it.
        _need(last_positive and good == qty, qty_issue)
        key = f"produce:{last_positive}"
        _need(key not in needs, qty_issue)
        needs[key] = (item, qty)
    return needs


def _finished(stock, item, amount, cfg):
    reason = "请核对生产入库单的公司、成品、单位、仓库及合格数量。"
    _need(stock.get("company") == cfg["company"]
          and stock.get("purpose", "Manufacture") == "Manufacture", reason)
    if stock.get("fg_completed_qty") is not None and (stock.get("work_order") or Decimal(str(stock["fg_completed_qty"])) != 0):
        _need(_number(stock["fg_completed_qty"], reason) == amount, reason)
    if stock.get("to_warehouse"):
        _need(stock["to_warehouse"] == cfg["finished_warehouse"], reason)
    # The parent validates the dependency. Also compare every exposed output
    # field when the sanitized Stock Entry readback includes child rows.
    if "items" not in stock:
        return
    code = cfg["items"][item]
    rows = [r for r in stock["items"] if r.get("item_code") == code
            and r.get("is_finished_item", 1) in (1, "1")]
    _need(len(rows) == 1, reason)
    row = rows[0]
    _need(row.get("t_warehouse", row.get("warehouse")) == cfg["finished_warehouse"]
          and row.get("uom") == cfg["product_uoms"][item]
          and _number(row.get("qty"), reason) == amount, reason)


def _dispatch(s, cfg, links, step, sale, needs):
    _approved(s)
    _need(s.get("ready") is True and not s.get("pending_standard")
          and s.get("shipment") in ("已出运", "已交提单副本"),
          "请核对备料、生产、抽检、装箱和实际出运进度。")
    history = s["groups"]["ship"]
    stages = [r.details.get("stage") for r in history]
    required = ["已订舱", "已报关", "已出运"]
    _need(stages in (required, required + ["已交提单副本"]) and stages[-1] == s["shipment"],
          "请核对唯一的订舱、报关和实际出运记录。")
    reason = "请核对实际出运凭据、日期和前序进度。"
    days = [_day(r.details.get("day"), reason) for r in history]
    _need(days == sorted(days) and isinstance(step.details.get("ref"), str) and step.details["ref"].strip(), reason)
    production = _production(s, step)
    needs.extend(production)
    _need(sale and links.get("so"), "请先完成对应销售订单的核对、提交和回读。")
    rows = _matched(links["so"], sale, "Sales Order", submitted=True)
    dispatched = bool(links.get("dispatch") and links["dispatch"].get("docstatus") == 1)
    if not dispatched:
        remote_so = links["so"]["data"]
        _need(remote_so.get("status") not in ("Completed", "To Bill")
              and _number(remote_so.get("per_delivered", 0), "请核对已交比例。", zero=True) == 0,
              "销售订单已有交货，请核对原交货单，不能再整单发货。")
    _need(days[2] >= sale["transaction_date"], "出运日期早于销售日期，请核对原单。")
    data = _base(cfg, sale["currency"])
    data.update(customer=sale["customer"], posting_date=days[2], set_posting_time=1, items=[])
    for item in sale["items"]:
        row = rows[item["item_code"], 0]
        if not dispatched:
            _need(_number(row.get("delivered_qty", 0), "请核对 ERP 销售行已交数量。", zero=True) == 0,
                  "销售行已有交货数量，请核对原交货单，不能再整单发货。")
        line = {k: item[k] for k in ("item_code", "qty", "rate", "uom", "warehouse")}
        line.update(against_sales_order=links["so"]["name"], so_detail=row["name"])
        data["items"].append(line)
    seen = set()
    for key, (item, amount) in production.items():
        _need(links.get(key), "请先完成末道工序合格品入库并回读。")
        stock = _link(links[key], "Stock Entry", submitted=True)
        _need(links[key]["name"] not in seen, "多条日报指向同一入库单，请先核对。")
        seen.add(links[key]["name"])
        _finished(stock, item, amount, cfg)
    return data


def plans(order, snapshot, cfg, links):
    """Return stable, order-scoped proposals under ERP-CONTRACT v1."""
    groups = snapshot.get("groups", {})
    proposals = []
    scoped = all(getattr(row, "order_id", order.pk) == order.pk
                 for rows in groups.values() for row in rows or ())
    scoped = scoped and all(getattr(row, "order_id", order.pk) == order.pk
                            for kind in ("items", "materials") for row in snapshot.get(kind, {}).values())

    def propose(key, step, doctype, label, builder, requires=None):
        plan = dict(key=key, source=step.pk, doctype=doctype, label=label,
                    payload={}, requires=requires if requires is not None else [], reason="")
        proposals.append(plan)
        try:
            with localcontext() as ctx:
                ctx.prec = 64
                _need(scoped, "记录不属于本单，请重新选择。")
                payload = builder()
                if key in links:
                    _matched(links[key], payload, doctype)
                plan["payload"] = payload
        except _Review as exc:
            plan["reason"] = str(exc)
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
            plan["reason"] = "本单原始记录、映射或 ERP 回读字段不完整，请先核对。"
        return plan["payload"]

    contract = _last(groups, "contract")
    sales = None
    if contract:
        sales = propose("so", contract, "Sales Order", "销售订单", lambda: _sale(order, snapshot, cfg, contract))
    # Reconcile a supplier's agreement once per planning call, never across revisions.
    agreements = {}
    for row in snapshot.get("materials", {}).values():
        propose(f"po:{row.pk}", row, "Purchase Order", f"物料采购单 · 记录 {row.pk}",
                lambda: _purchase(snapshot, cfg, links, row, agreements))
    departure = next((r for r in groups.get("ship", ()) if isinstance(r.details, dict)
                      and r.details.get("stage") == "已出运"), None)
    if departure:
        needs = ["so"]
        propose("dispatch", departure, "Delivery Note", "实际出运交货单",
                lambda: _dispatch(snapshot, cfg, links, departure, sales, needs), needs)
    return proposals
