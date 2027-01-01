"""Order instruction schematics. Never authorize label printing or shipment."""
from decimal import Decimal, DecimalException

from django.core.exceptions import ValidationError

from .trade_dispatch import packing_lines, write_cell


def verified_ranges(code, design, pack, count):
    """Rebuild the saved pair, then reconcile recorded totals before using the actual numbers."""
    p = pack.details
    try:
        if (p["confirmed_marks"] is not True or p["item"] != code or design.details["item"] != code
                or p["boxes"] != count or type(p["first"]) is not int or p["first"] < 1
                or p["end"] != p["first"] + count - 1):
            return None
        rows = packing_lines({"items": {code: design}, "packs": {code: pack}})
        if any(not 0 < Decimal(r["net"]) <= Decimal(r["gross"]) for r in rows):
            return None
        for key in ("net", "gross"):
            if sum(r["total_"+key] for r in rows) != Decimal(p["sum_"+key]):
                return None
        return rows
    except (ValidationError, AttributeError, TypeError, KeyError, ValueError, DecimalException, OverflowError):
        return None


def ranges(design, first, rows):
    """A tail carton is its own face. Never expand a long sequence one box at a time."""
    full, tail = divmod(int(design["qty"]), int(design["per_box"]))
    for count, each, partial in ((full, int(design["per_box"]), False), (int(bool(tail)), tail, True)):
        if not count:
            continue
        actual = next((r for r in rows or () if r["tail"] == partial), None)
        yield count, each, partial, first, actual
        if first:
            first += count


def append_schematics(ws, blocks, hold):
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.pagebreak import Break

    # Excel may ignore manual page breaks in fit-to-page mode.
    ws.sheet_properties.pageSetUpPr.fitToPage = False
    ws.page_setup.scale = 75
    ws.print_options.horizontalCentered = True
    edge = Side(style="thin", color="A5B8C4")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    align = Alignment(vertical="center", horizontal="center", wrap_text=True)
    title = Font(name="Microsoft YaHei", size=13, bold=True, color="FFFFFF")
    text = Font(name="Microsoft YaHei", size=11, color="193754")
    blue = PatternFill("solid", fgColor="193754")
    plain = PatternFill("solid", fgColor="F0F6F9")
    caution = PatternFill("solid", fgColor="FFF2CE")

    row = ws.max_row
    for row_number, design, planned, verified, warning in blocks:
        for count, each, partial, first, actual in ranges(design, planned, verified):
            ws.row_breaks.append(Break(id=row))
            kind = "尾箱" if partial else "整箱"
            source = f"首表第 {row_number} 行 · {kind} · {count} 箱"
            if hold or warning:
                number = "待核对 · 请勿印刷"
                actual = None
            elif actual:
                number = f"登记箱号 {actual['first']}"
                if count > 1:
                    number += f"–{actual['last']}"
            elif first:
                sequence = f"{first}–{first+count-1}" if count > 1 else str(first)
                number = f"计划箱号 {sequence} · 不可用于印刷"
            else:
                number = "计划首箱未填 · 待核对"
            weight = f"{actual['net']} / {actual['gross']} kg" if actual else "待核对"
            size = actual["size"] + " cm" if actual else "待核对"

            def label(value):
                if not value:
                    return "未填"
                if len(value) > 50 or len(value.splitlines()) > 1:
                    return f"长字段请查看首表第 {row_number} 行原文"
                return value

            rows = [
                ("正唛 FRONT · 排版示意", "侧唛 SIDE · 排版示意", 36),
                (source, warning or source, 34),
                (number, number, 38),
                ("ITEM NO.  " + label(design["item"]), "CUSTOMER REF.  " + label(design.get("customer_part")), 66),
                ("COLOR  " + label(design["color"]), "N.W. / G.W.  " + weight, 66),
                (f"QUANTITY  {each} EACH", f"QTY  {each} EACH", 38),
                ("CARTON CODE  " + label(design.get("carton_code")), "MEAS.  " + size, 56),
                ("仅供核对 · 不得直接印刷", "UNIT CODE  " + label(design.get("code")), 56),
                ("装箱前按客户原件核对正侧唛", "不代表放行 · 请另行核对正式装箱单与客户确认稿", 36),
            ]
            for i, (left, right, height) in enumerate(rows):
                row += 1
                ws.row_dimensions[row].height = height
                for start, end, value in ((1, 2, left), (3, 5, right)):
                    ws.merge_cells(start_row=row, end_row=row, start_column=start, end_column=end)
                    cell = ws.cell(row, start)
                    write_cell(cell, value)
                    cell.border, cell.alignment = border, align
                    cell.font = text if i else title
                    cell.fill = blue if not i else caution if i in (2, 7, 8) else plain
