"""Owner-only, revision-specific export of confirmed packing information."""
from decimal import Decimal
from io import BytesIO

from django.core.exceptions import ValidationError
from django.http import HttpResponse

from .trade_packing import carton_marks, carton_measurements, carton_range_issue


def confirmed_lines(order, snapshot, revision):
    from .models import TradeOrder
    if str(order.revision) != revision or not TradeOrder.objects.filter(
            pk=order.pk, owner_id=order.owner_id, revision=order.revision).exists():
        raise ValidationError("本单已更新，请刷新核对装箱数据后再导出。")
    if not snapshot["ready"]:
        raise ValidationError("请先核清合同、来料、生产、抽检、箱重上限以及所有款的装箱记录。")
    return packing_lines(snapshot)


def packing_lines(snapshot):
    if issue := carton_range_issue(snapshot["packs"]):
        raise ValidationError(issue)
    lines = []
    for code, item in snapshot["items"].items():
        pack = snapshot["packs"][code].details
        try:
            marks = carton_marks(item.details, pack)
        except KeyError:
            raise ValidationError(f"款号 {code} 的箱唛资料不完整，请核对箱规和重量。") from None
        if not pack.get("confirmed_marks") or pack.get("mark_rows") != marks:
            raise ValidationError(f"款号 {code} 未核对当前箱唛，请先按客户确认内容登记。")
        _, volume = carton_measurements(pack, sum(m["last"] - m["first"] + 1 for m in marks))
        if volume is None:
            raise ValidationError(f"款号 {code} 的箱规或体积不完整或不一致，请核对装箱清单。")
        for mark in marks:
            count = mark["last"] - mark["first"] + 1
            lines.append(dict(mark, boxes=count, units=mark["each"]*count,
                              total_net=Decimal(mark["net"])*count, total_gross=Decimal(mark["gross"])*count,
                              volume=volume*count, color=item.details["color"]))
    return sorted(lines, key=lambda line: line["first"])


def write_cell(cell, value):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.data_type = "s"
    else:
        cell.value = value


def mark_proofs(lines, items, source):
    """Match the preview and printable proof without replacing the saved product name."""
    from .trade_instructions import _packing_warning
    proofs = []
    for line in lines:
        item = items[line["item"]]
        if _packing_warning(line["name"], [item], product_name=True):
            line = dict(line, name=f"品名包装待核对 · 请勿印刷 · 原文见{source}")
        proofs.append(line)
    return proofs


def mark_pages(book, lines, revision):
    """One A4 proof per distinct range, with both faces and a separate tail page."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.pagebreak import Break

    ws = book.create_sheet("正侧唛核对稿")
    ws.sheet_view.showGridLines = False
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait"
    ws.page_setup.scale = 90
    ws.print_options.horizontalCentered = True
    ws.column_dimensions["A"].width = 23
    ws.column_dimensions["B"].width = 63
    ws.oddFooter.center.text = "TradeLoom  R" + str(revision) + "     &P / &N"
    edge = Side(style="thin", color="B5C5D5")
    for page, line in enumerate(lines):
        if page:
            ws.row_breaks.append(Break(id=ws.max_row))
        start = ws.max_row + 1 if page else 1
        numbers = str(line["first"]) if line["first"] == line["last"] else f'{line["first"]}–{line["last"]}'
        kind = "尾箱" if line["tail"] else "整箱"
        rows = [
            ("正唛  FRONT", f'{kind} · {numbers}  /  {line["boxes"]} 箱', 38),
            ("CARTON NO.", numbers, 40), ("ITEM NO.", line["item"], 46),
            ("CUSTOMER REF.", line["customer_part"] or "—", 48), ("PRODUCT", line["name"], 64),
            ("COLOR", line["color"], 44), ("QUANTITY", f'{line["each"]} EACH', 40),
            ("CARTON CODE", line["carton_code"] or "—", 40),
            ("侧唛  SIDE", f'{kind} · {numbers}', 38),
            ("CARTON NO.", numbers, 40), ("ITEM NO.", line["item"], 46),
            ("QTY", f'{line["each"]} EACH', 40),
            ("N.W. / G.W.", f'{line["net"]} kg  /  {line["gross"]} kg', 40),
            ("MEAS.", line["size"] + " cm", 40), ("UNIT CODE", line["unit_code"] or "—", 40),
            ("核对稿", "请逐箱核实箱号、货号和数量。\n横线表示未填，补齐后再印。", 48),
        ]
        for offset, (label, value, height) in enumerate(rows):
            row = start+offset
            ws.row_dimensions[row].height = height
            for col, content in enumerate((label, value), 1):
                cell = ws.cell(row, col)
                write_cell(cell, content)
                heading = offset in (0, 8)
                cell.font = Font(name="Microsoft YaHei", size=11 if col == 1 or offset == 15 else 14,
                                 bold=heading or offset in (1, 6, 9, 11), color="FFFFFF" if heading else "10283E")
                cell.fill = PatternFill("solid", fgColor="193754" if heading else "EFF4F8" if col == 1 else "FFFFFF")
                cell.border = Border(top=edge, bottom=edge, left=edge, right=edge)
                cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
    ws.print_area = ws.dimensions


def booking_sheet(book, order, snapshot, totals):
    from openpyxl.styles import Alignment, Font, PatternFill

    groups = snapshot.get("groups", {})
    entries = groups.get("booking_info")
    info = entries[-1].details if entries else {}
    stages = groups.get("ship", [])
    plan = snapshot.get("transport", {})
    transit = snapshot.get("transit", {})
    ws = book.create_sheet("订舱托书核对稿")
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 72
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = 1
    rows = [
        ("订舱托书 · 核对稿", f"{order.number}   R{order.revision}    仅供核对，未提交订舱"),
        ("合同号", snapshot["contract"]["contract"]),
        ("发货人 / Shipper", info.get("shipper")), ("收货人 / Consignee", info.get("consignee")),
        ("通知方 / Notify", info.get("notify")), ("装货港 / POL", info.get("load_port")),
        ("卸货港 / POD", info.get("unload_port")), ("交货地点", info.get("delivery")),
        ("柜型与数量", info.get("equipment")), ("柜号与封号", info.get("container_ids")),
        ("成交条件", info.get("terms")), ("运费支付", info.get("payment_terms")),
        ("订舱凭据号", stages[0].details["ref"] if stages else None),
        ("船名航次", plan.get("voyage")), ("预计开船日", plan.get("departure")),
        ("预计到港日", transit.get("expected") or plan.get("arrival_port")),
        ("品名与包装", "详见同版装箱单的逐款清单和正侧唛核对稿"),
        ("箱数", totals["boxes"]), ("总件数", totals["units"]),
        ("货物毛重 kg", totals["total_gross"]), ("体积 m³", totals["volume"]),
    ]
    for row, pair in enumerate(rows, 1):
        ws.row_dimensions[row].height = 32
        for col, value in enumerate(pair, 1):
            cell = ws.cell(row, col)
            missing = value in (None, "")
            write_cell(cell, "待核对" if missing else value)
            cell.font = Font(name="Microsoft YaHei", color="FFFFFF" if row == 1 else "18344B", bold=col == 1)
            color = "193754" if row == 1 else "FFF2CE" if missing else "EFF4F8" if col == 1 else "FFFFFF"
            cell.fill = PatternFill("solid", fgColor=color)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if col == 2 and isinstance(value, str):
                ws.row_dimensions[row].height = max(32, 18 * (len(value)//30+1))
    ws.print_area = ws.dimensions


def customs_by_style(snapshot):
    # A revised design must be reconfirmed even if its display code did not change.
    confirmed = {}
    for record in snapshot["groups"].get("customs_info", []):
        for pk in record.details["design_ids"]:
            confirmed[pk] = record.details
    return {code: confirmed[row.pk] for code, row in snapshot["items"].items() if row.pk in confirmed}


def customs_sheet(book, order, snapshot, lines, invoice):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from collections import defaultdict

    by_style = customs_by_style(snapshot)
    packed = defaultdict(lambda: defaultdict(Decimal))
    for line in lines:
        for key in ("boxes", "units", "total_net", "total_gross"):
            packed[line["item"]][key] += line[key]
    ws = book.create_sheet("报关资料核对表")
    ws.freeze_panes = "C5"
    ws.print_title_rows = "1:4"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    widths = (18, 19, 23, 31, 17, 17, 17, 10, 12, 14, 14, 16, 17, 10)
    for idx, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    def write(row, values, *, title=False):
        for index, value in enumerate(values, 1):
            c = ws.cell(row, index)
            write_cell(c, "待核对" if value is None else value)
            c.font = Font(name="Microsoft YaHei", bold=title, color="FFFFFF" if title else "193754")
            fill = "193754" if title else "FFF2CE" if value is None else "EFF4F8" if row % 2 else "FFFFFF"
            c.fill = PatternFill("solid", fgColor=fill)
            c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[row].height = 30 if row <= 4 or title else 68

    missing = len(snapshot["items"]) - len(by_style)
    for row, label in enumerate((
        f'报关资料核对稿    {order.number}   R{order.revision}    合同 {snapshot["contract"]["contract"]}    发票 {invoice["invoice_no"]}',
        f'尚有 {missing} 款待核对。数量为订单件数，请另核法定计量单位、商品归类、申报要素及适用口径。本表未申报。',
        f'下列货款按成交单价计算。合同另列费用 {invoice["extra"]}，折扣 {invoice["deduction"]}，未分摊至各款。'), 1):
        ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=len(widths))
        write(row, [label], title=row == 1)
    write(4, ["款号", "商品编号", "申报品名", "规格型号", "原产国或地区", "境内货源地", "最终目的地",
              "箱数", "订单件数", "净重 kg", "毛重 kg", "每件单价", "货款小计", "币种"], title=True)
    sums = defaultdict(Decimal)
    for index, (code, design) in enumerate(snapshot["items"].items(), 5):
        info = by_style.get(code, {})
        price = Decimal(invoice[f"sale_{design.pk}"])
        row = packed[code]
        amount = price * row["units"]
        fields = ("goods_code", "goods_name", "specification", "origin", "source_place", "final_market")
        write(index, [code, *(info.get(k) for k in fields), row["boxes"], row["units"], row["total_net"],
                      row["total_gross"], price, amount, order.currency])
        for key, value in row.items():
            sums[key] += value
        sums["amount"] += amount
    write(len(snapshot["items"])+5, ["合计", "", "", "", "", "", "", sums["boxes"], sums["units"],
                                      sums["total_net"], sums["total_gross"], "", sums["amount"], order.currency], title=True)
    ws.print_area = ws.dimensions


def invoice_total(snapshot, data):
    total = Decimal(data["extra"]) - Decimal(data["deduction"])
    for row in snapshot["items"].values():
        key = f"sale_{row.pk}"
        if key not in data:
            raise ValidationError("款式已变，请重新核对各款成交价。")
        total += Decimal(data[key]) * int(row.details["qty"])
    return total


def invoice_data(snapshot):
    records = snapshot["groups"]["invoice_info"]
    bookings = snapshot["groups"]["booking_info"]
    if not records or not bookings or records[-1].details["booking_id"] != bookings[-1].pk:
        raise ValidationError("请按最新订舱资料重新核对商业发票。")
    data = records[-1].details
    if invoice_total(snapshot, data) != Decimal(snapshot["contract"]["amount"]):
        raise ValidationError("商业发票与合同总额不符，请重新核对。")
    return data


def invoice_sheet(book, order, snapshot, invoice):
    from openpyxl.styles import Alignment, Font, PatternFill

    ws = book.create_sheet("商业发票核对稿")
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    for letter, size in zip("ABCDEFG", (24, 22, 38, 18, 13, 19, 20)):
        ws.column_dimensions[letter].width = size

    def add(values, *, heading=False, wide=False):
        index = ws.max_row+1 if ws["A1"].value else 1
        if wide:
            ws.merge_cells(start_row=index, end_row=index, start_column=2, end_column=7)
        for col, value in enumerate(values, 1):
            cell = ws.cell(index, col)
            write_cell(cell, value)
            cell.font = Font(name="Microsoft YaHei", bold=heading, color="FFFFFF" if heading else "193754")
            cell.fill = PatternFill("solid", fgColor="193754" if heading else "EFF4F8" if index % 2 else "FFFFFF")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            if isinstance(value, Decimal):
                cell.number_format = "#,##0.00####"
        ws.row_dimensions[index].height = 30 if heading else 78 if wide else 68

    info = snapshot["groups"]["booking_info"][-1].details
    add(("COMMERCIAL INVOICE", f'核对稿  {order.number}  R{order.revision}     {order.currency}'), heading=True, wide=True)
    add(("Invoice / Date", f'{invoice["invoice_no"]}     {invoice["issued"]}'), wide=True)
    add(("Contract", snapshot["contract"]["contract"]), wide=True)
    add(("Seller", invoice["seller"]), wide=True)
    add(("Buyer", invoice["buyer"]), wide=True)
    add(("Consignee", info["consignee"]), wide=True)
    add(("Trade terms", info["terms"]), wide=True)
    add(("Payment terms", invoice["sale_terms"]), wide=True)
    add(("Item", "Customer ref.", "Product", "Color", "Qty (pcs)", "Unit price", "Amount"), heading=True)
    ws.freeze_panes = "C10"
    ws.print_title_rows = "9:9"
    ws.oddFooter.center.text = f"TradeLoom  R{order.revision}     &P / &N"
    for code, row in snapshot["items"].items():
        d = row.details
        qty, price = int(d["qty"]), Decimal(invoice[f"sale_{row.pk}"])
        add((code, d.get("customer_part", ""), d["name"], d["color"], qty, price, price * qty))
    if Decimal(invoice["extra"]) or Decimal(invoice["deduction"]):
        add(("Charges", "", invoice["breakdown"], "", "", "", Decimal(invoice["extra"])))
        add(("Discount", "", "", "", "", "", -Decimal(invoice["deduction"])))
    add(("TOTAL", order.currency, "", "", "", "", invoice_total(snapshot, invoice)), heading=True)
    ws.print_area = ws.dimensions


def packing_workbook(order, snapshot, lines, *, invoice=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    ws = book.active
    ws.title = "装箱单"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:4"
    ws.freeze_panes = "C5"
    widths = (12, 12, 15, 18, 26, 14, 9, 10, 11, 14, 14, 17, 24)
    for number, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(number)].width = width

    def write(row, values, emphasis=False):
        for idx, value in enumerate(values, 1):
            cell = ws.cell(row, idx)
            write_cell(cell, value)
            cell.fill = PatternFill("solid", fgColor="193754" if emphasis else ("EDF4FA" if row % 2 else "FFFFFF"))
            cell.font = Font(name="Microsoft YaHei", size=10, bold=emphasis, color="FFFFFF" if emphasis else "183249")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[row].height = 32

    for row, text in enumerate((
            f'装箱单 / PACKING LIST     {order.number}     ·     核对稿  R{order.revision}',
            f'客户 / Buyer    {order.customer}      合同 / Contract    {snapshot["contract"]["contract"]}',
            '重量为本行合计，箱规为每箱尺寸。尾箱单列。发出前请核对客户抬头、收货地址及实际装运资料。'), 1):
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(widths))
        write(row, [text], row == 1)
    write(4, ("起箱号", "止箱号", "款号", "客户货号", "品名", "颜色", "箱数", "件/箱", "件数",
              "净重 kg", "毛重 kg", "体积 m³", "长 × 宽 × 高 cm"), True)
    for row, line in enumerate(lines, 5):
        write(row, [line[k] for k in ("first", "last", "item", "customer_part", "name", "color", "boxes",
                                      "each", "units", "total_net", "total_gross", "volume", "size")])
        ws.row_dimensions[row].height = 56
    totals = {k: sum(line[k] for line in lines) for k in ("boxes", "units", "total_net", "total_gross", "volume")}
    write(len(lines)+5, ("合计", "", "", "", "", "", totals["boxes"], "", totals["units"],
                         totals["total_net"], totals["total_gross"], totals["volume"], ""), True)
    ws.print_area = ws.dimensions
    proofs = mark_proofs(lines, snapshot["items"], "装箱单")
    mark_pages(book, proofs, order.revision)
    booking_sheet(book, order, snapshot, totals)
    if invoice:
        invoice_sheet(book, order, snapshot, invoice)
        customs_sheet(book, order, snapshot, lines, invoice)
    out = BytesIO()
    book.save(out)
    response = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    name = "priced-invoice" if invoice else "packing"
    response["Content-Disposition"] = f'attachment; filename="{name}-{order.pk}-r{order.revision}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response
