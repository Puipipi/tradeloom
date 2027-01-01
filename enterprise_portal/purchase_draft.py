"""Prepare a single supplier's copy from an owner's current purchase lines."""
from collections import defaultdict
from decimal import Decimal, localcontext
from io import BytesIO

from django import forms
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render

from .trade_bom import ribbon_width_label
from .trade_dispatch import write_cell
from .trade_forms import ExplicitCheck
from .trade_instructions import instruction_swatches
from .trade_logic import material_quantities
from .trade_samples import proof_source, proof_status


STANDARD_MINIMUM = Decimal("3")
STANDARD_PAYMENT = "支付 30% 定金，收到合格货后 60 天支付 70% 尾款。"


class Terms(forms.Form):
    buyer = forms.CharField(label="采购方全称", max_length=160)
    supplier = forms.CharField(label="供货方全称", max_length=180)
    edition = forms.CharField(label="修订编号", max_length=48)
    reason = forms.CharField(label="本次修改说明（仅内部留档，不印入采购稿）",max_length=240,required=False)
    dated = forms.DateField(label="修订日期", widget=forms.DateInput(attrs={"type":"date"}))
    use_standard = forms.BooleanField(
        label=f"套用标准条款（每款至少 {STANDARD_MINIMUM}% 免费备品）。{STANDARD_PAYMENT}",
        required=False, widget=ExplicitCheck,
    )
    free_min = forms.DecimalField(label="每款至少免费另备多少 %", required=False,
                                  max_digits=7, decimal_places=4, min_value=0, max_value=100)
    payment = forms.CharField(label="付款条件与起算日", required=False, max_length=600, widget=forms.Textarea(attrs={"rows":2}))
    quality = forms.CharField(label="样品与质量标准", max_length=800, widget=forms.Textarea(attrs={"rows":2}))
    secret = forms.CharField(label="保密与专供约定", max_length=600, widget=forms.Textarea(attrs={"rows":2}))
    breach = forms.CharField(label="交期、违约与追偿约定", max_length=600, widget=forms.Textarea(attrs={"rows":2}))
    confirmed = forms.BooleanField(widget=ExplicitCheck, label="已逐行核对价格、税费、交货地点、色样和允许给该供应商看的内容")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payment"].required_when = "未套用标准条款时必填"

    def clean(self):
        data = super().clean()
        for field in (*self.fields, "action", "revision", "last_copy"):
            key = self.add_prefix(field)
            if hasattr(self.data, "getlist") and len(self.data.getlist(key)) > 1:
                raise ValidationError("合同条款重复提交，请重新核对。")
        if not data.get("use_standard"):
            if self.add_prefix("use_standard") in self.data:
                self.add_error("use_standard", "请重新选择是否套用标准条款。")
            if "payment" in data and not data["payment"]:
                self.add_error("payment", "请填写付款条件与起算日。")
            return data

        if "free_min" in data:
            if data["free_min"] is None:
                data["free_min"] = STANDARD_MINIMUM
            elif data["free_min"] < STANDARD_MINIMUM:
                self.add_error("free_min", f"标准条款要求每款至少 {STANDARD_MINIMUM}% 免费备品。")
        if "payment" in data:
            if data["payment"] and data["payment"] != STANDARD_PAYMENT:
                self.add_error("payment", "付款条件与标准条款不同，请清空此栏或取消套用标准条款。")
            else:
                data["payment"] = STANDARD_PAYMENT
        return data


def _purchase_points(item, latest, sources):
    """Keep each checkpoint's recorded source separate from this design's latest sample."""
    def version(row):
        value = row.details.get("version")
        return value.strip() if isinstance(value, str) and value.strip() else "待核对"

    current = "待确认"
    if latest and latest.details["design_id"] == item.pk:
        current = version(latest)
        if latest.details["decision"] != "确认封样":
            current += "（退回整改）" if latest.details["decision"] == "退回整改" else "（待确认）"

    ids = getattr(item, "proof_ids", ())
    for index, point in enumerate(getattr(item, "proof_checks", ())):
        row = proof_source(sources, ids[index], item.details["item"], point) if index < len(ids) else None
        origin, relation = "待核对", "来源待核对"
        if row:
            origin = version(row)
            design_id = row.details.get("design_id")
            if design_id == item.pk:
                relation = "当前样" if row == latest else "本款式历史样"
            elif design_id is not None:
                relation = "旧款式"
        yield f"来源样版 {origin}（{relation}） · 制稿时当前样版 {current} · {point}"


def _basis(d):
    # Exact, explicitly stated bases only. Always reproduce the original alongside.
    value = "".join((d.get("tax") or "").split()).replace("，", "").replace(",", "")
    delivered = value in {"不含税含到厂运费", "不含税含运费到厂", "不含税含运到厂"}
    yards = d["unit"].strip().casefold() in {"码", "yd", "yds", "yard", "yards"}
    return dict(delivered=delivered, yards=yards)


def current_lines(order, vendor, purchase):
    groups = defaultdict(list)
    items, materials = {}, {}
    for row in order.steps.filter(kind__in=("design","material","proof")).only("pk","kind","details").order_by("pk"):
        d = row.details
        if row.kind == "design":
            items[d["item"]] = row
        elif row.kind == "material":
            materials[d["material"]] = row
        else:
            groups["proof"].append(row)
    latest, pending = proof_status(groups, items)
    sources = {str(row.pk): row for row in groups["proof"]}
    lines = []
    for row in materials.values():
        d = row.details
        if (d["vendor"], d["purchase"]) != (vendor,purchase):
            continue
        item = items.get(d["item"])
        if not item:
            raise ValidationError("找不到物料对应款式，请先核对备料记录。")
        with localcontext() as context:
            context.prec = 60
            required, billed = material_quantities(item.details["qty"], d)
            base = Decimal(str(d["usage"])) * Decimal(str(item.details["qty"]))
            price = Decimal(str(d["unit_price"])) if d.get("unit_price") not in (None,"") else None
            amount = billed * price if price is not None else None
            lines.append(dict(row=row, d=d, **_basis(d), width=ribbon_width_label(item.details), base=base,
                              required=required, billed=billed, amount=amount,
                              proof=list(_purchase_points(item, latest.get(d["item"]), sources)),
                              pending=d["item"] in pending))
    if not lines:
        raise ValidationError("当前物料已不属于这份采购单，请重新核对采购单号和供应商。")
    return lines


def check(lines, minimum):
    problems = []
    for line in lines:
        d = line["d"]
        name = d["material"]
        if line["amount"] is None:
            problems.append(f"{name} 缺少单价，请先补价。")
        if minimum and (d.get("spare_pricing") != "free" or Decimal(str(d["spare"])) < minimum):
            problems.append(f"{name} 未达到约定的免费备品比例，请核对备料。")
        if line["pending"]:
            problems.append(f"{name} 对应的产前样仍待确认。")
        if not all(d.get(k) for k in ("tax","checks","name")):
            problems.append(f"{name} 需要补齐规格、税费、交货和验收要求。")
    if problems:
        raise ValidationError(problems)


def workbook(purchase, revision, lines, terms, photos, *, archived=False):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image
    from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
    from openpyxl.drawing.xdr import XDRPositiveSize2D
    from openpyxl.utils.units import pixels_to_EMU
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.pagebreak import Break

    lines = [dict(line, **_basis(line["d"])) for line in lines]
    book = Workbook()
    sheet = book.active
    sheet.title = "采购合同核对稿"
    details = book.create_sheet("逐款验收与约定")
    for page, repeats in ((sheet,5),(details,2)):
        page.sheet_properties.pageSetUpPr.fitToPage = True
        page.page_setup.orientation = "landscape"
        page.page_setup.paperSize = page.PAPERSIZE_A4
        page.page_setup.fitToWidth, page.page_setup.fitToHeight = 1, 0
        page.print_title_rows = f"1:{repeats}"
        page.page_margins.left = page.page_margins.right = .42
        page.page_margins.top = page.page_margins.bottom = .5
        page.oddFooter.center.text = "&A   &P / &N"
        for i,w in enumerate((8,20,31,18,20,20,20,23,18),1):
            page.column_dimensions[get_column_letter(i)].width=w

    def add(*cells, head=False, height=28):
        n = sheet.max_row + 1 if sheet["A1"].value is not None else 1
        if len(cells)==1:
            sheet.merge_cells(start_row=n,end_row=n,start_column=1,end_column=9)
        for i,value in enumerate(cells,1):
            cell = sheet.cell(n,i)
            write_cell(cell, value)
            cell.font = Font(name="Microsoft YaHei", size=11, bold=head, color="FFFFFF" if head else "19334C")
            cell.alignment = Alignment(vertical="center",wrap_text=True)
            cell.fill = PatternFill("solid",fgColor="20506B" if head else "F0F5FA" if n%2 else "FFFFFF")
        sheet.row_dimensions[n].height = height
        return n

    def paragraph(label, value):
        # Preserve literal spaces and newlines even in manually entered terms.
        text = f"{label}　{value}"
        parts = [line[i:i+65] for line in text.splitlines(keepends=True) for i in range(0, len(line), 65)]
        for i in range(0, len(parts), 2):
            pair = parts[i:i+2]
            add("".join(pair), height=28 * len(pair))

    def compact(value):
        # Keep the full style ID. Long material codes and specs continue on sheet two.
        return value if len(value) <= 48 else value[:20] + "…" + value[-20:] + "（见第二表）"

    status = "留档稿" if archived else "仅供预览，未留档"
    title = f"采购合同核对稿　{purchase}　·　{terms['edition']}　·　{terms['dated']}　·　订单版本 {revision}"
    title_height = 36 if len(title)<=60 else 112
    add(title,head=True,height=title_height)
    add(f"未签署　{status}　应到量含备品，按计费量计算。完整规格、验收和签章栏见第二张表。")
    for label,key in (("采购方","buyer"),("供货方","supplier")):
        add(label+"　"+terms[key], height=28 if len(terms[key])<55 else 92)
    rate = "不含税含运费到厂单价（元）" if all(line["delivered"] for line in lines) else "单价（元，口径见第二表）"
    add("序号","参考图片","款号 / 物料 / 规格","单位","订购量","应到量","计费量",rate,"金额（元）",head=True,height=42)
    with localcontext() as context:
        context.prec = 64
        for i,line in enumerate(lines,1):
            d = line["d"]
            code = d["material"]
            photo = photos.get(code)
            # Keep the quoted unit intact, including any pack size after a shared prefix.
            unit = d["unit"]
            identifiers = [d["item"], compact(code), compact(d["name"])]
            height = max(96 if photo else 60, 19 * sum(1 + len(v)//12 for v in identifiers))
            if len(unit) > 12:
                # The 18-wide unit column fits about seven full-width characters per line.
                height = max(height, min(400, 15 * ((len(unit) + 6) // 7)))
            n = add(i, "" if photo else "未附图", "\n".join(identifiers),
                    unit, *[format(line[k],"f") for k in ("base","required","billed")],
                    str(d["unit_price"]), format(line["amount"],"f"), height=height)
            if photo:
                img = Image(BytesIO(photo))
                scale = min(115/img.width,102/img.height,1)
                img.width, img.height = img.width*scale, img.height*scale
                pad = pixels_to_EMU(4)
                anchor = AnchorMarker(col=1, row=n-1, colOff=pad, rowOff=pad)
                size = XDRPositiveSize2D(cx=pixels_to_EMU(img.width), cy=pixels_to_EMU(img.height))
                img.anchor = OneCellAnchor(_from=anchor, ext=size)
                sheet.add_image(img)
        add(f'合计人民币　{sum(line["amount"] for line in lines):f} 元（按各行原精度合计）',head=True)
    if terms["free_min"]:
        add(f"每款至少另备 {terms['free_min']:f}% 免费备品，计入到货数量。")
    sheet.print_area = f"A1:I{sheet.max_row}"
    sheet = details
    add(title,head=True,height=title_height)
    add(f"未签署　{status}　行号对应第一张表的采购明细，变更后请重新核对。")
    start = 2
    budget = 21 if title_height == 36 else 18

    def keep_together(first):
        nonlocal start
        if first > start and sheet.max_row - start > budget:
            sheet.row_breaks.append(Break(id=first))
            start = first
        while sheet.max_row - start > budget:
            start += budget
            sheet.row_breaks.append(Break(id=start))

    for i,line in enumerate(lines,1):
        first = sheet.max_row
        d = line["d"]
        add(f"第 {i} 行　规格与验收",head=True)
        paragraph("款号", d["item"])
        paragraph("物料与规格", f'{d["material"]}　{d["name"]}　单位 {d["unit"]}')
        paragraph("成品带宽", line["width"] or "未登记，请核对")
        quantity = "订购码数" if line["yards"] else "原单位订购量（未折码）"
        paragraph(quantity, f'{line["base"]:f} {d["unit"]}')
        basis = "不含税含运费到厂单价" if line["delivered"] else "原单价（请核对税费与到厂口径）"
        paragraph(basis, f'{d["unit_price"]} 元 / {d["unit"]}　原约定：{d["tax"]}')
        rule = "免费" if d.get("spare_pricing")=="free" else "计费"
        if Decimal(str(d["spare"])):
            paragraph("另备",f'{d["spare"]}%　{rule}')
        paragraph("计划到货", d["arrival"])
        paragraph("验收",d["checks"])
        if not line["proof"]:
            paragraph("产前样核对", "未登记可供采购使用的整改或核对点，请核对")
        for point in line["proof"]:
            paragraph("产前样核对",point)
        keep_together(first)
    first = sheet.max_row
    for key in ("payment","quality","secret","breach"):
        paragraph(Terms.base_fields[key].label,terms[key])
    if sheet.max_row - first + 3 > budget:
        keep_together(first)
        first = sheet.max_row
    add("采购方签章及日期　　　　　　　　　　　　　　　　　供货方签章及日期",height=65)
    if sheet.max_row-start+2 > budget:
        if first > start and sheet.max_row-first+2 <= budget:
            sheet.row_breaks.append(Break(id=first))
    details.print_area = f"A1:I{details.max_row}"
    stream=BytesIO()
    book.save(stream)
    return stream.getvalue()


def order_copies(order):
    from django.db.models import Exists, OuterRef
    from .models import PurchaseDraft, PurchaseReceipt
    linked = PurchaseReceipt.objects.filter(
        draft_id=OuterRef("pk"), record__order=order, record__vendor=OuterRef("vendor"),
        record__purchase=OuterRef("purchase"))
    return (PurchaseDraft.objects.filter(order=order).defer("content")
            .annotate(linked_receipt=Exists(linked)).order_by("-saved", "-pk"))


def history(order, vendor, purchase):
    return order_copies(order).filter(vendor=vendor, purchase=purchase)


def download(data):
    result = HttpResponse(bytes(data),content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    result["Content-Disposition"] = 'attachment; filename="purchase-review.xlsx"'
    result["X-Content-Type-Options"] = "nosniff"
    return result


def prepare(request, ctx, vendor, purchase):
    from .models import CompanyProfile
    order = ctx["order"]
    posting = request.method == "POST"
    buyer = CompanyProfile.objects.filter(owner=request.user).values_list("name_cn", flat=True).first()
    form = Terms(request.POST if posting else None,
                 initial={"supplier":vendor,"buyer":buyer or "","dated":ctx["now"].isoformat()})
    versions = history(order,vendor,purchase)
    ctx.update(draft_form=form, draft_ref=purchase, vendor=vendor, versions=versions)
    previous = versions.first()
    ctx["last_copy"] = str(previous.pk) if previous else ""
    try:
        lines = ctx["draft_lines"] = current_lines(order,vendor,purchase)
        if posting and form.is_valid():
            if request.POST.get("revision") != str(order.revision):
                raise ValidationError("单据已有更新，请重新核对最新明细后导出。")
            if request.POST.get("action", "download") not in ("archive", "download"):
                raise ValidationError("请重新选择下载或留档。")
            archive = request.POST.get("action") == "archive"
            fields = form.cleaned_data
            if archive:
                if request.POST.get("last_copy","") != ctx["last_copy"]:
                    raise ValidationError("已有新稿，请先核对刚才留档的版本。")
                if not fields["reason"]:
                    raise ValidationError("留档时请写明本次新增或修改内容。")
            if versions.filter(edition__iexact=fields["edition"]).exists():
                raise ValidationError("修订编号已用过，请下载原留档或换一个编号，原稿不会覆盖。")
            check(lines,form.cleaned_data["free_min"])
            keys = {line["d"]["material"]: line["row"] for line in lines}
            photos = instruction_swatches(keys, request.FILES)
            data = workbook(purchase, order.revision, lines, form.cleaned_data, photos, archived=archive)
            if archive:
                from .models import PurchaseDraft
                saved = PurchaseDraft.objects.create(order=order,vendor=vendor,purchase=purchase,
                    edition=fields["edition"],dated=fields["dated"],reason=fields["reason"],
                    revision=order.revision,content=data)
                return redirect(f"{request.get_full_path().split('#')[0]}#copy-{saved.pk}")
            return download(data)
    except ValidationError as exc:
        if posting:
            form.add_error(None,exc)
        else:
            ctx["draft_error"] = " ".join(exc.messages)
    return render(request, "enterprise_portal/deadlines.html", ctx)
