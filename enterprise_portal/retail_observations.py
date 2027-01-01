"""Import selling prices. Only a separate opt-in action reads public URLs."""
import csv
from datetime import date
from decimal import Decimal, localcontext
from io import StringIO
import re

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import F, Q, Window
from django.db.models.functions import Lag
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import RetailObservation
from .retail_pages import PageForm, PublicPageForm, extract, public_prices
from .trade_forms import CURRENCIES


KEY = ("market","store","item","spec","currency","unit")
FIELDS = ("day",*KEY,"amount","price","source")
LABELS = ("观察日期","市场","店铺","商品编号","规格","币种","单位","包装数量","整包售价","来源")
MISSING = {"", "-", "--", "—", "–", "?", "？", "n/a", "unknown", "未知", "未提供", "未注明", "待核实"}


def missing_basis(store, unit):
    # A shared placeholder does not identify a seller or a comparison unit.
    if store.strip().casefold() in MISSING:
        return "店铺"
    if unit.strip().casefold() in MISSING or unit.strip() == "无单位":
        return "单位"


class ImportForm(forms.Form):
    rows = forms.CharField(label="从表格复制，每行一款",max_length=80000,strip=False,
                           widget=forms.Textarea(attrs={"rows":5}))

    def clean_rows(self):
        text = self.cleaned_data["rows"]
        delimiter = "\t" if "\t" in text else ","
        rows, seen = [], set()
        try:
            for n, raw in enumerate(csv.reader(StringIO(text.lstrip("\ufeff")),delimiter=delimiter,strict=True),1):
                if not raw or len(raw)==1 and not raw[0].strip():
                    continue
                if len(rows)>=100:
                    raise ValidationError("一次最多 100 行，请分批导入。")
                fields = tuple(s.strip() for s in raw)
                if not rows and fields==LABELS:
                    continue
                if len(fields)!=len(FIELDS) or not all(fields):
                    raise ValidationError(f"第 {n} 行应有 10 栏，不能缺项。")
                row = dict(zip(FIELDS,fields))
                missing = missing_basis(row["store"], row["unit"])
                if missing:
                    raise ValidationError(f"第 {n} 行请填写实际{missing}，不能使用占位符。")
                for k,label in zip(FIELDS,LABELS):
                    if len(row[k]) > (RetailObservation._meta.get_field(k).max_length or 32) or re.search(r"[\x00-\x1f]",row[k]):
                        raise ValidationError(f"请检查第 {n} 行的{label}长度或换行。")
                try:
                    day = date.fromisoformat(row["day"])
                    if day.isoformat()!=row["day"] or day>timezone.localdate():
                        raise ValueError
                except ValueError:
                    raise ValidationError(f"第 {n} 行请按年-月-日填写已观察日期。") from None
                row["day"]=day
                row["currency"]=row["currency"].upper()
                if row["currency"] not in CURRENCIES:
                    raise ValidationError(f"第 {n} 行币种暂不支持。")
                for name in ("price","amount"):
                    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?",row[name]) or Decimal(row[name])<=0:
                        raise ValidationError(f"第 {n} 行包装数量和售价须大于零，最多 6 位小数。")
                    row[name]=Decimal(row[name])
                key = (day, *(row[k] for k in KEY))
                if key in seen:
                    raise ValidationError(f"第 {n} 行同款同日重复，请核对后再导入。")
                seen.add(key)
                rows.append(RetailObservation(**row))
        except csv.Error as exc:
            raise ValidationError("表格分隔符或引号不匹配，请检查原始行。") from exc
        if not rows:
            raise ValidationError("请至少粘贴一条价格。")
        return rows


def key_for(row):
    return {k:getattr(row,k) for k in KEY}


def series_break(row, previous_day, previous_amount):
    # Compare neighbours only. Partitioning by amount would reconnect A after A-B-A.
    if row.amount != previous_amount:
        return "包装数量变化"
    if (row.day - previous_day).days != 1:
        return "日期有间隔"
    return ""


def rate_display(rate):
    text = format(rate, ".12f").rstrip("0").rstrip(".")
    return "<0.000000000001" if text == "0" else text


def small_change(delta):
    if 0 < abs(delta) < Decimal("0.01"):
        return "高出不足 0.01%" if delta > 0 else "低了不足 0.01%"


def endpoint_comparison(row):
    """A dated, same-pack difference only. Leave the continuous series broken."""
    gap = (row.day - row.previous).days - 1
    if gap < 1 or row.amount != row.prior_amount:
        return None
    earlier = rate_display(row.prior_price / row.prior_amount)
    # Equal pack sizes cancel in the ratio. Never compare rounded display values.
    delta = 100 * (row.price - row.prior_price) / row.prior_price
    change = small_change(delta) or (f"{delta:+.2f}%" if delta else "0.00%")
    return (f"两次单位价对比 · {row.previous} 为 {earlier}，{row.day} 为 {row.display}（{change}）。"
            f"中间 {gap} 天无价格记录，无法据此判断库存。")


def compare(rows):
    with localcontext() as context:
        context.prec=45
        for row in rows:
            row.endpoint = None
            row.missing_basis = missing_basis(row.store, row.unit)
            if row.missing_basis:
                row.display = f"{row.missing_basis}待核实"
                row.previous = None
                continue
            row.rate = row.price / row.amount
            row.display = rate_display(row.rate)
            if getattr(row,"previous",None) and row.prior_price:
                row.series_break = series_break(row, row.previous, row.prior_amount)
                if row.series_break:
                    row.endpoint = endpoint_comparison(row)
                    row.previous = None
                else:
                    row.percent = 100*(row.price*row.prior_amount/(row.prior_price*row.amount)-1)
                    row.small_change = small_change(row.percent)


def series_chart(records):
    """Use actual day offsets, with zero as the lower limit and no synthetic observations."""
    rows=list(records.order_by("-day")[:91])
    if len(rows)<2:
        return None
    samples=list(reversed(rows[:90]))
    # Match history's Lag fields, using only neighbours visible in this chart.
    for prior, row in zip(samples, samples[1:]):
        row.previous, row.prior_amount, row.prior_price = prior.day, prior.amount, prior.price
    compare(samples)
    start, end = samples[0], samples[-1]
    peak=max(samples,key=lambda row:row.rate)
    runs = []
    for row in samples:
        if not runs or series_break(row, runs[-1][-1].day, runs[-1][-1].amount):
            runs.append([])
        runs[-1].append(row)
        row.x=format(8+704*(row.day-start.day).days/(end.day-start.day).days,".3f")
        row.y=format(168-160*row.rate/peak.rate,".3f")
    segments = [" ".join(f"{r.x},{r.y}" for r in run) for run in runs if len(run)>1]
    current = runs[-1]
    return dict(samples=samples, earlier=len(rows)>90, first=start, last=end, segments=segments,
                current_start=current[0], low=min(current,key=lambda r:r.rate), peak=max(current,key=lambda r:r.rate))


def public_preview(form, records, ctx):
    data = form.cleaned_data
    missing = missing_basis(data["store"], data["unit"])
    if missing:
        form.add_error(None, f"请填写实际{missing}，不能使用占位符。")
        return
    offers, notes = public_prices(data)
    ctx["public_notes"] = notes
    return _offer_preview(offers, notes, records)


def _offer_preview(offers, notes, records):
    pending = {}
    for index, fields in offers:
        stream = StringIO()
        csv.writer(stream, lineterminator="\n").writerow(fields)
        text = stream.getvalue()
        check = ImportForm({"rows": text})
        if not check.is_valid():
            notes.append(f"第 {index} 行商品未带入，请核对规格长度、单位与价格。")
            continue
        row, = check.cleaned_data["rows"]
        key = (row.day, *(getattr(row, k) for k in KEY))
        if records.filter(day=row.day, **key_for(row)).exists():
            notes.append(f"第 {index} 行已有同日同款记录，未重复带入。")
        else:
            pending.setdefault(key, []).append((index, text))
    accepted = []
    for group in pending.values():
        if len(group) > 1:
            lines = "、".join(str(n) for n, _ in group)
            notes.append(f"第 {lines} 行同日同款，无法确定采用哪份报价，请单独核对。")
        else:
            accepted.append(group[0][1])
    if accepted:
        return ImportForm({"rows": "".join(accepted)})


def market(request,ctx):
    owner=request.user
    records=RetailObservation.objects.filter(owner=owner)
    post = request.POST
    multi = "read_stores" in post.getlist("action")
    online = multi or "read_urls" in post.getlist("action") or any(k.startswith("web-") for k in post)
    if online:
        allowed = {"action", "csrfmiddlewaretoken", "web-urls", "web-allow",
                   "web-market", "web-store", "web-count", "web-unit"}
        if multi:
            allowed = {"action", "csrfmiddlewaretoken", "web-stores", "web-confirm"}
        if (post.getlist("action") != ["read_stores" if multi else "read_urls"] or request.FILES or set(post) - allowed
                or list(request.GET.lists()) != [("report", ["retail"])]
                or any(len(post.getlist(k)) != 1 for k in post)):
            return HttpResponseBadRequest("请单独提交一次公开商品页读取。")
    web = ctx["public_form"] = PublicPageForm(post if online and not multi else None, prefix="web")
    reading=request.method=="POST" and request.POST.get("action")=="read"
    page_form=PageForm(request.POST if reading else None)
    form=ImportForm(request.POST if request.method=="POST" and not reading and not online else None)
    if multi:
        from .retail_comparison import compare_stores
        ctx["store_batch"] = True
        try:
            offers, notes = compare_stores(post.get("web-stores", ""), post.get("web-confirm"), missing_basis)
        except ValidationError as error:
            ctx["store_notes"] = error.messages
        else:
            ctx["store_notes"] = notes
            form = _offer_preview(offers, notes, records) or form
    elif web.is_valid():
        form = public_preview(web, records, ctx) or form
    if page_form.is_valid():
        try:
            text,ctx["page_notes"]=extract(request.FILES.getlist("pages"),page_form.cleaned_data)
            if text:
                form=ImportForm(initial={"rows":text})
                ctx["from_pages"]=True
        except ValidationError as error:
            page_form.add_error(None,error)
    ctx["page_form"]=page_form
    ctx.update(title="卖场价格记录",retail_form=form,columns=LABELS,currencies="、".join(CURRENCIES))
    if request.method=="GET":
        ctx["saved_prices"]=request.session.pop("saved_prices",None)
    if form.is_valid() and request.POST.get("action")!="edit":
        batch = form.cleaned_data["rows"]
        for row in batch:
            row.owner=owner
        with transaction.atomic():
            if request.POST.get("action")=="commit":
                get_user_model().objects.select_for_update().get(pk=owner.pk)
            conflicts=Q()
            for row in batch:
                conflicts |= Q(day=row.day,**key_for(row))
            if records.filter(conflicts).exists():
                form.add_error("rows","已存在同日同款记录，本批未写入，请移除重复行。")
            elif request.POST.get("action")=="commit" and request.POST.get("checked")=="on":
                RetailObservation.objects.bulk_create(batch)
                request.session["saved_prices"]=len(batch)
                return redirect(f"{request.path}?report=retail")
            else:
                compare(batch)
                ctx["price_preview"]=batch
    term=request.GET.get("q","").strip()[:120]
    if term:
        records=records.filter(Q(item__icontains=term)|Q(market__icontains=term)|Q(store__icontains=term)|Q(spec__icontains=term))
    if "series" in request.GET:
        pk=request.GET["series"]
        if not re.fullmatch("[1-9][0-9]{0,17}",pk):
            from django.http import Http404
            raise Http404
        sample=get_object_or_404(records,pk=pk)
        if missing_basis(sample.store, sample.unit):
            records=records.filter(pk=sample.pk)
        else:
            records=records.filter(**key_for(sample))
            ctx["series"]=sample
            ctx["trend"]=series_chart(records)
    window=dict(partition_by=[F(k) for k in KEY],order_by=F("day").asc())
    history=records.annotate(prior_price=Window(Lag("price"),**window),prior_amount=Window(Lag("amount"),**window),
                             previous=Window(Lag("day"),**window)).order_by("-day","-pk")
    page=Paginator(history,30).get_page(request.GET.get("page"))
    compare(page)
    ctx.update(prices=page,price_term=term)
    return render(request,"enterprise_portal/trade.html",ctx)
