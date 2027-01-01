"""A separate review copy with only the selected area and its image anchors."""

from base64 import b64decode
from io import BytesIO
from unicodedata import east_asian_width

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def wide_columns(rows, columns):
    """Reserve more space for up to two columns containing long descriptions."""
    if len(columns) < 5:
        return set()
    widths = [max(sum(2 if east_asian_width(c) in ("W", "F") else 1 for c in str(values[i])[:160])
                  for _, values in rows) for i in range(len(columns))]
    longest = sorted(range(len(columns)), key=widths.__getitem__, reverse=True)[:2]
    return {columns[i] for i in longest if widths[i] > 24}


def _write(sheet, row, values, *, header=False):
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column)
        # Numeric XLSX cells can round exact snapshot integers beyond Excel's 15-digit precision.
        if isinstance(value, int) and abs(value) >= 10**15:
            value = str(value)
        if isinstance(value, str):
            cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell.data_type = "s"
        else:
            cell.value = value
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        if header:
            cell.fill = PatternFill("solid", fgColor="234962")
            cell.font = Font(color="FFFFFF", bold=True)
        elif row % 2 == 0:
            cell.fill = PatternFill("solid", fgColor="EFF6FA")


def _setup(sheet, widths, header):
    for i, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    sheet.freeze_panes = f"B{header + 1}"
    sheet.print_title_rows = f"1:{header}"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0


def review_xlsx(sheet, coordinates, columns, rows, pictures, wps_truncated):
    book = Workbook()
    grid = book.active
    grid.title = "区域核对"
    wide = wide_columns(rows, columns)
    _setup(grid, [12] + [34 if column in wide else 18 for column in columns], 3)
    grid_range = f"{coordinates[0][0]}:{coordinates[-1][-1]}"
    note = "仅含所选区域。公式未计算，标为“公式”。日期和超过 15 位的整数按文字保留。"
    if pictures:
        note += "见图片页，最多附 16 张缩略图。"
    if wps_truncated:
        note += "WPS 图片仅查本区域前 100 处。"
    for row, text in ((1, f"{sheet.title} · {grid_range}"), (2, note)):
        grid.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(columns) + 1)
        _write(grid, row, [text], header=row == 1)
        grid.row_dimensions[row].height = 32 if len(columns) >= 5 else 85
    _write(grid, 3, ["行 / 列", *columns], header=True)
    for index, (number, values) in enumerate(rows, 4):
        _write(grid, index, [number, *values])
        grid.row_dimensions[index].height = min(390, 18 + 16 * max(
            len(str(value or "")) // 9 + str(value or "").count("\n") for value in values
        ))
    if pictures:
        pics = book.create_sheet("图片")
        _setup(pics, [16, 24, 34, 36], 1)
        _write(pics, 1, ["原位置", "类型", "参考图", "说明"], header=True)
        for row, item in enumerate(pictures, 2):
            note = "超过附图数量，请查看原件" if item.get("omitted") else "无法预览，请查看原件"
            _write(pics, row, [item["coordinate"], item["kind"], "", "缩略图" if item["jpeg"] else note])
            if item["jpeg"]:
                picture = Image(BytesIO(b64decode(item["jpeg"])))
                pics.add_image(picture, f"C{row}")
                pics.row_dimensions[row].height = max(30, 8 + picture.height * .75)
    stream = BytesIO()
    book.save(stream)
    response = HttpResponse(stream.getvalue(),
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="review-{sheet.sheet_index}-{coordinates[0][0]}.xlsx"'
    response["X-Content-Type-Options"] = "nosniff"
    return response
