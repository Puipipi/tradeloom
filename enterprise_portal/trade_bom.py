"""Per-style material estimates. No stock or purchase order writes."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext

from django import forms
from django.core.exceptions import ValidationError

from .trade_attributes import explicit_width_mm
from .trade_forms import ExplicitCheck, count, percentage
from .trade_units import in_metres, METRES_PER_YARD, roll_length


class BillTrial(forms.Form):
    style_codes = forms.MultipleChoiceField(label="选择包装规则相同的款式（不勾选按整单）", required=False,
                                           widget=forms.CheckboxSelectMultiple)
    raw_extra = percentage("主料另备 %（不另备填 0）")
    tubes = count("每卷纸管数", 0)
    discs = count("每卷圆片数", 0)
    per_bag = count("每袋卷数（不用胶袋填 0）", 0)
    roll_labels = count("每卷标签数", 0)
    box_labels = count("每箱标签数", 0)
    rolls = forms.BooleanField(widget=ExplicitCheck, label="已核对所选款式均为一件一卷，胶袋不跨箱")

    def __init__(self, data, snapshot):
        super().__init__(data)
        self.fields["style_codes"].choices = [(key, f'{key} · {r.details["name"]}') for key, r in snapshot["items"].items()]


def rounded_up(quantity, per):
    return (quantity+per-1)//per


def _metres_per_roll(design):
    """Older labels may now parse even though the saved confirmation disagrees."""
    length = roll_length(design.get("length") or "")
    if not length:
        return None
    metres = in_metres(*length)
    size, unit = design.get("roll_size"), design.get("roll_unit")
    if size not in (None, "") or unit:
        if unit not in ("米", "码") or size in (None, ""):
            return None
        confirmed = roll_length(f"{size}{unit}")
        if not confirmed or in_metres(*confirmed) != metres:
            return None
    saved = design.get("length_metres")
    if saved not in (None, ""):
        try:
            if Decimal(str(saved)) != metres:
                return None
        except InvalidOperation:
            return None
    return metres


def _width(design):
    # Imported width columns may describe fabric. Keep both the original and the verified gauge.
    raw = (design.get("width") or "").strip()
    value = design.get("width_mm")
    if value in (None, ""):
        return raw, ""
    try:
        gauge = Decimal(str(value))
        if gauge.is_finite() and Decimal("0.001") <= gauge < 100000 and gauge.as_tuple().exponent >= -3:
            confirmed = f"{gauge.normalize():f}mm"
            label = f"{raw} · {confirmed}" if raw and raw.lower() != confirmed else confirmed
            return label, confirmed
    except InvalidOperation:
        pass
    return "带宽待核对", None


def ribbon_width_label(design, *, include_fabric=False):
    """Keep the original width/material column alongside the gauge used in the bill."""
    label, gauge = _width(design)
    raw = (design.get("width") or "").strip()
    if raw and gauge is None:
        label = f"{raw} · {label}"
    elif raw and raw.lower() == gauge:
        label = raw
    fabric = design.get("fabric") if include_fabric else None
    if fabric and fabric != raw:
        return " · ".join(filter(None, (label, f"面料：{fabric}")))
    return label


def _bill_width(design):
    # The original column sometimes holds a fabric rather than a dimension.
    label, gauge = _width(design)
    stated = explicit_width_mm(design.get("width"))
    if gauge and (stated is None or stated == Decimal(str(design["width_mm"]))):
        return label, gauge
    if gauge == "" and stated is not None and Decimal("0.001") <= stated < 100000:
        return label, f"{stated.normalize():f}mm"
    return (f"{label} · 带宽待核对" if label and gauge is not None else "带宽待核对"), None


def _raw_key(design):
    label, gauge = _bill_width(design)
    return design["name"], label, design["color"].strip(), gauge


def _material_label(design):
    fabric = design.get("fabric")
    return f'{design["name"]} · 面料：{fabric}' if fabric else design["name"]


def bill_trial(snapshot, rules):
    styles = list(dict.fromkeys(rules["style_codes"])) or list(snapshot["items"])
    if not styles:
        raise ValidationError("请先登记款式和每箱件数。")
    result, needs_length = [], []
    totals, raw, cartons = defaultdict(int), defaultdict(Decimal), defaultdict(int)
    fabrics = defaultdict(set)
    labels = {}
    for code in styles:
        design = snapshot["items"][code].details
        fabrics[_raw_key(design)].add(design.get("fabric") or "")
    with localcontext() as ctx:
        ctx.prec = 64
        for code in styles:
            design = snapshot["items"][code].details
            number, per_box = int(design["qty"]), int(design["per_box"])
            full, tail = divmod(number, per_box)
            boxes = full + bool(tail)
            bag = rules["per_bag"]
            bags = full*rounded_up(per_box, bag)+rounded_up(tail, bag) if bag else 0
            counts = dict(qty=number, boxes=boxes, bags=bags, tubes=number*rules["tubes"],
                          discs=number*rules["discs"], roll_labels=number*rules["roll_labels"],
                          box_labels=boxes*rules["box_labels"])
            for name, amount in counts.items():
                totals[name] += amount
            length = _metres_per_roll(design)
            net = gross = None
            if length:
                net = number*length
                gross = net*(100+rules["raw_extra"])/100
                totals["net"] += net
                totals["gross"] += gross
                # Do not merge across differing fabric descriptions or missing identifying attributes.
                key = _raw_key(design)
                combine = all(key[:3]) and key[3] is not None and len(fabrics[key]) == 1
                identity = (*key, "" if combine else code)
                raw[identity] += gross
                labels[identity] = _material_label(design)
            else:
                needs_length.append(code)
            pack = snapshot["packs"].get(code)
            size = " × ".join(str(pack.details[k]) for k in ("length", "width", "height")) if pack else ""
            cartons[size] += boxes
            result.append(dict(code=code, net=net, gross=gross, size=size, **counts))
        materials = [dict(name=k[0], label=labels[k], width=k[1], color=k[2], code=k[4],
                          gross=gross, yards=gross/METRES_PER_YARD)
                     for k, gross in raw.items()]
        return dict(lines=result, needs_length=needs_length, raw=materials, cartons=list(cartons.items()),
                    totals=dict(totals), rules=rules)


def purchase_draft(order, snapshot, trial):
    """Keep requests separate from actual purchases and list existing commitments for review."""
    from io import BytesIO
    from django.http import HttpResponse
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from .trade_dispatch import write_cell

    book = Workbook()
    book.remove(book.active)
    header = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
    blue = PatternFill("solid", fgColor="193754")
    attention = PatternFill("solid", fgColor="FFF2CE")
    align = Alignment(wrap_text=True, vertical="center")

    def append(ws, *values):
        n = ws.max_row + 1 if ws["A1"].value else 1
        ws.row_dimensions[n].height = 36 if n == 1 else 52
        for col, value in enumerate(values, 1):
            cell = ws.cell(n, col)
            write_cell(cell, value)
            cell.alignment = align
            if n == 1:
                cell.font, cell.fill = header, blue
            elif value == "待核对":
                cell.fill = attention

    def table(title, columns, dimensions):
        ws = book.create_sheet(title)
        ws.freeze_panes = "B2"
        ws.print_title_rows = "1:1"
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.oddFooter.center.text = f"TradeLoom  R{order.revision}     &P / &N"
        for i, width in enumerate(dimensions, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        append(ws, *columns.split())
        return ws

    rules = trial["rules"]
    main = table("采购需求草稿", "订单号 版本 款号 类别 规格或条码 毛需求 单位 另备比例 需核实", (19, 9, 18, 14, 38, 18, 9, 13, 34))
    selected = set()
    for line in trial["lines"]:
        code = line["code"]
        selected.add(code)
        item = snapshot["items"][code].details
        common = (order.number, order.revision, code)
        width, gauge = _bill_width(item)
        spec = " · ".join([_material_label(item), width or "带宽待核对", item["color"]])
        missing = [desc for value, desc in ((width and gauge is not None, "带宽"), (line["gross"], "卷长")) if not value]
        append(main, *common, "主料", spec, line["gross"] or "待核对", "米", f'{rules["raw_extra"]}%',
               "请补"+"、".join(missing) if missing else "核对材质和色样")
        for key, title, unit, detail in (
                ("tubes", "纸管", "个", item.get("paper")), ("discs", "圆片", "片", item.get("paper")),
                ("bags", "胶袋", "个", item.get("paper")), ("roll_labels", "卷标", "张", item.get("code")),
                ("box_labels", "箱标", "张", item.get("carton_code")),
                ("boxes", "外箱", "箱", line["size"]+" cm" if line["size"] else "")):
            if line[key]:
                append(main, *common, title, detail or "待核对", line[key], unit, "0%",
                       "核对规格和确认样" if detail else "缺规格或编码")
    summary = table("主料汇总", "品名 带宽 颜色 独立核算款号 含备米数 参考码数", (42, 18, 26, 25, 22, 22))
    for raw in trial["raw"]:
        append(summary, raw["label"], raw["width"] or "待核对", raw["color"], raw["code"], raw["gross"], raw["yards"])
    for code in trial["needs_length"]:
        d = snapshot["items"][code].details
        append(summary, _material_label(d), _bill_width(d)[0], d["color"], code, "待核对", "待核对")
    existing = table("本单已登记备料", "款号 物料编号 名称 采购单号 需求 合格到货 在库 单位", (18, 18, 37, 22, 17, 17, 17, 12))
    for key, mat in snapshot["materials"].items():
        d = mat.details
        if d["item"] in selected:
            append(existing, d["item"], key, d["name"], d["purchase"], mat.required, mat.received, mat.available, d["unit"])
    notes = table("计算依据", "项目 说明", (28, 94))
    append(notes, "范围", f'订单 {order.number} 第 {order.revision} 版，选中 {len(selected)} 款，订单交期 {order.due}。')
    append(notes, "下单前", "这是毛需求，请先核对已登记的采购及库存，再确认净采购量和到料日。未扣库存，未发出采购单。")
    append(notes, "主料", f'每件一卷，另备 {rules["raw_extra"]}%。1 码按 0.9144 米。带宽或长度未核对时请勿直接下单。')
    append(notes, "包材", f'每卷 {rules["tubes"]} 管、{rules["discs"]} 片、{rules["roll_labels"]} 张卷标。每箱 {rules["box_labels"]} 张箱标。')
    append(notes, "胶袋", f'每袋 {rules["per_bag"]} 卷，每箱单独取整。' if rules["per_bag"] else "本次不计胶袋。")
    for code, design in snapshot["items"].items():
        if code in selected:
            for check in getattr(design, "proof_checks", []):
                append(notes, code + " · 产前样核对点", check)
                notes.row_dimensions[notes.max_row].height = 96
    for ws in book:
        ws.auto_filter.ref = ws.dimensions
    output = BytesIO()
    book.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="material-request-{order.pk}-r{order.revision}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response
