"""Printable order instructions. Draft numbers do not assign physical cartons."""
from decimal import Decimal
from io import BytesIO
import re
from unicodedata import normalize

from django.http import HttpResponse
from django.utils import timezone
from django.core.exceptions import ValidationError

from .trade_bom import ribbon_width_label
from .trade_samples import proof_source
from .trade_dispatch import write_cell
from .trade_instruction_marks import append_schematics, verified_ranges
from .trade_packing import carton_measurements, carton_range_issue


def instruction_swatches(items, files):
    """Only this export. Do not persist uploads or copy their original metadata."""
    from PIL import Image, ImageOps

    fields = {f"swatch_{row.pk}": code for code, row in items.items()}
    if len(files) > 48 or sum(f.size for _, group in files.lists() for f in group) > 6*1024**2:
        raise ValidationError("每次最多附 48 张色样图，合计不超过 6 MB。")
    photos = {}
    for key, group in files.lists():
        if key not in fields or len(group) != 1:
            raise ValidationError("色样图与本单款式无法一一对应，请刷新后重新选择。")
        code, upload = fields[key], group[0]
        try:
            with Image.open(upload, formats=("JPEG", "PNG")) as im:
                if im.width * im.height > 12_000_000 or getattr(im, "is_animated", False):
                    raise ValidationError(f"{code} 请使用不超过 1200 万像素的静态色样图。")
                thumb = ImageOps.exif_transpose(im)
                thumb.thumbnail((280, 200), Image.Resampling.LANCZOS)
                clean = Image.new("RGB", thumb.size, "white")
                rgba = thumb.convert("RGBA")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                data = BytesIO()
                clean.save(data, format="PNG")
                photos[code] = data.getvalue()
        except (Image.DecompressionBombError, OSError, ValueError, SyntaxError, OverflowError):
            raise ValidationError(f"{code} 的色样图无法读取，请重新选择有效的 JPG 或 PNG。") from None
    return photos


# Front/side marks can insert a carton number or range before QUANTITY / QTY.
# Keep that number separate from the contents, and avoid treating 未满箱 as 满箱.
_CASE_ROLE = (
    r"(每箱|整箱|(?<![\w\u4e00-\u9fff])满箱|尾箱|装箱率)\s*(?:装\s*)?(?:[:=]\s*)?"
    r"(?:(?:(?:#\s*)?[0-9]{1,8}(?:[-–][0-9]{1,8})?\s+)?(?:QTY|QUANTITY)\.?(?:\s*[:=]\s*|\s+))?"
)
_CASE_COUNT = r"([0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})"
_PIECES = r"(?:PCS?|PIECES?|ROLLS?)"
_CARTON_TOTAL = re.compile(
    rf"(?:总箱数|TOTAL\s+(?:CARTONS?|CTNS?))\s*[:=]?\s*{_CASE_COUNT}\s*箱?"
    rf"|TOTAL\s*[:=]?\s*{_CASE_COUNT}\s*(?:CARTONS?|CTNS?)", re.ASCII)
_CASE_QUANTITY = re.compile(
    # Only an explicit carton role makes a bare piece/roll unit a carton count.
    rf"{_CASE_ROLE}{_CASE_COUNT}\s*(?:(?:件|个|卷)(?!\s*/\s*(?:袋|包|盒|组|套|PACK\b|BAG\b))|{_PIECES}\b(?!\s*(?:/|PER\b)))"
    rf"|(?:{_CASE_ROLE}|(?<![A-Z0-9_.,/$¥€£+-]))"
    rf"{_CASE_COUNT}\s*(?:EACH|{_PIECES}\s*(?:/|PER)\s*(?:CTN|CARTON|BOX|CASE))\b", re.ASCII)
_PRICE = re.compile(r"(?:[$¥€£]|\b(?:USD|EUR|GBP|RMB|CNY|HKD|JPY))\s*$", re.ASCII)
_PICTURE = re.compile(
    r"如图|见(?:附|上|下)?图(?!号)|按(?:附|上|下)?图(?:示|包装)|"
    r"\bAS\s+(?:SHOWN|PICTURED)\b|\b(?:SEE|AS PER)\s+(?:THE\s+)?(?:ATTACHED\s+)?(?:PICTURE|DIAGRAM|PHOTO)\b",
    re.ASCII)


# Keep a Unicode boundary after 箱 even though the other mark patterns use ASCII.
# A comma can separate two instructions, but must not split an invalid grouped count.
_RATE_SUFFIX = re.compile(
    rf"(?:{_CASE_ROLE}|(?<![A-Z0-9_./$¥€£+-])(?<![0-9],))"
    rf"{_CASE_COUNT}\s*(?:[件个卷]\s*/\s*(?:箱|CTNS?|CARTONS?|BOX(?:ES)?|CASES?)"
    rf"|{_PIECES}\s*/\s*箱|{_PIECES}\s*(?:/|PER)\s*(?:CTNS|CARTONS|BOXES|CASES))"
    r"(?u:\b)(?!\s*/)", re.ASCII)
_RANGE_END = re.compile(r"[0-9]\s*[-–—~/至到]\s*$")


def _count_text(text):
    # Accept full-width digits without converting superscripts into order quantities.
    literal = "".join("_" if c.isnumeric() and not c.isdecimal() else c for c in text)
    return normalize("NFKC", literal).upper()


def _suffix_counts(normalized):
    for match in _RATE_SUFFIX.finditer(normalized):
        role, amount = match.groups()
        prefix = normalized[:match.start()]
        if not role and (_PRICE.search(prefix) or _RANGE_END.search(prefix)):
            continue
        yield role, int(amount.replace(",", ""))


_FIRST_STYLE_ROW = 13


def _packing_warning(text, designs, *, total_boxes=None, product_name=False):
    """Check fixed quantities against planned carton contents, including a short last carton."""
    normalized = _count_text(text)
    counts = list(_suffix_counts(normalized))
    text = normalized if product_name else normalize("NFKC", text).upper()
    for match in _CASE_QUANTITY.finditer(text):
        # An English unit does not cancel an explicit full, tail or per-carton label.
        cn_role, cn_count, en_role, en_count = match.groups()
        role = cn_role or en_role
        # A standalone EACH price, range endpoint or compound unit in a name is not a carton rate.
        if product_name and not role and (
            match[0].endswith("EACH") or _RANGE_END.search(text[:match.start()])
            or re.match(r"\w|\s*/", text[match.end():])
        ):
            continue
        if role or not _PRICE.search(text[:match.start()]):
            counts.append((role, int((cn_count or en_count).replace(",", ""))))
    reasons = []
    # Compare standalone order totals only. Carton numbers and units per carton are separate.
    if total_boxes is not None and (total := _CARTON_TOTAL.fullmatch(text)):
        if int((total[1] or total[2]).replace(",", "")) != total_boxes:
            reasons.append(f"原文总箱数与计划不符（整单 {total_boxes} 箱），请核实后更正箱唛。")
    # Shared marks use the same style order as the first worksheet.
    affected = []
    for row, design in enumerate(designs if counts else (), _FIRST_STYLE_ROW):
        qty, per = int(design.details["qty"]), int(design.details["per_box"])
        full, tail = per if qty >= per else None, qty % per or None
        expected = {"每箱": (per,), "装箱率": (per,), "整箱": (full,), "满箱": (full,),
                    "尾箱": (tail,), None: (full, tail)}
        # A shared mark cannot rely on one style's tail when it also has full cartons.
        if len(designs) > 1 and full is not None:
            expected[None] = (full,)
        if all(n in expected[label] for label, n in counts):
            continue
        if len(designs) == 1:
            plan = "，".join(f"{label} {n} 件" for label, n in (("整箱", full), ("尾箱", tail)) if n)
            reasons.append(f"原文件数与计划不符（{plan}），请核实后更正箱唛。")
        else:
            if not affected:
                reasons.append("原文件数不能用于所有款式，请逐款核对整箱和尾箱件数。")
            code = " ".join(design.details["item"].splitlines())
            affected.append(f"首表第 {row} 行 · 款号 {code}")
    # A colour swatch does not establish that a packing illustration is attached.
    if not product_name and _PICTURE.search(text):
        reasons.append("未附经核实的包装图。色样不能代替包装图，请向负责人索取并核实。")
    return "\n".join(["".join(reasons), *affected])


def _weight_cells(pack, key, full, tail):
    """Keep a known full-carton value when only the historical tail weight is missing."""
    first, total = None, Decimal(0)
    for field, count in ((key, full), ("tail_" + key, int(bool(tail)))):
        if not count:
            continue
        raw = pack.get(field)
        if raw in (None, ""):
            return first, "未填 · 待核对"
        value = Decimal(raw)
        if value == 0:
            return first, "零值 · 待核对"
        if first is None:
            first = value
        total += value * count
    return first, total


def instruction_book(order, snapshot, swatches=None):
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    from openpyxl.styles import Alignment, Font, PatternFill

    book = Workbook()
    swatches = swatches or {}
    sheet = book.active
    sheet.title = "生产指令单"
    notes = book.create_sheet("工艺与包装要求")
    instructions = book.create_sheet("印刷要求与长说明")
    checks = snapshot["groups"]["review"]
    review = checks[-1].details if checks else {}
    # Keep the last review visible for comparison without presenting it as current approval.
    review_notice = review_source = ""
    if not snapshot["approved"]:
        if review.get("decision") == "退回修改":
            review_notice, review_source = "退回修改 · ", "退回记录 · "
        elif review.get("decision") == "核对通过":
            review_notice, review_source = "需重新核对 · ", "上次核对记录 · "
    status = "指令已核对" if snapshot["approved"] else review_notice + "尚未核对通过 · 请勿投产"
    title = f"生产指令单　{order.number}　R{order.revision}　{status}"
    blue = PatternFill("solid", fgColor="193754")
    gray = PatternFill("solid", fgColor="EFF4F8")
    warn = PatternFill("solid", fgColor="FFF2CE")
    heading = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
    body = Font(name="Microsoft YaHei", size=10, color="183249")
    align = Alignment(wrap_text=True, vertical="center")

    def output(ws, row, values, *, header=False, height=28):
        for col, value in enumerate(values, 1):
            c = ws.cell(row, col)
            write_cell(c, value)
            c.font, c.alignment = heading if header else body, align
            if header:
                c.fill = blue
            elif value == "待核对":
                c.fill = warn
            elif row % 2 == 0:
                c.fill = gray
        ws.row_dimensions[row].height = height

    def banner(ws, row, message, *, header=False, height=25):
        ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=23 if ws is sheet else 5)
        output(ws, row, [message], header=header, height=height)

    for ws, sizes, first in (
        (sheet, (6, 16, 30, 16, 26, 10, 10, 17, 15, 17, 17, 10, 10, 9, 8, 8, 8, 12, 12, 10, 11, 10, 11), _FIRST_STYLE_ROW),
        (notes, (18, 42, 35, 28, 36), 4),
        (instructions, (18, 42, 35, 28, 36), 3),
    ):
        for col, size in enumerate(sizes, 1):
            ws.column_dimensions[get_column_letter(col)].width = size
        ws.freeze_panes = "C"+str(first)
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A3 if ws is sheet else ws.PAPERSIZE_A4
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_margins.left = ws.page_margins.right = 0.35
        ws.page_margins.top = ws.page_margins.bottom = 0.55
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.print_title_rows = f"1:{first-1}"
        ws.oddFooter.center.text = f"TradeLoom  R{order.revision}     &P / &N"
        banner(ws, 1, title, header=True, height=36)
    long_text = []

    def checked(code, label, value, *, total_boxes=None, product_name=False):
        if value:
            items = snapshot["items"]
            designs = [items[code]] if code is not None else items.values()
            reason = _packing_warning(value, designs, total_boxes=total_boxes, product_name=product_name)
            if reason:
                long_text.append((code or "整单", label, value, reason))
                return "包装待核对 · 见第三页签"
        return value

    current = review.get("start_box")
    for row, line in enumerate((
        f'{review_source}客户 PO　{review.get("buyer_po") or "待核对"}　　 下单日　{review.get("placed") or "待核对"}',
        f'交期（不可延误出货日）　{order.due}　　 每箱毛重上限　{str(order.carton_limit)+" kg" if order.carton_limit else "待核对"}',
        f'{review_source}确认样依据　{checked(None, "确认样依据", review.get("sample")) or "待核对"}',
        f'{review_source}计划首箱　{current or "待核对"}　　 已确认的实际箱号见第二页签。计划号不能直接印刷。',
        "卷标与箱标按原编号保留。色号以确认样为准，未附图的请核对原样。",
        "装箱前尺寸、重量可能未登记，空缺不能按零计算。尺寸单位 cm，体积 m³，重量 kg。",
        "净毛重按整箱列单箱值，尾箱重量单独计入总数。未满一整箱时单箱栏显示尾箱值。",
        "工艺见第二页签，包装要求、长说明与正侧唛示意见第三页签。" + (
            f"本次导出选附的色样图（{timezone.localdate()}），未随单保存，不代表图稿已获批准。"
            if swatches else "仅按已保存的本单资料生成。"),
        "箱号为计划范围，按款式录入顺序连续编号。缺少首箱编号时请在核对指令时填写。",
        "发给车间前，请核对确认样、做法、用量和交期。",
    ), 2):
        banner(sheet, row, line, height=19)
    output(sheet, _FIRST_STYLE_ROW - 1, ["序号", "产品编号", "产品描述", "Customer Part", "中文品名描述", "计划首箱", "计划尾箱",
                       "颜色编号", "色样核对", "每卷条码", "外箱条码", "数量", "装箱率", "箱数", "长", "宽", "高",
                       "每箱体积", "总体积", "净重/箱", "总净重", "毛重/箱", "总毛重"], header=True, height=42)
    banner(notes, 2, f'交期 {order.due}　箱号以实际登记为准。未确认请勿印刷。')
    output(notes, 3, ["产品编号", "工厂做法", "包材及选配", "印刷与箱号", "确认样"], header=True)
    quantity = boxes = unknown = 0
    range_issue = carton_range_issue(snapshot["packs"])

    def fit(code, label, value, limit, prefix=""):
        value = checked(code, label, value)
        if prefix:
            value = prefix + "\n" + (value or "")
        if not value or len(value) <= limit and value.count("\n") < 3:
            return value
        long_text.append((code, label, value, ""))
        return value[:limit//2] + "…（见长说明）"
    blocks = []
    disputed = 0
    total_net = total_gross = volume = Decimal(0)
    for i, (code, item) in enumerate(snapshot["items"].items(), 1):
        d = item.details
        qty, per = int(d["qty"]), int(d["per_box"])
        count = (qty + per - 1)//per
        quantity += qty
        boxes += count
        end = current + count - 1 if current else None
        pack = snapshot["packs"].get(code)
        actual = "未登记实际箱号"
        sizes = [None]*9
        marks = verified_ranges(code, item, pack, count) if pack and not range_issue else None
        warning = ""
        if marks:
            p = pack.details
            dims, vol = carton_measurements(p, count)
            full, tail = divmod(qty, per)
            net, net_sum = _weight_cells(p, "net", full, tail)
            gross, gross_sum = _weight_cells(p, "gross", full, tail)
            sizes = [side if side is not None else "待核对" for side in dims]
            sizes += [vol, vol*count] if vol is not None else ["待核对", "待核对"]
            sizes += [net, net_sum, gross, gross_sum]
            volume = volume + vol*count if volume is not None and vol is not None else None
            total_net = total_net + net_sum if total_net is not None and isinstance(net_sum, Decimal) else None
            total_gross = total_gross + gross_sum if total_gross is not None and isinstance(gross_sum, Decimal) else None
            actual = f'{p["first"]}–{p["end"]} · 已登记确认'
            if current and p["first"] != current:
                warning = "登记箱号与计划不符 · 请核对"
                actual += "（与计划不符）"
        elif pack:
            disputed += 1
            sizes = ["待核对"] * 9
            warning = actual = "实际箱号与箱唛待核对"
        else:
            unknown += 1
        blocks.append((_FIRST_STYLE_ROW + i - 1, d, current, marks, warning))
        output(sheet, _FIRST_STYLE_ROW + i - 1, [i, code, fit(code, "产品描述", d.get("request"), 48), d.get("customer_part"),
                             checked(code, "中文品名描述", d["name"], product_name=True), current, end,
                             d["color"], None if code in swatches else "核对原样",
                             d.get("code"), d.get("carton_code"), qty, per, count, *sizes], height=51)
        if code in swatches:
            from openpyxl.drawing.image import Image as SheetImage
            from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
            from openpyxl.drawing.xdr import XDRPositiveSize2D
            from openpyxl.utils.units import pixels_to_EMU

            photo = SheetImage(BytesIO(swatches[code]))
            scale = min(88 / photo.width, 60 / photo.height, 1)
            photo.width, photo.height = photo.width * scale, photo.height * scale
            # Inset the swatch from the repeated header and keep it inside its 51pt style row.
            pad = pixels_to_EMU(4)
            anchor = AnchorMarker(col=8, row=_FIRST_STYLE_ROW+i-2, colOff=pad, rowOff=pad)
            size = XDRPositiveSize2D(cx=pixels_to_EMU(photo.width), cy=pixels_to_EMU(photo.height))
            photo.anchor = OneCellAnchor(_from=anchor, ext=size)
            sheet.add_image(photo)
        width = ribbon_width_label(d, include_fabric=True)
        terms = d.get("term_review") or {}
        pack_line = ""
        if (terms.get("reviewed") and "piece_is_roll" in terms.get("checked", []) and
                "per_box" in terms.get("suggested", {})):
            pack_line = f"整箱按{per}卷一箱，尾箱按实际余量核对"
        packaging = "\n".join(filter(None, (pack_line, width, d.get("length"), d.get("paper"), d.get("options"))))
        output(notes, i+3, [code, fit(code,"工厂做法",d.get("spec"),100), fit(code,"包材与选配",packaging,80),
                            fit(code, "印刷与箱号", d.get("print_note"), 65, prefix=actual),
                            fit(code,"确认样",d.get("sample"),80)], height=75)
        current = end+1 if end else None
    total_row = _FIRST_STYLE_ROW + len(snapshot["items"])
    incomplete = unknown or range_issue or disputed
    output(sheet, total_row, ["合计"]+[""]*10+[quantity, "", boxes, "", "", "", "",
            "待核对" if incomplete or volume is None else volume, "", "待核对" if incomplete or total_net is None else total_net, "",
            "待核对" if incomplete or total_gross is None else total_gross], header=True)
    notice = f"还有 {unknown} 款没有装箱记录。" if unknown else ""
    if range_issue:
        notice = range_issue + "箱数仅为计划数量，实际装箱合计待核对。"
    elif total_net is None or total_gross is None:
        notice = "装箱重量待核对，请逐款核对整箱和尾箱记录。"
    if volume is None:
        notice += "箱规或体积待核对。"
    if disputed:
        notice += f"另有 {disputed} 款装箱数据或确认凭据待核对，暂不列实际箱唛。"
    banner(sheet, total_row+1, notice or "装箱尺寸与重量按本版登记值汇总。")
    banner(instructions, 2, review_source + "包装与印刷要求 · Remarks", header=True)
    for line in (review.get("remarks") or "待核对").splitlines():
        if line.strip():
            line = checked(None, "包装与印刷要求", line.strip(), total_boxes=boxes)
            for start in range(0, len(line), 240):
                chunk = line[start:start+240]
                banner(instructions, instructions.max_row+1, chunk, height=max(32, (len(chunk)//60+1)*20))
    # Checkpoints survive revisions. Resolve the saved source, never the latest seal by style alone.
    proofs = {str(row.pk): row for row in snapshot["groups"].get("proof", ())}
    for code, design in snapshot["items"].items():
        ids = getattr(design, "proof_ids", ())
        for index, point in enumerate(getattr(design, "proof_checks", ())):
            row = proof_source(proofs, ids[index], code, point) if index < len(ids) else None
            label = "产前样核对点 · 来源待核对"
            if row:
                source = row.details["design_id"]
                current = source == design.pk
                style = "本款式" if current else "旧款式"
                status = "本版最新" if current and row == snapshot["proofs"].get(code) else "历史"
                label = (f"产前样核对点 · {style}记录 #{source} · {status}产前样记录 #{row.pk}"
                         f" · {timezone.localdate(row.created)} 登记为{row.details['decision']}")
            check = checked(code, label, point)
            banner(instructions, instructions.max_row+1, f"{code} · {label}　{check}", height=96)
    packaging_hold = any(reason for _, _, _, reason in long_text)
    if packaging_hold:
        # The repeated print title warns on every sheet without changing the saved order review.
        hold = "包装待核对 · 请勿投产或印刷 · 见第三页签"
        if not snapshot["approved"]:
            hold = review_notice + "尚未核对通过 · " + hold
        for ws in book:
            write_cell(ws["A1"], f"生产指令单　{hold}　{order.number}　R{order.revision}")
    for code, label, value, reason in long_text:
        if reason:
            banner(instructions, instructions.max_row+1, f"原文仅供核对 · {label} · {code}", header=True, height=55)
            for line in reason.splitlines():
                banner(instructions, instructions.max_row+1, line, height=52)
        else:
            banner(instructions, instructions.max_row+1, f"{code} · {label}", header=True)
        for paragraph in value.splitlines():
            for pos in range(0, len(paragraph), 240):
                banner(instructions, instructions.max_row+1, paragraph[pos:pos+240], height=96)
    append_schematics(instructions, blocks, packaging_hold)
    for ws in book:
        ws.print_area = ws.dimensions
    out = BytesIO()
    book.save(out)
    response = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="instructions-{order.pk}-r{order.revision}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response
