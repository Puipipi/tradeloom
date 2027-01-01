"""Owner's reusable letterhead. Signed and previously entered data take precedence."""
import re

from django import forms
from django.contrib.auth import get_user_model
from django.core import signing
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.utils.text import normalize_newlines

from .models import CompanyProfile, TradeOrder
from .trade_forms import ExplicitCheck
from .save_confirmation import confirmed_redirect, consume_confirmation


class ProfileForm(forms.ModelForm):
    class Meta:
        model = CompanyProfile
        exclude = ("owner", "revision")
        labels = {
            "name_cn": "企业中文全称",
            "address_cn": "中文注册地址",
            "name_en": "企业英文全称",
            "address_en": "英文地址",
            "registration": "统一社会信用代码或营业执照号",
            "representative": "法定代表人",
            "contact": "业务联系人",
            "reach": "对外联系电话或邮箱",
            "customs": "海关注册号",
            "trade_ref": "进出口备案资料编号",
            "codes": "常用商品编码（每行一条，按目的地核实）",
            "capacity": "设备与产能说明",
            "client_refs": "客户分配给本公司的编号（注明客户，仅内部核对）",
            "cny_tail": "人民币收款账号末四位",
            "usd_tail": "美元收款账号末四位",
        }
        widgets = {k:forms.Textarea(attrs={"rows":3}) for k in ("codes","capacity","client_refs")}

    def clean(self):
        result = super().clean()
        for name in ("cny_tail","usd_tail"):
            if result.get(name) and not re.fullmatch("[0-9]{4}",result[name]):
                self.add_error(name,"只能输入末四位数字。")
        return result


def address(owner):
    data = CompanyProfile.objects.filter(owner=owner).values("name_en","address_en").first()
    if not data or not data["name_en"] or not data["address_en"]:
        return ""
    value = data["name_en"] + " · " + data["address_en"]
    return value if len(value)<=300 else ""


def profile_page(request):
    posting = request.method=="POST"
    if posting:
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
    profile = CompanyProfile.objects.filter(owner=request.user).first()
    revision = profile.revision if profile else 0
    if posting and request.POST.get("revision")!=str(revision):
        return render(request,"enterprise_portal/deadlines.html",{"conflict":True},status=409)
    form = ProfileForm(request.POST if posting else None,instance=profile)
    if posting and form.is_valid():
        record = form.save(commit=False)
        record.revision = revision + 1
        record.owner = request.user
        record.save()
        url = f"{request.path}?profile=1&saved=1&save_revision={record.revision}"
        return confirmed_redirect(request, url, key="company_profile")
    saved = (consume_confirmation(request, key="company_profile")
             and request.GET.get("save_revision") == str(revision))
    return render(request, "enterprise_portal/deadlines.html",
                  dict(profile_form=form, profile_revision=revision, saved=saved))


# Lists are explicit. New private fields must never appear in an export by default.
WORKSHEETS = {
    "expo": ("展位申请", ("name_cn","name_en","address_cn","registration","contact","reach"),
             ("展会名称及届次","展区及展位需求","展品与规格")),
    "subsidy": ("参展补贴资料整理", ("name_cn","registration","address_cn","contact","reach"),
                ("申请项目与展会","实际参展日期和地点","费用、币种与付款凭据","已核对的通知与材料清单")),
    "platform": ("平台入驻", ("name_cn","name_en","registration","address_cn","address_en","contact","reach"),
                 ("平台与站点","企业类型","拟售产品")),
    "vendor": ("客户供应商登记", ("name_cn","name_en","address_cn","address_en","contact","reach","capacity"),
               ("客户名称","本客户分配的供应商编号","供货产品及交期","样品与检验安排")),
    "booking": ("订舱托书资料", ("name_en", "address_en", "contact", "reach"),
                ("实际收货人及地址", "起运港、目的港和船期", "订舱号与箱号", "包装种类、件数、毛重和体积", "运费支付方式")),
    "declaration": ("出口报关草单", ("name_cn", "registration", "customs", "contact", "reach"),
                    ("境外收货人", "运输方式与提运单号", "贸易方式与成交条件", "逐项商品编码、申报要素和管制要求",
                     "实发数量、单位、单价、币种和总价", "包装、毛重与净重")),
    "origin": ("原产地证申请资料", ("name_en", "address_en", "contact", "reach"),
               ("进口方名称和地址", "目的国、证书类别及依据", "发票号码和日期", "商品编码、实发数量、包装与唛头",
                "逐项原产地依据与证明材料")),
    "release": ("海运电放申请核对", ("name_en", "address_en", "contact", "reach"),
                ("承运人和提单号", "船名、航次与卸货港", "收货人、地址及核验依据", "正本提单状态与承运人要求",
                 "财务放行及授权记录（仅核对，不放货）")),
    "forex": ("外汇收支申报资料", ("name_cn", "registration", "contact", "reach"),
              ("收支方向与银行业务编号", "实际交易对方及常驻国家或地区", "实际币种、金额和日期",
               "交易编码与附言（向经办行核实）", "合同、发票及其他凭据")),
}


ORDER_DRAFTS = {"booking", "declaration", "origin", "release", "forex"}


class _OrderGoodsField(forms.CharField):
    def to_python(self, value):
        # Browsers submit textarea newlines as CRLF. Compare and validate the same text as the draft.
        return normalize_newlines(super().to_python(value))


def order_reference(order, kind):
    # The buyer may not be the consignee, the order quantity may not have shipped,
    # and the order currency may not be the settlement currency.
    fields = {"order_number": ("内部订单号", order.number)}
    if kind == "forex":
        fields["order_currency"] = ("订单币种（非实收实付）", order.currency)
    elif kind != "release":
        designs = {item["item"]: item for item in order.steps.filter(
            kind="design").values_list("details", flat=True)}
        goods = "\n".join(f"{code} · {row.get('name', '')}" for code, row in designs.items())
        fields["order_goods"] = ("订单款号和品名（按实发复核）", normalize_newlines(goods))
    return fields


def worksheet(request):
    kind = request.GET["prepare"]
    if kind not in WORKSHEETS:
        raise Http404
    title, keys, extra = WORKSHEETS[kind]
    from .deadlines import by_id
    posting = request.method == "POST"
    bring = posting and kind in ORDER_DRAFTS and "bring_order" in request.POST
    data = request.POST
    action = data.get("worksheet_action")
    if (len(request.GET.getlist("prepare")) != 1 or action not in (None, "preview", "download")
            or any(len(values) != 1 for key, values in data.lists() if key != "reviewed")
            or (bring and set(data) - {"bring_order", "csrfmiddlewaretoken"})):
        return HttpResponseBadRequest("请只选择一份核对稿和一个操作。")
    editing = posting and not bring
    preview = action == "preview" or (action is None and "worksheet_source" in data)
    source = None
    references = {}
    if kind in ORDER_DRAFTS and posting:
        orders = TradeOrder.objects.filter(owner=request.user)
        if bring:
            number = request.POST.get("bring_order", "").strip()
            source = orders.filter(number=number).first() if number and len(number) <= 80 else None
        elif "source_order" in request.POST:
            source = by_id(orders.select_for_update(), request.POST["source_order"])
        if source:
            references = order_reference(source, kind)
    profile = CompanyProfile.objects.filter(owner=request.user).values("revision",*keys).first() or {}
    revision = profile.pop("revision",0)
    initial = {**profile, **{key: value for key, (_, value) in references.items()}}
    if preview:
        data = data.copy()
        data.pop("reviewed", None)
    form = forms.Form(data if editing else None, initial=initial)
    for key in keys:
        field = CompanyProfile._meta.get_field(key)
        form.fields[key] = forms.CharField(label=ProfileForm.Meta.labels[key],max_length=field.max_length,
            widget=forms.Textarea(attrs={"rows":3}) if field.max_length>300 else forms.TextInput,required=False)
    for key, (label, value) in references.items():
        field_type = _OrderGoodsField if key == "order_goods" else forms.CharField
        form.fields[key] = field_type(label=label, required=False, max_length=max(800, len(value)),
                                      widget=forms.Textarea(attrs={"rows": 3}) if key == "order_goods" else forms.TextInput)
    for n,label in enumerate(extra):
        form.fields[f"entry_{n}"] = forms.CharField(label=label,max_length=800,required=False,
                                                  widget=forms.Textarea(attrs={"rows":2}))
    form.fields["reviewed"] = forms.BooleanField(widget=ExplicitCheck, label="已核对以上资料用途和接收方，仅下载供复核的草稿")
    # Bind a rendered draft to its account, template and order. Keep all field values off the ticket.
    scope = ("worksheet", request.user.pk, kind, title, [(k, f.label) for k, f in form.fields.items()],
             str(source.pk) if source else None)
    signer = signing.Signer(salt=repr(scope))
    snapshot = signer.signature(repr((revision, source.revision if source else None, initial)))
    context = dict(worksheet=form, heading=title, profile_revision=revision, source_order=source,
                   allow_order=kind in ORDER_DRAFTS, missing_order=bring and not source,
                   worksheet_source=signer.sign(snapshot))
    template = "enterprise_portal/deadlines.html"
    if editing:
        stale = data.get("revision") != str(revision) or (
            source is not None and data.get("source_revision") != str(source.revision))
        # Older direct workbook requests rely on their revision and the explicit review field.
        if action or "worksheet_source" in data:
            try:
                previous = signer.unsign(data.get("worksheet_source", ""))
            except signing.BadSignature:
                return render(request, template, {"conflict": True}, status=409)
            stale = stale or previous != snapshot
        if stale:
            if "worksheet_source" not in data:
                return render(request, template, {"conflict": True}, status=409)
            # Do not reissue a current revision against older values, even on a validation error.
            del form.fields["reviewed"]
            return render(request, template, dict(worksheet=form, heading=title, worksheet_stale=True), status=409)

    review = form.fields["reviewed"]
    review.required = not preview
    valid = form.is_valid()
    review.required = True
    if valid:
        rows = []
        for key, field in form.fields.items():
            if key == "reviewed":
                continue
            value = form.cleaned_data[key]
            original = initial.get(key, "")
            origin = "待核对" if not value else "本次填写"
            if value and value == original:
                origin = "所选订单" if key in references else "企业资料"
            rows.append((field.label, value, origin, original))
        if not any(row[1] for row in rows):
            form.add_error(None, "请先填写需要整理的资料。")
        elif preview:
            context["worksheet_preview"] = rows
        else:
            return review_book(kind, title, [row[:3] for row in rows])
    return render(request, template, context)


def review_book(kind,title,rows):
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from .trade_dispatch import write_cell

    book=Workbook()
    sheet=book.active
    sheet.title=title
    sheet.print_title_rows="1:2"
    sheet.page_setup.paperSize=sheet.PAPERSIZE_A4
    sheet.sheet_properties.pageSetUpPr.fitToPage=True
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight=1,0
    for col,width in zip("ABC",(29,58,15)):
        sheet.column_dimensions[col].width=width
    sheet.merge_cells("A1:C1")
    sheet["A1"]=title+" · 内部核对稿，未提交。请按接收方现行表格核对。"
    sheet.append(("项目","填写内容","来源"))
    for label,value,source in rows:
        # Preserve exact identifiers and whitespace. Only split content that cannot fit a printed row.
        chunks = [""]
        for char in value:
            if len(chunks[-1])>=175 or chunks[-1].count("\n")>=7:
                chunks.append("")
            chunks[-1] += char
        for i,chunk in enumerate(chunks):
            n=sheet.max_row+1
            for col,text in enumerate((label if not i else "续上栏",chunk,source),1):
                write_cell(sheet.cell(n,col),text)
            sheet.row_dimensions[n].height=max(52,(1+len(chunk)//22+chunk.count("\n"))*20)
    for row in sheet:
        for cell in row:
            head=cell.row<=2
            cell.alignment=Alignment(vertical="center",wrap_text=True)
            cell.font=Font(name="Microsoft YaHei",bold=head,color="FFFFFF" if head else "15304A")
            cell.fill=PatternFill("solid",fgColor="194765" if head else "EDF5FA" if cell.row%2 else "FFFFFF")
    sheet.row_dimensions[1].height=36
    sheet.row_dimensions[2].height=26
    out=BytesIO()
    book.save(out)
    response=HttpResponse(out.getvalue(),content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"]=f'attachment; filename="{kind}-review.xlsx"'
    return response
