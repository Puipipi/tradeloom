"""Pure ERPNext v16 read-back checks. Compare the full document before projecting.

The caller owns site/role authorization, document identity, posting state and
idempotency across documents. A projection is a link/display view, never proof.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext


_BUY = {"Purchase Order", "Purchase Receipt", "Purchase Invoice"}
_SELL = {"Sales Order", "Delivery Note", "Sales Invoice"}
_INVOICES = {"Purchase Invoice", "Sales Invoice"}
_RETURNS = _INVOICES | {"Purchase Receipt", "Delivery Note"}
_INVOICE_ROW = {"Sales Invoice": "sales_invoice_item", "Purchase Invoice": "purchase_invoice_item"}
_BILLING_FLAGS = {
    "Sales Invoice": {"update_billed_amount_in_sales_order", "update_billed_amount_in_delivery_note"},
    "Purchase Invoice": {"update_billed_amount_in_purchase_order", "update_billed_amount_in_purchase_receipt"},
}
_CREDIT_FLAGS = {"update_outstanding_for_self", "update_stock", "allocate_advances_automatically",
                 "disable_rounded_total"}
_STOCK, _PAY = "Stock Entry", "Payment Entry"
_SUPPORTED = _BUY | _SELL | {"Quotation", _STOCK, _PAY}
_LINKS = set("""
    sales_order so_detail against_sales_order prevdoc_docname prevdoc_detail_docname
    quotation quotation_item purchase_order purchase_order_item po_detail
    purchase_receipt purchase_receipt_item pr_detail delivery_note dn_detail
    delivery_note_item sales_invoice sales_invoice_item si_detail purchase_invoice
    purchase_invoice_item pi_detail against_sales_invoice against_purchase_invoice
    return_against_item material_request material_request_item work_order job_card
    stock_entry stock_entry_detail subcontracting_order subcontracting_order_item
""".split())
_FLAGS = set("""
    is_return is_opening_entry is_finished_item is_scrap_item
    is_free_item included_in_print_rate is_paid is_pos is_subcontracted
    allow_zero_valuation_rate set_basic_rate_manually ignore_pricing_rule
    is_reverse_charge is_internal_customer is_internal_supplier is_advance
    set_posting_time from_bom custom_remarks from_wip_warehouse skip_transfer
""".split()).union(_CREDIT_FLAGS, *_BILLING_FLAGS.values())
_NUMBERS = set("""
    docstatus advance_paid material_transferred_for_manufacturing completed_qty produced_qty
    idx qty stock_qty transfer_qty received_qty rejected_qty returned_qty billed_qty
    delivered_qty ordered_qty actual_qty consumed_qty conversion_factor rate price_list_rate
    basic_rate valuation_rate amount basic_amount net_rate net_amount base_amount base_rate
    total_qty total net_total base_total base_net_total grand_total base_grand_total
    total_taxes_and_charges base_total_taxes_and_charges total_additional_costs
    total_incoming_value total_outgoing_value value_difference additional_cost
    rounded_total base_rounded_total rounding_adjustment discount_amount
    additional_discount_percentage discount_percentage tax_amount
    tax_amount_after_discount_amount row_id total_taxes_and_charges_added
    total_taxes_and_charges_deducted write_off_amount paid_amount received_amount
    total_allocated_amount base_total_allocated_amount unallocated_amount allocated_amount outstanding_amount
    difference_amount source_exchange_rate target_exchange_rate conversion_rate
    plc_conversion_rate exchange_rate base_paid_amount base_received_amount
    invoice_portion payment_amount advance_amount total_advance per_billed per_received
    per_delivered billed_amt fg_completed_qty stock_uom_rate commission_rate
    total_commission total_amount paid_amount_after_tax received_amount_after_tax
""".split())
_TABLES = {
    "items": "明细", "taxes": "税费", "additional_costs": "附加费用",
    "references": "核销", "deductions": "扣款", "advances": "预付款",
    "payments": "付款", "payment_schedule": "付款计划",
}
_LABELS = {
    "company": "公司", "currency": "币种", "customer": "客户", "supplier": "供应商",
    "party": "往来单位", "party_type": "往来单位类型", "party_name": "报价对象",
    "warehouse": "仓库", "item_code": "物料编码", "uom": "单位", "qty": "数量",
    "rate": "单价或费率", "amount": "金额", "grand_total": "含税总额",
    "tax_amount": "税费金额", "paid_amount": "付款金额", "received_amount": "收款金额",
    "payment_type": "收付款方向", "allocated_amount": "核销金额",
    "paid_from": "转出账户", "paid_to": "转入账户", "return_against": "退货原单",
    "s_warehouse": "来源仓库", "t_warehouse": "目标仓库", "basic_rate": "基本单价",
    "stock_qty": "库存数量", "stock_uom": "库存单位", "conversion_factor": "换算系数",
}


class _Mismatch(ValueError):
    pass


def _require(ok, message):
    if not ok:
        raise _Mismatch(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    if type(value) not in (int, float, str, Decimal):
        raise _Mismatch("单据数值缺失或格式有误")
    raw = str(value)
    _require(len(raw) <= 80 and raw.isascii() and "_" not in raw, "单据数值格式有误")
    try:
        n = Decimal(raw)
    except InvalidOperation:
        raise _Mismatch("单据数值格式有误") from None
    _require(n.is_finite() and n.adjusted() <= 32 and n.as_tuple().exponent >= -32,
             "单据数值超出核对范围")
    return n


def _flag(value):
    if value in (None, "", False, "0"):
        return 0
    if value in (True, "1"):
        return 1
    raise _Mismatch("单据标志无效")


def _scalar(key, value):
    if key in _FLAGS:
        return _flag(value)
    if value is None or value == "":
        return None
    if key in _NUMBERS:
        return _number(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    _require(isinstance(value, str), "单据字段格式有误")
    return value


def _compare(want, got, where, *, tables=False):
    for key, value in want.items():
        if tables and key in _TABLES:
            continue
        # Field names from unknown inputs and values must never enter diagnostics.
        label = _LABELS.get(key, "关联单据" if key in _LINKS else "业务字段")
        _require(_scalar(key, value) == _scalar(key, got.get(key)), f"{where}的{label}不一致")


def _rows(doc, key):
    rows = doc.get(key)
    if rows is None:
        return []
    _require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
             f"{_TABLES[key]}格式有误")
    return rows


def _check_rows(kind, doc, key, rows):
    seen, positions = set(), set()
    for i, row in enumerate(rows, 1):
        name = row.get("name")
        if name is not None or key == "items":
            _require(_text(name) and name not in seen, f"{_TABLES[key]}行标识缺失或重复")
            seen.add(name)
        if "idx" in row:
            idx = _number(row["idx"])
            _require(idx == idx.to_integral_value() and idx > 0 and idx not in positions, "明细行号无效或重复")
            positions.add(idx)
            if key == "taxes":
                _require(idx == i, "税费计算顺序不一致")
        for field, expected in (("parent", doc["name"]), ("parenttype", kind),
                                ("parentfield", key)):
            if field in row and expected:
                _require(row[field] == expected, "明细归属不一致")
        if "docstatus" in row:
            _require(_number(row["docstatus"]) == _number(doc["docstatus"]), "明细单据状态不一致")


def _match(want, got, key, identity):
    """Match by stable source identity, never the first matching SKU or its price."""
    def index(rows):
        result = {}
        for row in rows:
            token = identity(row)
            _require(token not in result, f"{_TABLES[key]}重复，无法唯一核对")
            result[token] = row
        return result

    planned, remote = index(want), index(got)
    _require(planned.keys() == remote.keys(), f"{_TABLES[key]}的来源或关联对象不一致")
    return [(row, remote[token]) for token, row in planned.items()]


def _no_extra(row, actual, keys, where):
    for key in keys:
        if key not in row and actual.get(key) not in (None, ""):
            _require(_number(actual[key]) == 0, f"{where}有未确认的金额或数量")


def _derived(row, key, value, *, required=False):
    if required or row.get(key) not in (None, ""):
        _require(_number(row.get(key)) == value, f"{_LABELS.get(key, '单据合计或换算值')}与明细不符")


def _linked(row, actual):
    for key in _LINKS:
        if row.get(key) or actual.get(key):
            _require(_text(row.get(key)) and row[key] == actual.get(key), "关联单据或来源行不一致")


def _warehouse(row, doc, field, default):
    return row.get(field) or doc.get(default) or None


def _stock_locations(row, doc):
    use_from = use_to = True
    if (doc.get("purpose") or doc.get("stock_entry_type")) == "Manufacture":
        use_to = bool(_flag(row.get("is_finished_item")) or _flag(row.get("is_scrap_item")))
        use_from = not use_to
    return (row.get("s_warehouse") or (doc.get("from_warehouse") if use_from else None) or None,
            row.get("t_warehouse") or (doc.get("to_warehouse") if use_to else None) or None)


def _movement(row, doc, purpose):
    src, dst = _stock_locations(row, doc)
    finished, scrap = _flag(row.get("is_finished_item")), _flag(row.get("is_scrap_item"))
    _require(not (finished and scrap), "成品与废料标记冲突")
    if purpose == "Manufacture":
        direction = (False, True) if finished or scrap else (True, False)
    else:
        _require(not finished and not scrap, "库存移动含未确认的生产行")
        direction = {
            "Material Receipt": (False, True), "Material Issue": (True, False),
            "Material Transfer": (True, True), "Material Transfer for Manufacture": (True, True),
        }.get(purpose)
    _require(direction == (_text(src), _text(dst)) and src != dst, "库存移动方向或仓库有误")
    return src, dst, finished, scrap


def _items(kind, expected, actual, pairs, returned):
    total = quantity = Decimal(0)
    purpose = None
    if kind == _STOCK:
        purpose = expected.get("purpose") or expected.get("stock_entry_type")
        _require(_text(purpose) and purpose == (actual.get("purpose") or actual.get("stock_entry_type")),
                 "库存移动用途不一致")
        _require((actual.get("stock_entry_type") or purpose) == (expected.get("stock_entry_type") or purpose),
                 "库存单据类型不一致")
        _require((actual.get("bom_no") or None) == (expected.get("bom_no") or None)
                 and _flag(expected.get("from_bom")) == _flag(actual.get("from_bom"))
                 and (not _flag(actual.get("from_bom")) or _text(expected.get("bom_no"))),
                 "库存单物料清单或用料依据不一致")
        if purpose == "Manufacture":
            flags = [_flag(r.get("is_finished_item")) for r, _ in pairs]
            _require(sum(flags) == 1 and any(not f and not _flag(r.get("is_scrap_item"))
                                             for f, (r, _) in zip(flags, pairs)), "生产单缺少明确的投入或成品")
    for i, (row, got) in enumerate(pairs, 1):
        where = f"第{i}行"
        _require(_text(row.get("item_code")) and _text(row.get("uom")), f"{where}缺少物料或单位")
        _compare(row, got, where)
        _linked(row, got)
        for key in ("serial_no", "serial_and_batch_bundle"):
            _require((row.get(key) or None) == (got.get(key) or None), f"{where}序列号或批次来源不一致")
        qty = _number(row.get("qty"))
        _require(qty < 0 if returned else qty > 0, f"{where}数量方向有误")
        quantity += qty
        factor = _number(row.get("conversion_factor", 1))
        _require(factor > 0 and _number(got.get("conversion_factor", 1)) == factor,
                 f"{where}单位换算不一致")
        if got.get("stock_uom") and "stock_uom" not in row and factor == 1:
            _require(got["stock_uom"] == row["uom"], f"{where}库存单位未经确认")
        _derived(got, "stock_qty", qty * factor)
        _derived(got, "transfer_qty", qty * factor)
        _no_extra(row, got, ("discount_amount", "discount_percentage", "rejected_qty"), where)
        for key in ("is_free_item", "allow_zero_valuation_rate"):
            _require(_flag(row.get(key)) == _flag(got.get(key)), f"{where}免费或零估值标记不一致")
        if kind == _STOCK:
            _require(_movement(row, expected, purpose) == _movement(got, actual, purpose),
                     f"{where}出入库方向不一致")
            # Actual stock rows must carry their own locations after ERP defaulting.
            _require(_stock_locations(got, {}) == _stock_locations(row, expected), f"{where}仓库缺失")
            continue
        warehouse = _warehouse(row, expected, "warehouse", "set_warehouse")
        if warehouse or kind in ("Delivery Note", "Purchase Receipt"):
            _require(_text(warehouse) and got.get("warehouse") == warehouse, f"{where}仓库未确认")
        if kind == "Purchase Receipt":
            rejected = _number(row.get("rejected_qty", 0))
            _require(rejected >= 0 and (not rejected or _text(row.get("rejected_warehouse"))),
                     f"{where}拒收数量或仓库有误")
            _derived(got, "received_qty", qty + rejected)
        rate = _number(row.get("rate"))
        _require(rate >= 0 and (not _flag(row.get("is_free_item")) or rate == 0), f"{where}单价有误")
        amount = qty * rate
        _derived(got, "amount", amount)
        total += amount
    if kind != _STOCK:
        _derived(actual, "total_qty", quantity)
        _derived(actual, "total", total)
    return total


def _stock_amounts(actual, tables):
    """Cross-check ERP-derived valuation without inventing an unquoted rate."""
    costs = sum(_number(row["amount"]) for row, _ in tables["additional_costs"])
    _derived(actual, "total_additional_costs", costs)
    incoming = outgoing = allocated = Decimal(0)
    for _, row in tables["items"]:
        extra = _number(row.get("additional_cost") or 0)
        allocated += extra
        if row.get("basic_rate") not in (None, ""):
            rate = _number(row["basic_rate"])
            _require(rate >= 0, "库存基本单价有误")
            basic = rate * _number(row["qty"]) * _number(row.get("conversion_factor", 1))
            _derived(row, "basic_amount", basic)
        else:
            basic = _number(row.get("basic_amount", 0))
        _derived(row, "amount", basic + extra)
        if row.get("s_warehouse"):
            outgoing += basic
        if row.get("t_warehouse"):
            incoming += basic + extra
    if any("additional_cost" in row for _, row in tables["items"]):
        _require(allocated == costs, "库存分摊金额与附加费用不符")
    _derived(actual, "total_incoming_value", incoming)
    _derived(actual, "total_outgoing_value", outgoing)
    _derived(actual, "value_difference", incoming - outgoing)


def _taxes(pairs, basis, qty):
    """Ordered taxes. Compound or inclusive calculations need confirmed amounts."""
    effect = Decimal(0)
    inclusive = False
    for i, (row, got) in enumerate(pairs, 1):
        where = f"第{i}项税费"
        _compare(row, got, where)
        charge = row.get("charge_type")
        sign = row.get("add_deduct_tax") or "Add"
        category = row.get("category") or "Total"
        included = _flag(row.get("included_in_print_rate"))
        _require(_text(row.get("account_head")) and _text(charge)
                 and sign in ("Add", "Deduct") and sign == (got.get("add_deduct_tax") or "Add")
                 and category == (got.get("category") or "Total")
                 and included == _flag(got.get("included_in_print_rate")), f"{where}计费方式不一致")
        compound = charge in ("On Previous Row Amount", "On Previous Row Total")
        _require(compound or charge in ("Actual", "On Net Total", "On Paid Amount", "On Item Quantity"),
                 f"{where}计费依据不受支持")
        _require(category in ("Total", "Valuation", "Valuation and Total"), f"{where}计费类别不受支持")
        if compound:
            index = _number(row.get("row_id"))
            _require(index == index.to_integral_value() and 1 <= index < i, f"{where}引用行无效")
        rate = _number(row.get("rate")) if charge != "Actual" else None
        if charge == "Actual" or included or compound:
            amount = _number(row.get("tax_amount"))
        else:
            amount = rate * qty if charge == "On Item Quantity" else rate * basis / 100
        _derived(got, "tax_amount", amount, required=True)
        if "tax_amount_after_discount_amount" not in row:
            _derived(got, "tax_amount_after_discount_amount", amount)
        if category != "Valuation":
            effect += amount if sign == "Add" else -amount
        inclusive |= bool(included)
    return effect, inclusive


def _commercial(expected, actual, total, taxes):
    discount = _number(expected.get("discount_amount", 0))
    qty = sum(_number(row["qty"]) for row in expected["items"])
    tax, inclusive = _taxes(taxes, total, qty)
    if inclusive or discount or _number(expected.get("additional_discount_percentage", 0)):
        _require("grand_total" in expected and "net_total" in expected,
                 "含税价或整单折扣需确认净额与含税总额")
        net = _number(expected["net_total"])
        _require(sum(_number(row.get("net_amount")) for row in actual["items"]) == net,
                 "折扣或含税明细的净额与单据不符")
    else:
        net = total
        _derived(actual, "net_total", total)
        for row in actual["items"]:
            _derived(row, "net_amount", _number(row["rate"]) * _number(row["qty"]))
    _derived(actual, "total_taxes_and_charges", tax)
    _derived(actual, "grand_total", net + tax, required=True)
    fx = _number(expected.get("conversion_rate", 1))
    _require(fx > 0 and _number(actual.get("conversion_rate", 1)) == fx, "单据汇率不一致")
    for row in actual["items"]:
        rate = _number(row["rate"]) * fx
        _derived(row, "base_rate", rate)
        _derived(row, "base_amount", _number(row["qty"]) * rate)
    if actual.get("outstanding_amount") not in (None, ""):
        _number(actual["outstanding_amount"])  # May reflect subsequent settlements.
    grand = net + tax
    _derived(actual, "base_grand_total", grand * fx)
    _derived(actual, "base_total", total * fx)
    _derived(actual, "base_net_total", net * fx)
    _derived(actual, "base_total_taxes_and_charges", tax * fx)
    # Rounding can legitimately change the payable amount, never the gross.
    rounded = actual.get("rounded_total")
    if rounded not in (None, "") and not _flag(actual.get("disable_rounded_total")):
        rounded = _number(rounded)
        if "rounded_total" not in expected and rounded != grand:
            _require(rounded == rounded.to_integral_value() and abs(rounded - grand) <= Decimal("0.5"),
                     "取整金额与含税总额不符")
        _derived(actual, "rounding_adjustment", rounded - grand)
    else:
        _no_extra(expected, actual, ("rounding_adjustment",), "单据")
        rounded = grand
    schedule = _rows(actual, "payment_schedule")
    if schedule:
        due = sum(_number(row.get("payment_amount")) for row in schedule)
        _require(due in (grand, rounded), "付款计划金额与单据不符")
    return rounded or grand


def _invoice_return(kind, expected, actual, payable):
    """Check basis separately from a balance that may change after submission."""
    _require(actual["name"] != actual["return_against"], "红字发票不能引用自身")
    _require(_number(actual["grand_total"]) < 0 and payable < 0, "红字发票金额必须为负数")
    if _flag(actual.get("disable_rounded_total")) and actual.get("rounded_total") not in (None, ""):
        _require(_number(actual["rounded_total"]) in (0, payable), "红字发票取整金额不符")
    source = _INVOICE_ROW[kind]
    rows = actual["items"]
    draft = _number(actual["docstatus"]) == 0
    # Older delivery/receipt-based draft comparisons did not specify a ledger
    # mode or invoice row. Never extend that tolerance to a submitted return.
    if (draft and "update_outstanding_for_self" not in expected
            and "update_outstanding_for_self" not in actual and not any(r.get(source) for r in rows)):
        document, detail = (("delivery_note", "dn_detail") if kind == "Sales Invoice"
                            else ("purchase_receipt", "pr_detail"))
        _require(all(_text(r.get(document)) and _text(r.get(detail)) for r in rows),
                 "草稿缺少原始交付或收货明细")
        return

    # _items has already compared each link against the exact planned row.
    names = {row["name"] for row in rows}
    seen = set()
    for row in rows:
        line = row.get(source)
        _require(_text(line) and line not in names and line not in seen, "红字发票原明细缺失、自引用或重复")
        seen.add(line)
    for key in _CREDIT_FLAGS | _BILLING_FLAGS[kind]:
        if key in expected:
            _require(expected[key] not in (None, "") and actual.get(key) not in (None, ""),
                     "红字发票缺少已确认的结算或计费标志")
    # ERPNext defaults to a separate outstanding balance. Never accept a
    # silent switch to reducing the original invoice, or the reverse.
    own = _flag(expected.get("update_outstanding_for_self", 1))
    _require(own == _flag(actual.get("update_outstanding_for_self")), "红字发票余额归属不一致")
    if not draft or actual.get("outstanding_amount") not in (None, ""):
        balance = _number(actual.get("outstanding_amount"))
        _require(payable <= balance <= 0 if own else balance == 0, "红字发票未结余额与金额或归属不符")


def _credit_allocations(rows):
    """Several payment terms can draw from one credit. Its balance can change."""
    faces = {_number(row["total_amount"]) for row in rows if row.get("total_amount") not in (None, "")}
    _require(len(faces) <= 1, "同一红字发票的核销依据不一致")
    face = next(iter(faces), None)
    drawn = sum(_number(row["allocated_amount"]) for row in rows)
    _require(face is None or face <= drawn, "核销金额超过红字发票金额")
    for row in rows:
        if row.get("outstanding_amount") not in (None, ""):
            balance = _number(row["outstanding_amount"])
            _require(balance <= 0 and (face is None or balance >= face), "红字核销的未结余额有误")


def _payment(expected, actual, tables):
    direction = expected.get("payment_type")
    _require(direction in ("Receive", "Pay") and expected.get("party_type") in ("Customer", "Supplier")
             and all(_text(expected.get(k)) for k in ("party", "paid_from", "paid_to"))
             and expected["paid_from"] != expected["paid_to"], "请确认收付款方向、往来单位和账户")
    paid, received = (_number(expected.get(k)) for k in ("paid_amount", "received_amount"))
    _require(paid > 0 and received > 0, "收付款金额必须为正数")
    base_amounts = []
    for key, amount, base in (("source_exchange_rate", paid, "base_paid_amount"),
                              ("target_exchange_rate", received, "base_received_amount")):
        rate = _number(expected.get(key, 1))
        _require(rate > 0 and _number(actual.get(key, 1)) == rate, "收付款汇率不一致")
        _derived(actual, base, amount * rate)
        base_amounts.append(amount * rate)
    if actual.get("paid_from_account_currency") != actual.get("paid_to_account_currency"):
        _require(all(_text(expected.get(k)) for k in ("paid_from_account_currency",
                                                       "paid_to_account_currency")),
                 "跨币种收付款需确认双方账户币种")
    customer = expected["party_type"] == "Customer"
    permitted = ("Sales Order", "Sales Invoice") if customer else ("Purchase Order", "Purchase Invoice")
    refund = (direction == "Pay") == customer
    allocated = Decimal(0)
    credits = {}
    positive_invoices = set()
    for row, got in tables["references"]:
        _require(row.get("reference_doctype") in permitted and _text(row.get("reference_name")),
                 "缺少核销单据或编号")
        _compare(row, got, "核销明细")
        amount = _number(row.get("allocated_amount"))
        _require(amount != 0, "核销金额不能为零")
        if amount < 0:
            _require(row["reference_doctype"] == permitted[1], "负数核销必须关联对应的红字发票")
            _require((row.get("payment_request") or None) == (got.get("payment_request") or None),
                     "红字核销的付款请求不一致")
            credits.setdefault(row["reference_name"], []).append(got)
        elif row["reference_doctype"] in _INVOICES:
            positive_invoices.add(row["reference_name"])
            if got.get("total_amount") not in (None, ""):
                _require(_number(got["total_amount"]) > 0, "红字发票不能按正数核销")
        allocated += amount
    _require(positive_invoices.isdisjoint(credits), "同一发票的核销方向不一致")
    for rows in credits.values():
        _credit_allocations(rows)
    if tables["references"]:
        _require(allocated < 0 if refund else allocated >= 0, "核销金额方向与往来单位不符")
    # ERPNext v16 keeps signed allocations per row and absolute header totals.
    _derived(actual, "total_allocated_amount", abs(allocated))
    party_rate = "source_exchange_rate" if direction == "Receive" else "target_exchange_rate"
    if _number(expected.get(party_rate, 1)) == 1:
        _derived(actual, "base_total_allocated_amount", abs(allocated))
    _no_extra(expected, actual, ("difference_amount",), "收付款")
    amount = paid if direction == "Receive" else received
    tax, _ = _taxes(tables["taxes"], paid, 0)
    _derived(actual, "total_taxes_and_charges", tax)
    if not tables["deductions"] and not tables["taxes"]:
        _require(base_amounts[0] == base_amounts[1], "收付款本币金额不平衡")
        # Refund references may carry negative allocations.
        _require(abs(allocated) <= amount, "核销金额超过收付款金额")
        _derived(actual, "unallocated_amount", amount - abs(allocated))


def _tables(kind, expected, actual):
    tables = {}
    for key in _TABLES:
        want, got = _rows(expected, key), _rows(actual, key)
        _check_rows(kind, actual, key, got)
        if key == "payment_schedule" and key not in expected:
            continue  # ERP generates a schedule from its payment terms.
        _require(len(want) == len(got), f"{_TABLES[key]}行数不一致")
        if key == "items":
            _require(bool(want) == (kind != _PAY), "单据明细缺失或多余")

            # A non-stock invoice may inherit an item-master warehouse. If the
            # plan specifies one, compare it. Stock-moving invoices never pass.
            check_warehouse = (kind not in _INVOICES or expected.get("set_warehouse")
                               or any(r.get("warehouse") for r in want))

            def identity(row):
                links = tuple((k, row[k]) for k in sorted(_LINKS) if row.get(k))
                warehouse = _warehouse(row, expected, "warehouse", "set_warehouse")
                return (row.get("item_code"), links, row.get("batch_no") or None,
                        warehouse if check_warehouse else None, _flag(row.get("is_free_item")),
                        *_stock_locations(row, expected),
                        _flag(row.get("is_finished_item")), _flag(row.get("is_scrap_item")))
            tables[key] = _match(want, got, key, identity)
        elif key == "references":
            tables[key] = _match(want, got, key, lambda r: (
                r.get("reference_doctype"), r.get("reference_name"), r.get("payment_term") or None))
        else:
            tables[key] = list(zip(want, got))
        if key not in ("items", "taxes", "references"):
            for row, remote in tables[key]:
                _compare(row, remote, _TABLES[key])
                if key in ("deductions", "additional_costs"):
                    account = "account" if key == "deductions" else "expense_account"
                    _require(_text(row.get(account)), "请确认费用科目")
                    _number(row.get("amount"))
                if key == "advances":
                    _require(_text(row.get("reference_name")), "请确认预付款来源")
                    _number(row.get("allocated_amount"))
                if key == "payments":
                    _require(_text(row.get("mode_of_payment")), "请确认付款方式")
                    _number(row.get("amount"))
    return tables


def _verify(kind, expected, actual, company):
    _require(kind in _SUPPORTED and isinstance(expected, dict) and isinstance(actual, dict),
             "单据类型或数据格式不受支持")
    _require(_text(company) and expected.get("company", company) == actual.get("company") == company,
             "公司不一致")
    _require(actual.get("doctype", kind) == kind and _text(actual.get("name")), "单据类型或编号不符")
    _require(_number(actual.get("docstatus")) in (0, 1) and not _flag(actual.get("is_cancelled"))
             and str(actual.get("status")).strip().casefold() not in
             ("cancelled", "canceled", "已取消", "已作废"), "单据已取消或状态无效")
    _require(not (_number(actual["docstatus"]) == 1 and actual.get("status") == "Draft"),
             "已提交单据仍标为草稿，请重新核对")
    _require(not any(k in expected for k in ("doctype", "name", "docstatus")), "待核对数据含系统标识")
    _require(not actual.get("packed_items") and not actual.get("supplied_items"),
             "组合商品或委外发料需单独核对")
    _require(actual.get("is_opening") in (None, "", 0, "0", "No"), "期初单据需单独核对")
    _compare(expected, actual, "单据", tables=True)
    _linked(expected, actual)
    _no_extra(expected, actual, ("discount_amount", "additional_discount_percentage", "write_off_amount",
                                 "total_advance", "total_commission"), "单据")
    for key in ("is_pos", "is_paid", "is_subcontracted"):
        _require(_flag(expected.get(key)) == _flag(actual.get(key)), "单据结算或委外方式不一致")
    returned = _flag(expected.get("is_return"))
    _require(returned == _flag(actual.get("is_return")) and
             (not returned or (kind in _RETURNS and _text(expected.get("return_against"))))
             and bool(actual.get("return_against")) == bool(returned), "退货方向或原单不一致")
    if kind in _INVOICES:
        _require(not _flag(actual.get("update_stock")), "发票不能重复更新库存")
    tables = _tables(kind, expected, actual)
    if kind == _PAY:
        _payment(expected, actual, tables)
        return
    _require(not tables["references"] and not tables["deductions"], "非收付款单含核销或扣款")
    _no_extra(expected, actual, ("paid_amount",), "单据")
    if kind != _STOCK:
        party = "supplier" if kind in _BUY else "customer" if kind in _SELL else "party_name"
        _require(_text(expected.get(party)) and _text(expected.get("currency")), "请确认交易对象与币种")
        if kind == "Quotation":
            _require(_text(expected.get("quotation_to")), "请确认报价对象类型")
    total = _items(kind, expected, actual, tables["items"], returned)
    if kind != _STOCK:
        payable = _commercial(expected, actual, total, tables["taxes"])
        if returned and kind in _INVOICES:
            _invoice_return(kind, expected, actual, payable)
    else:
        _require(not tables["taxes"], "库存单税费方式不受支持")
        _stock_amounts(actual, tables)


def verify(doctype, expected, actual, *, company) -> list[str]:
    """Return the first actionable discrepancy. Never use projected data as input."""
    try:
        with localcontext() as ctx:
            ctx.prec = 224
            _verify(doctype, expected, actual, company)
    except _Mismatch as exc:
        return [str(exc)]
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return ["单据数据不完整或格式有误，请重新核对"]
    return []


_COMMON = {"name", "modified", "status", "docstatus", "company", "currency", "posting_date"}
_TRADE = set("""
    transaction_date delivery_date schedule_date due_date valid_till is_return
    return_against returned_qty update_stock total_qty total net_total grand_total base_grand_total
    rounded_total total_taxes_and_charges outstanding_amount conversion_rate
    per_received per_delivered per_billed set_warehouse discount_amount additional_discount_percentage
""".split())
_STOCK_FIELDS = set("""
    purpose stock_entry_type from_warehouse to_warehouse work_order fg_completed_qty bom_no from_bom
    total_incoming_value total_outgoing_value total_additional_costs
""".split())
_PAYMENT_FIELDS = set("""
    payment_type party_type party paid_from paid_to paid_from_account_currency
    paid_to_account_currency mode_of_payment paid_amount received_amount
    total_allocated_amount base_total_allocated_amount unallocated_amount difference_amount
    reference_no reference_date
""".split())
_ITEM_FIELDS = _LINKS | set("""
    name idx item_code item_name qty stock_qty uom stock_uom conversion_factor
    rate amount net_amount warehouse received_qty rejected_qty rejected_warehouse
    ordered_qty returned_qty delivered_qty billed_qty billed_amt schedule_date
    delivery_date is_finished_item is_scrap_item s_warehouse t_warehouse
    transfer_qty basic_rate basic_amount batch_no is_free_item discount_amount discount_percentage
""".split())
_REFERENCE_FIELDS = set("""
    name reference_doctype reference_name payment_term total_amount
    outstanding_amount allocated_amount
""".split())


_TAX_FIELDS = set("""
    charge_type account_head rate tax_amount included_in_print_rate category
    add_deduct_tax row_id tax_amount_after_discount_amount
""".split())
_WORK_ORDER_FIELDS = set("""
    production_item stock_uom bom_no qty produced_qty fg_warehouse wip_warehouse
    skip_transfer from_wip_warehouse material_transferred_for_manufacturing
""".split())


def _view(row, fields):
    view = {}
    for key in sorted(fields.intersection(row)):
        if row[key] in (None, ""):
            continue
        value = _scalar(key, row[key])
        if key == "docstatus":
            value = _number(row[key])
            _require(value in (0, 1, 2), "单据状态无效")
            value = int(value)
        elif isinstance(value, Decimal):
            value = format(value, "f")
        view[key] = value
    return view


def project(doctype, actual) -> dict:
    """Return only typed display/link values. Malformed documents yield no link."""
    try:
        if (doctype not in _SUPPORTED | {"Work Order"} or not isinstance(actual, dict)
                or not _text(actual.get("company")) or actual.get("docstatus") in (None, "")
                or actual.get("doctype", doctype) != doctype or not _text(actual.get("name"))):
            return {}
        fields = _COMMON
        if doctype == "Work Order":
            # Factory may consume an existing WO. This grants no creation or
            # matching support. Never turn an absent operations list into [].
            view = _view(actual, fields | _WORK_ORDER_FIELDS)
            for key, columns in (("operations", {"status", "completed_qty"}),
                                 ("required_items", {"item_code", "stock_uom", "consumed_qty"})):
                rows = actual.get(key)
                if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                    return {}
                view[key] = [_view(r, columns) for r in rows]
            return view
        if doctype == _STOCK:
            fields = fields | _STOCK_FIELDS
        elif doctype == _PAY:
            fields = fields | _PAYMENT_FIELDS
        else:
            party = ({"supplier"} if doctype in _BUY else {"customer"} if doctype in _SELL
                     else {"party_name", "quotation_to"})
            fields = fields | _TRADE | party
            if doctype in _INVOICES and _flag(actual.get("is_return")):
                fields |= _CREDIT_FLAGS | _BILLING_FLAGS[doctype]
            if doctype == "Sales Invoice":
                fields |= {"debit_to"}
            elif doctype == "Purchase Invoice":
                fields |= {"credit_to", "bill_no", "bill_date"}
            elif doctype in ("Purchase Order", "Sales Order"):
                fields |= {"advance_paid"}
                if doctype == "Sales Order":
                    fields |= {"po_no", "po_date"}
        view = _view(actual, fields)
        key, child = ("references", _REFERENCE_FIELDS) if doctype == _PAY else ("items", _ITEM_FIELDS)
        if doctype in _INVOICES:
            account = "income_account" if doctype == "Sales Invoice" else "expense_account"
            child = child | {account, "cost_center"}
        for extra, columns in (("taxes", _TAX_FIELDS), ("deductions", {"account", "amount"})):
            if extra in actual and (doctype == _PAY or (extra == "taxes" and doctype != _STOCK)):
                parts = _rows(actual, extra)
                _check_rows(doctype, actual, extra, parts)
                view[extra] = [_view(row, columns) for row in parts]
        rows = _rows(actual, key)
        if key == "items" and not rows:
            return {}
        _check_rows(doctype, actual, key, rows)
        for row in rows:
            if key == "items":
                _require(_text(row.get("item_code")) and _text(row.get("uom")), "明细缺少物料或单位")
                _number(row.get("qty"))
            else:
                _require(_text(row.get("reference_doctype")) and _text(row.get("reference_name")),
                         "核销明细缺少来源")
                _number(row.get("allocated_amount"))
        view[key] = [_view(r, child) for r in rows]
        return view
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return {}
