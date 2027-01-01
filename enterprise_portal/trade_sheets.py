"""Review one row at a time. Workbooks and embedded images are never retained."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib
from django.core.exceptions import ValidationError
from .trade_logic import require
from .trade_forms import SECTIONS
from .trade_expo import audit_codes
from .trade_terms import check_rows
from .trade_process_fees import sheet_fees
from .trade_make_buy import operation, sheet_scope
from .trade_packing import BARCODES, barcode, barcode_error
from .trade_units import _FULLWIDTH, in_metres, roll_dimensions, roll_length, split_rolls


def workbook_rows(upload, *, strict=False, with_title=False, padded_codes=None):
    require(upload and upload.name.lower().endswith(".xlsx") and upload.size <= 6*1024**2,
            "请选择不超过 6 MB 的 xlsx 表格。")
    try:
        from openpyxl import load_workbook
        stream=BytesIO(upload.read())
        with ZipFile(stream) as package:
            entries=package.infolist()
            require(len(entries)<400 and sum(i.file_size for i in entries)<36*1024**2, "请拆分较大的表格。")
            for entry in entries:
                require(not entry.filename.lower().endswith(("vbaproject.bin",".xlsm")), "请提交无宏表格。")
                if entry.filename.lower().endswith((".xml",".rels")):
                    xml=package.read(entry).replace(b"\0",b"").upper()
                    require(b"<!DOCTYPE" not in xml and b"<!ENTITY" not in xml,"请另存为普通工作表。")
        book=load_workbook(stream,read_only=True,keep_links=False,data_only=True)
        try:
            sheet = book.worksheets[0]
            if strict:
                require(sheet.max_row and sheet.max_row <= 512 and sheet.max_column and sheet.max_column <= 35,
                        "请将要核对的列和明细复制到一张新表内，最多 35 列、512 行。")
                rows = list(sheet.iter_rows(max_row=sheet.max_row, max_col=sheet.max_column, values_only=True))
            elif padded_codes is not None:
                # Keep raw values. A displayed 0007 may be numeric 7, a different item.
                rows = []
                for n, cells in enumerate(sheet.iter_rows(max_row=512, max_col=35), 1):
                    rows.append(tuple(cell.value for cell in cells))
                    if n >= 13:
                        for col in (2, 4):
                            cell = cells[col - 1]
                            if cell.data_type == "n" and isinstance(cell.value, (int, float)):
                                fmt = cell.number_format or ""
                                if re.fullmatch(r"0{2,}", fmt) and len(str(abs(int(cell.value)))) < len(fmt):
                                    padded_codes.add((n, col))
            else:
                rows = list(sheet.iter_rows(max_row=512, max_col=35, values_only=True))
        finally:
            book.close()
        return (sheet.title, rows) if with_title else rows
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("无法读取，请使用普通未加密的工作簿，确认已重新计算并保存。") from None


def preview(upload, tab):
    padded_codes = set() if tab in ("design", "pack") else None
    title, rows = workbook_rows(upload, with_title=True, padded_codes=padded_codes)
    # The fair-sheet branch checks original codes and flags cached form values.
    records = extract(rows, tab, code_source=upload, padded_codes=padded_codes or ())
    if tab in ("design", "cost"):
        try:
            _picture_notes(upload, title, records)
        except (BadZipFile, LookupError, ValueError, OSError, RuntimeError, ET.ParseError, zlib.error):
            records[0]["picture_check"] = "无法完整核对图片位置，请打开原表逐行确认，未带入图片。"
    return records


class _PictureParts:
    """Only parse XML already screened by workbook_rows. Bound repeated XML reads too."""
    def __init__(self, package):
        self.package = package
        self.remaining = 8 * 1024**2

    def namelist(self):
        return self.package.namelist()

    def read(self, name):
        if not name.startswith("xl/") or name.startswith("xl/media/") or not name.endswith((".xml", ".rels")):
            raise KeyError(name)
        self.remaining -= self.package.getinfo(name).file_size
        if self.remaining < 0:
            raise ValueError("picture metadata limit")
        return self.package.read(name)

    def open(self, name):
        # The intake reader reads only the 16-byte signature and never decodes the picture.
        if not re.fullmatch(r"xl/media/[^/\\]+", name):
            raise KeyError(name)
        return self.package.open(name)


_PICTURE_CELL = re.compile(r"[A-Z]{1,3}([1-9][0-9]{0,6})")


def _picture_merges(package, part, coordinates):
    from openpyxl.utils.cell import range_boundaries
    from workbench.intake.ooxml_richdata import SHEET_NS

    if not coordinates:
        return []
    root = ET.fromstring(package.read(part))
    seen = set()
    for row in root.iter(f"{{{SHEET_NS}}}row"):
        for cell in row.findall(f"{{{SHEET_NS}}}c"):
            address = cell.get("r")
            if address in coordinates:
                match = _PICTURE_CELL.fullmatch(address)
                if address in seen or not match or match[1] != row.get("r"):
                    raise ValueError("ambiguous image cell")
                seen.add(address)
    if coordinates != seen:
        raise ValueError("missing image cell")
    merged = []
    for cell in root.iter(f"{{{SHEET_NS}}}mergeCell"):
        bounds = range_boundaries(cell.get("ref", ""))
        if None in bounds or bounds[0] > bounds[2] or bounds[1] > bounds[3]:
            raise ValueError("invalid merge")
        if bounds[1] != bounds[3]:
            merged.append(bounds)
    return merged


def _picture_notes(upload, title, records):
    """Report positions in the source worksheet, never associate a picture with a SKU."""
    from openpyxl.utils.cell import range_boundaries
    from workbench.intake.ooxml_richdata import read_richdata_images, workbook_parts

    with ZipFile(upload) as source:
        package = _PictureParts(source)
        names = package.namelist()
        if not any(name.startswith(("xl/media/", "xl/drawings/", "xl/richData/", "xl/cellimages.xml"))
                   for name in names):
            return
        sheets, metadata = workbook_parts(package)
        selected = [entry for entry in sheets if entry[0] == title]
        if len(selected) != 1 or len(set(names)) != len(names):
            raise ValueError("ambiguous worksheet or part")
        refs, warnings = read_richdata_images(package, selected, metadata)
        merged = _picture_merges(package, selected[0][1], {r.coordinate for r in refs if r.kind == "rich_data"})

    notes = defaultdict(lambda: defaultdict(list))
    unplaced = 0
    for ref in refs:
        if not _PICTURE_CELL.fullmatch(ref.coordinate):
            unplaced += 1
            continue
        col, row, _, _ = range_boundaries(ref.coordinate)
        if row > 512 or col > 35:
            continue
        if ref.warning_code or not ref.target_part.startswith("xl/media/"):
            notes[row]["无法确认图片"].append(ref.coordinate)
        elif ref.kind == "drawing":
            notes[row]["浮动图片起点"].append(ref.coordinate)
        else:
            spans = [(top, bottom) for left, top, right, bottom in merged
                     if left <= col <= right and top <= row <= bottom]
            if len(spans) > 1:
                raise ValueError("overlapping merges")
            if spans:
                top, bottom = spans[0]
                for n in range(top, min(bottom, 512) + 1):
                    notes[n]["跨行合并图片引用"].append(ref.coordinate)
            else:
                notes[row]["单元格图片引用"].append(ref.coordinate)
    for record in records:
        groups = notes.get(record["number"])
        if not groups:
            continue
        for label, cells in groups.items():
            count = "" if label == "无法确认图片" else f" {len(cells)} 处"
            positions = "、".join(cells[:5]) + ("等" if len(cells) > 5 else "")
            record["context"] += f" · {label}{count}（{positions}）"
        if "跨行合并图片引用" in groups or "浮动图片起点" in groups:
            record["context"] += "，归属待核对"
        record["context"] += "。请打开原表核对图片与款号，未带入图片。"
    if unplaced or warnings:
        issue = f"{unplaced} 处图片线索" if unplaced else "部分图片或单元格信息"
        records[0]["picture_check"] = f"原表有{issue}无法定位到明细行，请打开原表核对，未带入图片。"


def _measurement(value, field):
    """Round calculated sheet measurements only. Leave invalid input for review."""
    try:
        number = Decimal(value)
        if not number.is_finite() or not field.min_value <= number <= field.max_value:
            return value
        if number.as_tuple().exponent >= -field.decimal_places:
            return value
        step = Decimal(1).scaleb(-field.decimal_places)
        rounded = number.quantize(step, rounding=ROUND_HALF_UP)
        return format(rounded.normalize(), "f")
    except InvalidOperation:
        return value


def _mark_instructions(rows):
    """Read fixed quantities only in the columns underneath the two mark headings."""
    headings, quantities, notes = {}, {}, []
    remarks_column = None
    codes = []
    for number, row in enumerate(rows[12:512],13):
        for column, cell in enumerate(row[:35]):
            if not isinstance(cell, str):
                continue
            text = cell.strip()
            if not text:
                continue
            if re.fullmatch(r"(?:remarks?|包装要求|生产备注|备注)\s*[:：]?", text, re.I):
                remarks_column = column
                headings.clear()
                continue
            if column == remarks_column:
                if re.match(r"^(?:制单|审核|签字|签名|经办|负责人|批准|prepared by|approved by)\s*[:：]", text, re.I):
                    remarks_column = None
                else:
                    notes.append(text if len(text) <= 2000 else text[:2000]+"…（本条较长，请查看原件全文）")
                continue
            text = text[:180]
            heading = re.match(r"^(正唛|侧唛)\s*[:：]", text)
            if heading:
                headings[column] = heading[1]
            if column in headings:
                for line in cell.splitlines():
                    match = re.fullmatch(r"\s*(?:SUPPLIER\s+CODE|供应商代码)\s*[:：]\s*([A-Z0-9][A-Z0-9./_-]{1,39})\s*",line,re.I|re.ASCII)
                    if match and len(codes)<20:
                        codes.append((number,headings[column],match[1].upper()))
            fixed = re.search(r"\b(?:QTY|QUANTITY)\.?\s*[:：]\s*([0-9]{1,9})\s*EACH\b", text, re.I)
            if fixed and column in headings:
                quantities[headings[column]] = int(fixed[1])
            if any(word in text for word in ("如图", "纸管", "圆片", "唛头", "打钉", "打包带", "二次确认")):
                if text not in notes:
                    notes.append(text)
    return quantities, notes, codes


def _buyer_hints(codes, result, val):
    """Never expand initials to a company. Only compare complete source codes and shared prefixes."""
    from os.path import commonprefix
    hints = [dict(label=f"第 {n} 行{face}的供应商代码",code=code,prefix=False) for n,face,code in codes]
    if val(12,4).casefold() in ("customer part","客户货号","客户款号"):
        parts = {val(row["number"],4).upper() for row in result}
        if len(parts)>=2:
            prefix = re.match("[A-Z]{2,12}",commonprefix(list(parts)))
            if prefix:
                hints.append(dict(label=f"{len(parts)} 个不同客户货号的共同字母前缀",code=prefix[0],prefix=True))
    return hints


def _contract_number(value):
    if re.fullmatch(r"(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,12})?", value):
        return Decimal(value.replace(",", ""))
    return None


def _plain(number):
    return format(number.normalize(), "f")


def _remark_checks(clauses):
    # Numbering restarts in the general conditions; check only the remarks section.
    previous = None
    checks = []
    for n, text in enumerate(clauses, 13):
        if re.fullmatch(r"(?:remarks?|备注)\s*[:：]?", text, re.I):
            previous = 0
        elif previous is not None:
            if re.match(r"^(?:一般条款|通用条款|其他条款|general (?:terms|conditions))", text, re.I):
                break
            number = re.match(r"^([0-9]{1,3})\s*(?:[)、）]|[.．](?![0-9]))", text)
            if number:
                current = int(number[1])
                if current != previous + 1:
                    checks.append(f"第 {n} 行备注编号应接第 {previous + 1} 条，原文为第 {current} 条，请核对有无漏项。")
                previous = current
            if "产样样" in text:
                checks.append(f"第 {n} 行出现“产样样”，请核对是否指“产前样”。")
    return checks


_ROLL_MARK = re.compile(r"每卷|卷长|一卷|/\s*(?:\d+\s*)?(?:卷|rolls?)|\bper\s+rolls?\b", re.I)
_MEASURE = r"([0-9]{1,8}(?:\.[0-9]{1,6})?)\s*([a-zA-Z]+|米|公尺|码|碼)"
_JOINT_LIMIT = re.compile(r"\s*(?:不超过|最多)\s*[0-9]{1,3}\s*(?:个|处)?\s*[接结]头$")
_UNCLEAR_PREFIX = re.compile(r"[\d.,+~/−–—-]|[约至或近非]|不超过|不少于|至少|最多|以上|以下|[a-zA-Z]$")


def _roll_terms(text):
    """Yield metres, or None for a roll instruction without a single clear length."""
    text = text.translate(_FULLWIDTH)
    explicit = _ROLL_MARK.search(text)
    if not explicit and "/" not in text:
        return
    # A comma between digits may be a grouping or decimal separator.
    for part in re.split(r"[;。、\n]|(?<!\d),|,(?!\d)", text):
        if not _ROLL_MARK.search(part):
            partial = re.search(_MEASURE + r"\s*(/\s*(?:r|ro|rol)?)?$", part.rstrip(), re.I)
            if partial and (explicit or partial[3]) and roll_length("1" + partial[2]):
                yield None  # next to an explicit roll size this could be an exception
            continue
        part = re.sub(r"^\s*[0-9]{1,3}\s*(?:\)|\.(?!\d))", "", part).strip()
        # A trailing limit on the number of splices describes quality, not length.
        # Keep the entire preceding instruction subject to the ambiguity checks.
        part = _JOINT_LIMIT.sub("", part)
        match = (re.search(_MEASURE + r"\s*(?:一卷|每卷|/\s*(?:卷|roll)|\bper\s+roll)$", part, re.I)
                 or re.search(r"(?:每卷|卷长)\s*[:为]?\s*" + _MEASURE + "$", part))
        # Do not extract just the last number of a range, a fraction or a list.
        if not match and re.fullmatch(r"每卷(?:需|须)?贴(?:标|标签|条码)", part):
            continue
        if not match or _UNCLEAR_PREFIX.search(part[:match.start()].rstrip()):
            yield None
            continue
        unit = roll_length("1" + match[2])
        length = Decimal(match[1])
        yield in_metres(length, unit[1]) if unit and length else None


def _contract_rolls(records, val, unit, clauses, line_notes=()):
    if unit not in ("码", "米"):
        return
    lengths = {length for clause in clauses for length in _roll_terms(clause)}
    if not lengths:
        return
    # A single line's note may contradict the contract, never set the whole order's roll length.
    lengths.update(length for note in line_notes for length in _roll_terms(note))
    checks = records[0]["contract_checks"]
    if len(lengths) > 1 or None in lengths:
        checks.append("原表卷长不唯一、格式不明或为零，请逐款确认，未自动拆卷。")
        return
    roll, = lengths
    total = Decimal(0)
    complete, partial = 0, 0
    with localcontext() as ctx:
        ctx.prec = 64
        for row in records:
            metres = in_metres(_contract_number(val(row["number"],4)), unit)
            full, remainder = split_rolls(metres, roll)
            total += metres
            complete += full
            partial += int(bool(remainder))
            row["context"] += f" · {_plain(metres)} 米，{full} 整卷"
            if remainder:
                row["context"] += f" + 尾卷 {_plain(remainder)} 米"
        checks.append(f"按原表每卷 {_plain(roll)} 米试算，已识别明细共 {_plain(total)} 米。"
                      f"分行计算为 {complete} 整卷、{partial} 个尾卷，不含另备品，不跨款拼卷。")


_CONTRACT_NOTE = re.compile(
    r"^(?:备注|注|说明|备品要求|(?:一般|通用|其他|交付|付款|交货|合同)?条款|"
    r"remarks?|notes?|(?:(?:general|payment|delivery)\s+)?(?:terms|conditions))\s*(?:[:：]|$)", re.I)


# Evidence for review only. Never repair a mistyped digit or interpret a unit.
_CONTRACT_QUANTITY_HINT = re.compile(
    r"[+-]?[0-9][0-9Oo]*(?:[.,][0-9Oo]+)?(?:\s*(?:码|米|件|卷|公斤|千克|箱|yds?|m|pcs?))?", re.I)


def _contract_formula_gaps(upload, candidates):
    """Distinguish a blank D from a formula without a readable cached quantity."""
    if upload is None or not candidates:
        return []
    from contextlib import closing
    from openpyxl import load_workbook

    try:
        upload.seek(0)
        with closing(load_workbook(upload, read_only=True, keep_links=False, data_only=False)) as book:
            start = min(candidates)
            rows = book.worksheets[0].iter_rows(min_row=start, max_row=max(candidates), min_col=4, max_col=4)
            return [n for n, (cell,) in enumerate(rows, start) if n in candidates and cell.data_type == "f"]
    except Exception as exc:
        raise ValidationError("无法核对采购数量公式，请在副本中重新计算并保存后再导入。") from exc


def _contract_quantity_notice(skipped):
    cells = "、".join(f"D{n}" for n in skipped)
    return f"有 {len(skipped)} 行采购数量未计入，暂不计算合同总额。请核对 {cells}。"


def _contract_review(records, val, unit, totals, skipped):
    """Only compare complete line amounts. Blank or invalid prices are never zero."""
    quantity = amount = Decimal(0)
    missing = 0
    checks = []
    with localcontext() as ctx:
        ctx.prec = 64
        for row in records:
            n = row["number"]
            count = _contract_number(val(n,4))
            quantity += count
            price = row["values"].get("unit_price")
            if price is None:
                missing += 1
                continue
            expected = count * Decimal(price)
            amount += expected
            row["context"] += f" · 数量乘单价 {_plain(expected)} 元"
            if _contract_number(val(n,6)) != expected:
                row["context"] += "（与原表金额不符，请核对）" if val(n,6) else "（原表无可读金额）"
        checks.append(f"已识别数量 {_plain(quantity)} {unit or '（单位待核对）'}")
        if skipped:
            checks.insert(0, _contract_quantity_notice(skipped))
            checks.append("数量缺失或格式有误，未计入第 " + "、".join(map(str, skipped)) + " 行")
        if missing:
            checks.append(f"有 {missing} 行需补单价，暂不计算合同总额。")
        elif not skipped:
            checks.append(f"按明细计算合计 {_plain(amount)} 元（不含另行约定的费用）")
        for n in totals:
            if val(n,4) and _contract_number(val(n,4)) != quantity:
                checks.append(f"第 {n} 行数量合计与明细不符，请核对。")
            if missing or skipped:
                if val(n,6):
                    checks.append(f"第 {n} 行原表总额 {val(n,6)} 不能作为结算依据。")
            elif _contract_number(val(n,6)) != amount:
                checks.append(f"第 {n} 行金额合计与明细不符或缺失，请核对。")
    records[0]["contract_checks"] = checks


def _fair_cost_notes(val, records, skipped, upload):
    # A retained row has at least one validated cost value. Its other cell
    # may still need review, even when there were no wholly omitted products.
    partial = [(row, col, letter, label)
               for row in records
               for col, letter, label, key in ((6, "F", "历史价", "old"), (28, "AB", "用量", "usage"))
               if key not in row["values"]]
    summary = (f"展会成本只核对 F 历史价和 AB 用量。按产品行统计，读到 {len(records) + len(skipped)} 行，"
               f"可带入 {len(records)} 行，待人工核对 {len(partial) + len(skipped)} 行。")
    if partial:
        summary += f"其中部分带入 {len(partial)} 行，整行未带入 {len(skipped)} 行。"
    summary += "至少一项有效即可带入，缺项请核实后补填。"
    recovery = "展会表没有可带入的历史价或用量。请在「款式与包装」查看品名及工艺加价提示，再手填成本。"

    # A data-only blank is ambiguous. Inspect types for both groups together.
    missing = {(n, c) for n in skipped for c in (6, 28) if not val(n, c)}
    missing.update((row["number"], c) for row, c, _, _ in partial if not val(row["number"], c))
    formulas = None
    if upload is not None and missing:
        from contextlib import closing
        from openpyxl import load_workbook

        try:
            upload.seek(0)
            with closing(load_workbook(upload, read_only=True, keep_links=False, data_only=False)) as book:
                first, last = min(missing)[0], max(missing)[0]
                rows = book.worksheets[0].iter_rows(min_row=first, max_row=last, min_col=6, max_col=28)
                formulas = {(n, c) for n, row in enumerate(rows, first) for c in (6, 28)
                            if (n, c) in missing and row[c - 6].data_type == "f"}
        except (BadZipFile, LookupError, ValueError, OSError, RuntimeError, ET.ParseError, zlib.error):
            # Retain the verified rows without guessing why a value is absent.
            formulas = None

    def reason(n, c):
        if (n, c) not in missing:
            return "无效"
        if formulas is None:
            return "未读到值"
        return "公式没有可读的保存结果" if (n, c) in formulas else "为空"

    if formulas:
        summary += "请在副本中重新计算公式并保存，核对后再导入。"
    for row, col, letter, label in partial:
        n = row["number"]
        row["context"] += f" · {letter}{n} {label}{reason(n, col)}，该项未带入，请核对后补填"
    if records and not skipped:
        records[0]["context"] += " · " + summary
        return
    notes = [summary]
    for n in skipped:
        notes.append(f"第 {n} 行未带入：F{n} 历史价{reason(n, 6)}，AB{n} 用量{reason(n, 28)}。")
    # Keep the F/AB lines intact for the signed source locator.
    notes.extend(warning for warning in skipped.values() if warning)
    if records:
        records[0].setdefault("code_checks", []).extend(notes)
    else:
        raise ValidationError([recovery, *notes])


def _plan_discrepancies(records, val):
    """Cross-check the original plan. Never turn a cached carton range into a receipt."""
    if not records or val(12, 6) != "箱号" or val(12, 14) != "箱数":
        return
    ranges = []
    issues = []
    for record in records:
        n = record["number"]
        cells = [val(n, c) for c in (6, 7, 14)]
        if not any(cells):
            continue
        counts = [val(n, c) for c in (12, 13)]
        if not all(re.fullmatch(r"[0-9]{1,12}", x) and int(x) > 0 for x in cells + counts):
            issues.append(f"第 {n} 行的 F、G 箱号或 N 箱数缺失或不是正整数，请核实尾箱。")
            continue
        start, end, boxes, qty, pack = map(int, cells + counts)
        if end - start + 1 != boxes or boxes != (qty + pack - 1) // pack:
            issues.append(f"F{n} 至 G{n} 的箱号范围、N{n} 箱数与 L{n}、M{n} 计算结果不一致，请核实尾箱。")
        if end >= start:
            ranges.append((start, end, n))
    previous = None
    for start, end, n in sorted(ranges):
        if previous and start <= previous[0]:
            issues.append(f"第 {previous[1]} 行与第 {n} 行的箱号重叠，请先核对原生产单。")
        if not previous or end > previous[0]:
            previous = end, n
    if issues:
        records[0]["import_warnings"] = issues


def extract(rows,tab, *, code_source=None, padded_codes=()):
    def val(n,c, *, limit=180):
        if n>len(rows) or c>len(rows[n-1]):
            return ""
        x=rows[n-1][c-1]
        return "" if x is None else str(x).strip()[:limit]
    def numeric_text(n, c):
        # Check before int/Decimal can discard separators or a clipped prefix can look valid.
        value = val(n, c, limit=181)
        return value if len(value) <= 180 and "_" not in value else ""
    result=[]
    def add(n,fields,context):
        values={k:v for k,v in fields.items() if v and k in SECTIONS[tab][1]}
        for key in ("seconds", "usage"):
            if key in values and tab in ("labor", "cost"):
                field = SECTIONS[tab][1][key]
                measured = _measurement(values[key], field)
                if measured != values[key]:
                    context += f" · {field.label}已按表单精度取到小数点后 {field.decimal_places} 位，请核对"
                    values[key] = measured
        if values:
            result.append({"number":n,"values":values,"context":context,
                           "display":[(SECTIONS[tab][1][k].label,v) for k,v in values.items()]})
    if tab in ("design","pack") and val(12,2)=="产品编号" and val(12,13)=="装箱率":
        if tab == "pack" and val(12,6) == "计划首箱":
            require(False, "生产指令单中的计划箱号不能当作实际装箱记录，请按确认后的装箱数据登记。")
        seen_codes = {}
        mark_counts, instructions, codes = _mark_instructions(rows)
        skipped = []
        design = SECTIONS["design"][1]
        # Validate whole design cells. A prefix can be a different colour, SKU or valid barcode.
        limit = None if tab == "design" else 180
        duplicate_item = val(12, 4) == val(12, 2)
        for n in range(13, min(len(rows), 512) + 1):
            sku, part = val(n, 2, limit=limit), val(n, 4, limit=limit)
            item = sku or part
            # Totals and shipping marks below the detail block are not order lines.
            if any(re.fullmatch(r"(?:合计|小计|总计|(?:sub)?total|grand total)[:：]?",
                                             val(n,col), re.I) for col in (1, 2, 4)):
                continue
            qty, pack = val(n,12,limit=None), val(n,13,limit=None)
            if not (qty or pack or val(n,1).isdecimal() or val(n,3) or val(n,5) or val(n,8)):
                continue
            problems = []
            if not item:
                # A merged continuation has no independent code. Never fill it down.
                if not ((val(n,1).isdecimal() and (qty or pack)) or (val(n,5) and qty and pack)):
                    continue
                problems.extend((f"B{n} 缺少产品编号", f"D{n} 编号为空"))
            elif duplicate_item and part:
                # D cannot safely supply the customer part under a repeated product header.
                problems.extend((f"B{n} 产品编号表头重复", f"D{n} 编号用途不明，请核对原表"))
            for col, letter in ((2, "B"), (4, "D")):
                if (n, col) in padded_codes:
                    problems.append(f"{letter}{n} 编号含补零格式，请按原表核对并改为文本")
            for col, value, key in (("L", qty, "qty"), ("M", pack, "per_box")):
                # Only literal whole counts or usable cached counts. Never evaluate a formula.
                if not value.isdecimal() or len(value) > 180 or not 1 <= int(value) <= design[key].max_value:
                    problems.append(f"{col}{n} {design[key].label}缺失或无效")
            request = val(n,3,limit=None) if tab == "design" else ""
            if len(request) > design["request"].max_length:
                problems.append(f"C{n} 客户原话超过 {design['request'].max_length} 字")
            notes = ["生产指令 · 请核对条码前导零和箱号"]
            name = val(n, 5, limit=limit)
            color = val(n, 8, limit=limit)
            color_ref = f"H{n}"
            if val(12,9) in ("参考颜色图片", "中文颜色", "中文色名"):
                local = val(n, 9, limit=limit)
                if re.search("[一-鿿]", local):
                    color_ref = f"H{n}/I{n}" if color else f"I{n}"
                    color = " · ".join(dict.fromkeys(filter(None, (color, local))))
                else:
                    notes.append("缺中文颜色，请按确认样补核")
            unit_code, box_code = (barcode(val(n, c, limit=limit)) for c in (10, 11))
            if tab == "design":
                for ref, key, value in ((f"B{n}" if sku else f"D{n}", "item", item),
                                        (f"D{n}", "customer_part", part), (f"E{n}", "name", name),
                                        (color_ref, "color", color), (f"J{n}", "code", unit_code),
                                        (f"K{n}", "carton_code", box_code)):
                    field = design[key]
                    if len(value) > field.max_length:
                        problems.append(f"{ref} {field.label}超过 {field.max_length} 字")
            if problems:
                skipped.append(f"第 {n} 行（{'、'.join(problems)}）")
                continue
            per_box = int(pack)
            tail = int(qty) % per_box
            for label, fixed in mark_counts.items():
                if fixed != per_box:
                    notes.append(f"{label}写了 {fixed} 件，本款每箱 {per_box} 件，不能照抄")
            if tail:
                notes.append(f"尾箱 {tail} 件，需单独标注和称重")
            for (_, label), value in zip(BARCODES, (unit_code, box_code)):
                if not value:
                    continue
                problem = barcode_error(value)
                if problem:
                    notes.append(f"{label}：{problem}")
                if value in seen_codes:
                    notes.append(f"{label}与第 {seen_codes[value]} 行重复")
                seen_codes[value] = n
            width, length = roll_dimensions(name)
            if tab == "design":
                notes.append(f"从品名读到 {width} × {length}，请确认" if length else "未识别明确带宽和卷长，请核对")
            add(n,dict(item=item,name=name,customer_part=part,request=request,
                color=color,code=unit_code,carton_code=box_code,qty=qty,per_box=pack,
                first=val(n,6),length=val(n,15) if tab=="pack" else length,width=val(n,16) if tab=="pack" else width,
                height=val(n,17),net=val(n,20),gross=val(n,22)), " · ".join(notes))
        if skipped:
            warning = "本表未带入：" + "；".join(skipped) + "。请核对原表，公式请重新计算并保存。"
            require(result, warning)
            result[0]["context"] = warning + " · " + result[0]["context"]
        if tab == "design":
            check_rows(result)
        _plan_discrepancies(result, val)
        if result and instructions:
            result[0]["packing_notes"] = instructions
        if result:
            result[0]["buyer_hints"] = _buyer_hints(codes,result,val)
    elif tab=="material" and val(12,2)=="参考图片" and val(12,1)=="序号":
        # The contract's order quantity is not usage per finished item.
        header = "".join(val(12,4).split())
        units = re.findall(r"[(（/](码|米|件|卷|公斤|千克|箱)(?:[)）]|$)", header)
        unit = units[0] if len(units) == 1 else ""
        price_field = SECTIONS[tab][1]["unit_price"]
        totals, skipped, blank_details = [], [], set()
        # Surface the original terms for confirmation. Never infer a price from free text.
        terms = list(dict.fromkeys(val(n,1) for n in range(13,min(len(rows),512)+1)
                                   if "备品" in val(n,1)))
        for n in range(13,min(len(rows),512)+1):
            name, quantity, price = val(n,3), val(n,4), val(n,5, limit=181)
            labels = {"".join(val(n,c).split()).rstrip("：:") for c in range(1,7)}
            if labels & {"合计", "总计", "本单合计", "本单总计"}:
                totals.append(n)
                continue
            if any(re.fullmatch(r"(?:本页|本单|本批)?(?:合计|小计|总计)", label) for label in labels):
                continue
            serial = val(n,1)
            if not serial.isdigit() and (not name or _CONTRACT_NOTE.match(serial) or _CONTRACT_NOTE.match(name)):
                continue
            # Read one character beyond the display limit to reject truncated numeric prefixes.
            bad_price = len(price) > 180 or "_" in price
            price_note = ""
            try:
                if bad_price:
                    raise ValidationError("采购单价格式有误")
                price_field.clean(price)
            except ValidationError:
                price_note = (f" · E{n} 原表单价格式有误" if price else " · 原表单价为空") + "，请补填采购单价"
                price = ""
            if not _contract_number(quantity):
                # A description alone can be prose. A price (even zero), amount or
                # explicit nonpositive count corroborates an unnumbered detail.
                if (serial.isdigit() or price or bad_price or _contract_number(val(n,6)) is not None
                        or _contract_number(quantity.removeprefix("-")) is not None
                        or (not serial and _CONTRACT_QUANTITY_HINT.fullmatch(quantity))):
                    skipped.append(n)
                elif not serial and not quantity:
                    blank_details.add(n)
                continue
            context = f"合同采购量 {quantity} {unit or '（请核对单位）'}"
            if val(n,7):
                context += " · " + val(n,7)
            context += price_note
            if not (name or unit or price):
                skipped.append(n)
                continue
            add(n, dict(name=name, unit=unit, unit_price=price), context)
        if gaps := _contract_formula_gaps(code_source, blank_details):
            skipped = sorted(skipped + gaps)
        if skipped and not result:
            raise ValidationError(_contract_quantity_notice(skipped))
        if result:
            _contract_review(result, val, unit, totals, skipped)
            clauses = [val(n,1) for n in range(13,min(len(rows),512)+1)]
            result[0]["contract_checks"].extend(_remark_checks(clauses))
            # Inspect both contract clauses and line notes before applying one
            # shared roll size. The 180-character display cap can hide an exception.
            def roll_notes(column):
                return (str(row[column]) for row in rows[12:512]
                        if len(row) > column and row[column] is not None)
            _contract_rolls(result, val, unit, roll_notes(0), roll_notes(6))
        if result and terms:
            result[0]["spare_terms"] = terms
            # Spare terms come first in the bounded selection review. Prioritize
            # the omission if those terms would crowd it out of the 8 notes / 640 chars.
            if skipped and (len(terms) >= 8 or sum(map(len, terms)) + len(result[0]["contract_checks"][0]) > 640):
                result[0]["context"] = "本表未带入：" + result[0]["contract_checks"][0] + " · " + result[0]["context"]
    elif tab=="labor" and val(1,2)=="工时分析":
        for n in (5,14,23):
            if not val(n,4):
                continue
            seconds = numeric_text(n, 4)
            note = "计时表 · 请核对是否已折为每件秒数，再填写当前工价和有效时间"
            if not seconds:
                note += f" · D{n} 秒数无效，未带入，请核对后手填"
            add(n, dict(process=val(n-1,2), seconds=seconds, pieces="1"), note)
        if result:
            measured = {operation(r["values"].get("process", "")) for r in result if "seconds" in r["values"]}
            result[0]["scope_gaps"] = list(sheet_scope(rows, measured))
            if "实际" in val(5, 10) and "工价" in val(5, 10):
                result[0]["import_warnings"] = [
                    "J5 下方列有实际工价。请分开核对计时、计件和理论折损，不能用理论时薪直接结算。"]
    elif tab in ("design","cost") and val(3,4)=="产品描述" and val(3,14)=="装箱率":
        skipped = {}
        for n in range(4,513):
            # A missing carton quantity should not hide a described product.
            if val(n,2) and (val(n,14) or val(n,4) or val(n,5)):
                notes = ["展会报价"]
                packing_warning = ""
                pack = numeric_text(n, 14)
                if not val(n, 14):
                    notes.append("缺装箱率，请手填")
                else:
                    try:
                        SECTIONS["design"][1]["per_box"].clean(pack)
                    except ValidationError:
                        packing_warning = f"N{n} 装箱率应为正整数，请核对后手填"
                        notes.append(packing_warning)
                        pack = ""
                fields = dict(item=val(n,2), name=val(n,4), width=val(n,5), length=val(n,9), per_box=pack)
                if tab == "cost":
                    for col, key in ((6, "old"), (28, "usage")):
                        value = val(n, col, limit=181)
                        # Decimal removes underscores, even repeated ones in a pasted price.
                        if not value or len(value) > 180 or "_" in value:
                            continue
                        field = SECTIONS[tab][1][key]
                        try:
                            field.clean(_measurement(value, field) if key == "usage" else value)
                        except ValidationError:
                            continue
                        fields[key] = value
                    if "old" not in fields and "usage" not in fields:
                        skipped[n] = packing_warning
                        continue
                notes.append("核实原币种和用量单位，不沿用推算的工厂价格")
                add(n, fields, " · ".join(notes))
        audit_codes(val, result, code_source)
        sheet_fees(val, result)
        if tab == "cost":
            _fair_cost_notes(val, result, skipped, code_source)
    require(result,"未找到可带入的行，请检查左起第一张表的表头和数值，或直接手填。")
    return result
