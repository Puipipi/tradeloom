"""Private workbench reminders and supplier acknowledgements."""
from copy import copy
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from django import forms
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, F, Q, When
from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from PIL import Image

from .email_login import is_verified_enterprise_session
from .models import CompanyMilestone, PurchaseAgreementRecord, PurchaseReceipt, PurchaseReturn, TradeOrder
from .policy import can_view_business_workflows
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_calendar import exceptions, working

CN = ZoneInfo("Asia/Shanghai")


def today():
    return timezone.localdate(timezone=CN)


def workday(start, days, rest=(), extra=()):
    """Start on the day after the agreed event; apply the supplier's exceptions."""
    if not 1 <= days <= 365:
        raise ValueError("invalid working day count")
    result = start
    while days:
        result += timedelta(days=1)
        if working(result, rest, extra):
            days -= 1
    return result


def calendar_field(label, required=True):
    return forms.DateField(label=label, required=required, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))


class MilestoneForm(forms.ModelForm):
    category = forms.ChoiceField(label="事项类型", choices=[(v, v) for v in
        ("工商办理", "实缴", "减资", "财税", "办证", "展会", "补贴", "新品开发", "其他")])
    due = calendar_field("截止日期")
    lead_days = forms.IntegerField(label="提前几天提醒", min_value=0, max_value=365, initial=7)

    class Meta:
        model = CompanyMilestone
        fields = ["category", "title", "contact", "due", "lead_days", "details"]
        labels = {"title": "事项名称", "contact": "负责人", "details": "办理材料、依据或备注"}
        widgets = {"details": forms.Textarea(attrs={"rows": 2})}

    def clean(self):
        data = super().clean()
        if data.get("due") and "lead_days" in data:
            try:
                self.instance.remind_on = data["due"] - timedelta(days=data["lead_days"])
            except OverflowError:
                self.add_error("due", "日期超出可计算范围。")
        return data


class ExhibitionForm(forms.Form):
    name = forms.CharField(label="展会名称（含届次或年份）", max_length=86)
    contact = forms.CharField(label="负责人", max_length=80)
    evidence = forms.CharField(label="日期依据或主办方通知位置", max_length=600, required=False)
    stages = (("booth", "展位报名"), ("early", "早鸟优惠"), ("pass", "参展证件"),
              ("samples", "展品寄送"), ("book", "画册定稿"), ("price", "报价表定稿"),
              ("opening", "开幕"), ("grant", "补贴申报"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.schedule = []
        for key, title in self.stages:
            self.fields[key] = calendar_field(title, False)
            self.fields[key + "_lead"] = forms.IntegerField(label="提前天数", min_value=0,
                                                           max_value=365, initial=7, required=False)
            self.schedule.append((self[key], self[key + "_lead"]))

    def clean(self):
        data = super().clean()
        self.entries = []
        for key, title in self.stages:
            due = data.get(key)
            if not due:
                continue
            lead = data.get(key + "_lead")
            if lead is None:
                self.add_error(key + "_lead", "请填提前天数，当天提醒填 0。")
                continue
            try:
                remind = due - timedelta(days=lead)
            except OverflowError:
                self.add_error(key, "日期超出可计算范围。")
                continue
            self.entries.append(CompanyMilestone(category="补贴" if key == "grant" else "展会",
                title=f'{data.get("name", "")} · {title}', contact=data.get("contact", ""), due=due,
                lead_days=lead, remind_on=remind, details=data.get("evidence", "")))
        if not self.entries and not self.errors:
            raise forms.ValidationError("请至少填一个已确认的日期。")
        return data


class SeasonSettings(forms.Form):
    contact = forms.CharField(label="负责人", max_length=80)
    lead_days = forms.IntegerField(label="各节点提前几天提醒", min_value=0, max_value=365, initial=7)
    evidence = forms.CharField(label="日期依据或备注", required=False, max_length=600)


class SeasonLine(forms.Form):
    name = forms.CharField(label="季节或展会 · 产品线", max_length=86)
    target = calendar_field("已确认的目标到货日")
    prep = forms.IntegerField(label="开发准备（天）", min_value=0, max_value=365)
    samples = forms.IntegerField(label="打样与送样确认（天）", min_value=0, max_value=365)
    production = forms.IntegerField(label="生产（天）", min_value=0, max_value=365)
    shipping = forms.IntegerField(label="运输（天）", min_value=0, max_value=365)

    def milestones(self, owner, settings):
        data = self.cleaned_data
        target = data["target"]
        name = f'{target.year} 年 {data["name"]}'
        shipping = target - timedelta(days=data["shipping"])
        production = shipping - timedelta(days=data["production"])
        samples = production - timedelta(days=data["samples"])
        prep = samples - timedelta(days=data["prep"])
        stages = (("开始开发", prep), ("开始打样", samples), ("开始生产", production),
                  ("最迟出运", shipping), ("目标到货", target))
        note = (f'保存时按 {target.isoformat()} 到货倒排。准备 {data["prep"]} 天，打样送样 {data["samples"]} 天，'
                f'生产 {data["production"]} 天，运输 {data["shipping"]} 天。{settings["evidence"]}')
        lead = settings["lead_days"]
        return [CompanyMilestone(owner=owner, category="新品开发", title=f"{name} · {stage}",
                                 contact=settings["contact"], due=day, lead_days=lead,
                                 remind_on=day - timedelta(days=lead), details=note)
                for stage, day in stages]


SeasonLines = forms.formset_factory(SeasonLine, extra=6, max_num=6, validate_max=True, absolute_max=6)


def season_board(request, ctx, matters):
    data = request.POST if request.method == "POST" else None
    settings = ctx["season_settings"] = SeasonSettings(data)
    lines = ctx["season_lines"] = SeasonLines(data, prefix="season")
    if data is not None:
        action = data.get("action")
        if action not in ("preview", "save"):
            return HttpResponseBadRequest()
        if settings.is_valid() and lines.is_valid():
            entries, windows, overlaps = [], [], []
            for line in lines:
                if not line.cleaned_data:
                    continue
                try:
                    stages = line.milestones(request.user, settings.cleaned_data)
                except OverflowError:
                    line.add_error("target", "倒排或提醒日期超出可计算范围。")
                    continue
                start, end = stages[1].due, stages[2].due
                name = line.cleaned_data["name"]
                for other, left, right in windows:
                    if max(start, left) < min(end, right):
                        overlaps.append(f"{other} 与 {name}")
                windows.append((name, start, end))
                entries.extend(stages)
            if not any(line.errors for line in lines):
                if entries:
                    response = review_seasons(request, ctx, matters, entries, overlaps, action)
                    if response is not None:
                        return response
                else:
                    settings.add_error(None, "请至少填写一条产品线和已确认的目标到货日。")
    ctx["calendar"] = rows(request, matters.filter(category="新品开发").order_by("due", "title", "pk"), "m")
    return render(request, "enterprise_portal/deadlines.html", ctx)


def review_seasons(request, ctx, matters, entries, overlaps, action):
    form = ctx["season_settings"]
    titles = [m.title for m in entries]
    if len(set(titles)) != len(titles):
        form.add_error(None, "同年同名产品线重复，请合并或用款号区分。")
        return
    entries.sort(key=lambda m: m.due)
    # Compare the exact reviewed schedule, including who owns it. Use the
    # recomputed rows for persistence, never dates supplied in hidden inputs.
    salt = "enterprise.season-calendar.v1"
    plan = [[str(m.owner_id), m.title, m.due.isoformat(), m.lead_days, m.contact, m.details] for m in entries]
    if action == "save":
        try:
            reviewed = signing.loads(request.POST.get("review", ""), salt=salt, max_age=1800)
        except signing.BadSignature:
            reviewed = None
        if reviewed != plan:
            form.add_error(None, "计划有改动或预览已过期，请重新预览后确认。")
            return
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
    existing = matters.filter(title__in=titles).order_by("title").first()
    if existing:
        form.add_error(None, f"已有记录「{existing.title}」。请到事项列表核对，本次没有新增或覆盖。")
        return
    if action == "save":
        CompanyMilestone.objects.bulk_create(entries)
        return confirmed_redirect(request, reverse("enterprise-deadlines") + "?seasons=1&saved=1",
                                  key="season_calendar")
    ctx.update(preview=entries, overlaps=overlaps, review=signing.dumps(plan, salt=salt, compress=True))


SCOPES = {
    "": "范围待核对", "restricted": "严禁向第三方泄露或展示合同与款式", "other": "其他约定（按原文核对）",
}
STARTS = {"sent": "合同发出次日起算", "confirmed": "供应商确认次日起算"}


class TermsForm(forms.ModelForm):
    confidentiality_scope = forms.ChoiceField(label="保密范围（按协议登记）", choices=list(SCOPES.items()),
                                              required=False)
    secret_from = calendar_field("保密约定生效日", False)

    class Meta:
        model = PurchaseReturn
        fields = ["confidentiality_scope", "secret_from", "terms"]
        labels = {"terms": "保密条款和凭据位置"}
        widgets = {"terms": forms.Textarea(attrs={"rows": 3,
            "placeholder": "例如，未经书面同意不得外传合同或展示款式。请按原约定填写。"})}

    def clean(self):
        data = super().clean()
        if "confidentiality_scope" not in self.data:
            data["confidentiality_scope"] = self.instance.confidentiality_scope
        if self.instance.confidentiality_scope and not data.get("confidentiality_scope"):
            self.add_error("confidentiality_scope", "已有保密范围，不能直接清空。")
        if self.instance.terms and self.add_prefix("terms") not in self.data:
            self.add_error("terms", "本次提交缺少已登记的保密记录，请刷新后核对再保存。")
        elif (data.get("secret_from") or data.get("confidentiality_scope")) and not data.get("terms"):
            self.add_error("terms", "请记录实际生效的约定或协议编号。")
        if self.instance.pk and self.instance.secret_from and not data.get("secret_from"):
            self.add_error("secret_from", "已记录生效日期，不能直接清空。")
        return data


class PurchaseForm(TermsForm):
    start_basis = forms.ChoiceField(label="约定回签起点", choices=list(STARTS.items()))
    sent = calendar_field("合同发出日")
    confirmed = calendar_field("供应商确认无误日（尚未确认留空）", False)
    workdays = forms.IntegerField(label="约定几个工作日内签回", min_value=1, max_value=365, initial=1)
    override = calendar_field("指定截止日（节假日或另有约定时填）", False)
    days_off = forms.CharField(label="供应商额外休息日", required=False, max_length=2000)
    days_on = forms.CharField(label="供应商周末补班日", required=False, max_length=2000)

    class Meta(TermsForm.Meta):
        fields = ["contact", "sent", "confirmed", "start_basis", "workdays", "override", "days_off", "days_on",
                  "confidentiality_scope", "secret_from", "terms"]
        labels = {**TermsForm.Meta.labels, "contact": "跟进人"}

    def clean(self):
        data = super().clean()
        sent, confirmed, override = (data.get(k) for k in ("sent", "confirmed", "override"))
        if sent and sent > today():
            self.add_error("sent", "请填写实际发出日。")
        if confirmed and (confirmed > today() or (sent and confirmed < sent)):
            self.add_error("confirmed", "确认日不能早于发出日或晚于今天。")
        start = sent if data.get("start_basis") == "sent" else confirmed
        if override and not start:
            self.add_error("override", "供应商确认后才能指定回签截止日。")
        if override and start and override < start:
            self.add_error("override", "截止日不能早于约定起算依据日。")
        rest, extra = exceptions(data.get("days_off", ""), data.get("days_on", ""))
        for field, days in (("days_off", rest), ("days_on", extra)):
            if field in data:
                data[field] = " ".join(map(str, sorted(days)))
        if "workdays" in data:
            try:
                self.instance.due = override or (workday(start, data["workdays"], rest, extra) if start else None)
            except OverflowError:
                self.add_error("confirmed", "回签日期超出可计算范围。")
        return data


class OriginalFileField(forms.FileField):
    def clean(self, data, initial=None):
        f = super().clean(data, initial)
        if f.size > 8 * 1024 * 1024 or len(f.name) > 150:
            raise forms.ValidationError("文件超过 8 MB 或文件名超过 150 字。")
        suffix = Path(f.name).suffix.lower()
        raw = f.read()
        valid = False
        if suffix == ".pdf":
            valid = raw.startswith(b"%PDF-") and b"%%EOF" in raw[-1024:]
        elif suffix in (".jpg", ".jpeg", ".png"):
            try:
                with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as img:
                    valid = img.format == ("PNG" if suffix == ".png" else "JPEG")
                    img.verify()
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                valid = False
        if not valid:
            raise forms.ValidationError("无法识别文件，请检查内容和扩展名。")
        return f.name, raw


class SignatureCheckInput(forms.CheckboxInput):
    def value_from_datadict(self, data, files, name):
        # A locked receipt requires one checked box, never a truthy string or duplicate values.
        values = data.getlist(name) if hasattr(data, "getlist") else [data.get(name)]
        return values == ["on"]


class ReceiptForm(forms.Form):
    draft = forms.ChoiceField(label="对应的核对稿（请比对签章内容）", required=False)
    received = forms.DateTimeField(label="实际签回时间（北京时间）", input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}))
    attachment = OriginalFileField(label="签章文件（PDF、JPG 或 PNG，最大 8 MB）",
        widget=forms.FileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png"}))
    verified = forms.BooleanField(label="我已核对这份合同的签字和盖章", widget=SignatureCheckInput,
        error_messages={"required": "归档前请勾选确认已核对签字和盖章。此项仅用于归档，不授予对外展示或提供资料的权限。"})


def reminder_filters(now):
    return (Q(done_on=None, remind_on__lte=now),
            Q(receipt__isnull=True) & (Q(due__isnull=True) | Q(due__lte=now + timedelta(days=1))))


def summary(owner):
    due, follow = reminder_filters(today())
    return {"due": CompanyMilestone.objects.filter(due, owner=owner).count(),
            "follow": PurchaseReturn.objects.filter(follow, order__owner=owner).count()}


def purchases(order):
    from .purchase_progress import purchase_groups
    return {key: lines[-1][0] for key, lines in purchase_groups(order).items()}


def signing_summary(row, now):
    """Reference and contractual clocks are independent. A signature grants no disclosure rights."""
    received = timezone.localdate(row.receipt.received, CN) if hasattr(row, "receipt") else None

    def verdict(due):
        if not due:
            return "待核对"
        if received:
            return "逾期签回" if received > due else "按期签回"
        return "逾期未签回" if now > due else ("今日到期" if now == due else "尚未签回")

    try:
        reference = workday(row.sent, 1, *exceptions(row.days_off, row.days_on))
    except (OverflowError, forms.ValidationError):
        reference = None
    scope = SCOPES.get(row.confidentiality_scope, SCOPES[""])
    effect = ("生效日未登记" if not row.secret_from else "条款待核对" if not row.terms.strip() else
              "尚未生效" if row.secret_from > now else "按登记日期已生效")
    return dict(reference=reference, dispatch_status=verdict(reference), agreed_status=verdict(row.due),
                start=STARTS.get(row.start_basis, "起点待核对"), scope=scope, effect=effect)


def _agreement_snapshot(row):
    return dict(start_basis=row.start_basis, start=STARTS.get(row.start_basis, "待核对"),
                sent=str(row.sent), confirmed=str(row.confirmed or ""), workdays=row.workdays,
                days_on=row.days_on, days_off=row.days_off, override=str(row.override or ""),
                due=str(row.due or ""), scope=SCOPES.get(row.confidentiality_scope, "待核对"),
                confidentiality_scope=row.confidentiality_scope, secret_from=str(row.secret_from or ""),
                terms=row.terms)


def annotate(row, now):
    if isinstance(row, CompanyMilestone):
        if row.done_on:
            row.status, row.level = "已办结", "done"
            return
        notify = row.remind_on <= now
    else:
        row.signing = signing_summary(row, now)
        if hasattr(row, "receipt"):
            # Use the same draft identity as the evidence packet. An order can have several editions.
            draft = row.receipt.draft
            if draft is None:
                row.copy_issue = "签章未关联核对稿，不能按最新稿推定。"
            elif (draft.order_id, draft.vendor, draft.purchase) != (row.order_id, row.vendor, row.purchase):
                row.copy_issue = "签章关联信息不符，不能按最新稿推定。请复查。"
            else:
                row.receipt_copy = draft
            if not row.due:
                row.status, row.level = "已签回，约定截止待核对", "done"
                return
            late = timezone.localdate(row.receipt.received, CN) > row.due
            row.status, row.level = ("逾期签回" if late else "已签回"), "done"
            return
        if not row.due:
            row.status, row.level = "等供应商确认", "soon"
            return
        notify = row.due <= now + timedelta(days=1)
    gap = (row.due - now).days
    row.level = "late" if gap < 0 else "soon" if notify else "future"
    row.status = f"逾期 {-gap} 天" if gap < 0 else "今天到期" if gap == 0 else f"还剩 {gap} 天"
    if isinstance(row, CompanyMilestone) and row.category in {"展会", "补贴"} and notify and gap >= 0:
        row.status = ("临近截止" if gap <= 2 else "一周内" if gap <= 7 else "提前准备") + " · " + row.status


def by_id(queryset, value):
    try:
        key = UUID(value)
    except ValueError:
        raise Http404
    return get_object_or_404(queryset, pk=key)


def rows(request, queryset, key):
    page = Paginator(queryset, 20).get_page(request.GET.get(key))
    now = today()
    for row in page:
        annotate(row, now)
    return page


def _pending_query(data):
    """Carry only the overview filter and its two page positions, never an order selector."""
    if data.getlist("pending") != ["1"] or "order" in data or "new" in data:
        return ""
    query = "pending=1"
    for key in ("m", "p"):
        values = data.getlist(key)
        if len(values) == 1:
            page = values[0]
            if len(page) <= 9 and page.isascii() and page.isdecimal() and not page.startswith("0"):
                query += f"&{key}={page}"
    return query


def save_entry(request, context, entry):
    creating = entry._state.adding
    purchase = isinstance(entry, PurchaseReturn)
    posting = request.method == "POST"
    action = request.POST.get("action") if posting else None
    form_class = MilestoneForm
    if purchase:
        filed = not creating and hasattr(entry, "receipt")
        form_class = TermsForm if filed else PurchaseForm
        if action == "save":
            # A revision number alone cannot distinguish two contracts or conflicting terms.
            keys = ("contract", "order", "line")
            if (any(len(request.GET.getlist(k)) > 1 for k in keys)
                    or ("contract" in request.GET and ("order" in request.GET or "line" in request.GET))
                    or any(len(request.POST.getlist(k)) > 1 for k in ("action", "revision", *form_class.base_fields))):
                return HttpResponseBadRequest("回签合同或约定信息重复，请核对后再保存。")
        if not creating:
            context["agreements"] = entry.agreements.all()
        if not creating and (entry.confirmed or entry.start_basis == "sent") and not filed:
            from .purchase_draft import history
            versions = history(entry.order,entry.vendor,entry.purchase)
            receipt_form = context["receipt_form"] = ReceiptForm(request.POST, request.FILES) if action == "file" else ReceiptForm()
            receipt_form.fields["draft"].choices = [("", "外部来稿或未关联")] + [
                (str(pk), f"{edition.strip() or '修订编号待核对'} · {dated} · 订单版本 {revision if revision is not None else '待核对'}")
                for pk, edition, dated, revision in versions.values_list("pk", "edition", "dated", "revision")]
    if not creating:
        annotate(entry, today())
    # ModelForm validation mutates its instance even on error. Keep the saved summary separate.
    context["entry"] = copy(entry) if purchase and not creating and action == "save" else entry
    context["existing"] = not creating
    submitted = request.POST if action == "save" else None
    if form_class is PurchaseForm and submitted is not None and "start_basis" not in submitted:
        # Preserve the existing contract and pre-upgrade submissions.
        submitted = submitted.copy()
        submitted["start_basis"] = entry.start_basis
    context["form"] = form = form_class(submitted, instance=entry)
    if creating and purchase and not posting:
        form.initial["start_basis"] = "sent"
    if purchase and (not posting or action == "supplier_progress"):
        from .purchase_progress import editor
        return editor(request, context, entry)
    if not posting:
        return None
    if not creating and request.POST.get("revision") != str(entry.revision):
        return render(request, "enterprise_portal/deadlines.html",
                      {"conflict": True, "order": context.get("order"),
                       "pending_query": context.get("pending_query")}, status=409)
    if action == "save":
        if not form.is_valid():
            return None
    elif action == "file" and "receipt_form" in context:
        receipt = context["receipt_form"]
        if not receipt.is_valid():
            return None
        received = receipt.cleaned_data["received"]
        if timezone.localdate(received, CN) < (entry.confirmed or entry.sent) or received > timezone.now():
            receipt.add_error("received", "签回时间不能早于发出日或已登记的确认日，也不能晚于现在。")
            return None
        name, raw = receipt.cleaned_data["attachment"]
        PurchaseReceipt.objects.create(record=entry, received=received, filename=name, content=raw,
                                       draft_id=receipt.cleaned_data["draft"] or None)
    elif not purchase and not creating and action in ("done", "reopen"):
        entry.done_on = today() if action == "done" else None
    else:
        return HttpResponseBadRequest()
    if not creating:
        entry.revision += 1
    entry.save()
    if purchase:
        if not creating:
            original = context["entry"]
            PurchaseAgreementRecord.objects.get_or_create(
                record=entry, revision=entry.revision - 1,
                defaults=dict(event="legacy", snapshot=_agreement_snapshot(original)))
        PurchaseAgreementRecord.objects.create(record=entry, revision=entry.revision,
                                               event=action, snapshot=_agreement_snapshot(entry))
    url = reverse("enterprise-deadlines")
    pending = context.get("pending_query")
    suffix = f"&{pending}" if pending else ""
    if purchase:
        return confirmed_redirect(request, f"{url}?contract={entry.pk}&saved=1&save_revision={entry.revision}{suffix}",
                                  key="purchase_return")
    return confirmed_redirect(request, f"{url}?saved=1{suffix}", key="milestone")


def board_view(request):
    from . import compliance_milestones as compliance

    data = request.GET
    if "compliance" in data:
        if (data.getlist("compliance") != ["1"] or data.get("new", "1") != "1"
                or set(data) - {"compliance", "edit", "new", "state", "m", "save_revision", "save_receipt"}
                or any(len(v) != 1 for _, v in data.lists())):
            return HttpResponseBadRequest("请重新选择工商财税事项。")
        if not {"edit", "new"}.intersection(data):
            return compliance.index(request, today())
    if len(data.getlist("edit")) + len(data.getlist("new")) > 1:
        return HttpResponseBadRequest("请一次只选一条企业事项。")
    if request.method == "POST" and {"edit", "new"}.intersection(data):
        if (set(data) - {"edit", "new", "compliance", "state", "pending", "m", "p", "save_revision", "save_receipt"}
                or len(request.POST.getlist("category")) > 1):
            return HttpResponseBadRequest("请一次只选一条企业事项。")
    if "draft" in data or "copy" in data:
        if (any(len(v) != 1 for _, v in data.lists())
                or set(data) not in ({"copy"}, {"contract", "draft"}, {"order", "line", "draft"})
                or data.get("draft", "1") != "1"):
            return HttpResponseBadRequest("请只选一份采购单或留档版本。")
    if "watch" in data:
        if data.getlist("watch") != ["1"] or set(data) - {"watch", "saved"}:
            return HttpResponseBadRequest()
        from .currency_watch import configure
        return configure(request, today())
    if "file" in request.POST.getlist("action"):
        # A signed original is immutable. Never resolve conflicting selectors or uploads by taking the last.
        if (len(data.getlist("contract")) != 1 or "order" in data or "line" in data
                or len(request.FILES.getlist("attachment")) > 1
                or any(len(request.POST.getlist(key)) > 1 for key in ("action", "revision", "received", "draft"))):
            return HttpResponseBadRequest("回签信息重复，请核对合同和版本后只提交一份签章文件。")
    if "supplier_progress" in request.POST.getlist("action") or "progress_line" in request.POST:
        if (set(data) != {"order", "line"} or any(len(v) != 1 for _, v in data.lists())
                or request.POST.getlist("action") != ["supplier_progress"]):
            return HttpResponseBadRequest()
    if "prepare" in data:
        from .company_profile import worksheet
        return worksheet(request)
    if "profile" in data:
        from .company_profile import profile_page
        return profile_page(request)
    user = request.user
    posting = request.method == "POST"
    orders = TradeOrder.objects.filter(owner=user)
    matters = CompanyMilestone.objects.filter(owner=user)
    if "compliance" in data:
        matters = matters.filter(category__in=compliance.CATEGORIES)
    contracts = PurchaseReturn.objects.filter(order__owner=user)
    if "copy" in data:
        if posting:
            return HttpResponseBadRequest()
        from .models import PurchaseDraft
        from .purchase_draft import download
        return download(by_id(PurchaseDraft.objects.filter(order__owner=user),data["copy"]).content)
    if "draft" in data:
        from .purchase_draft import prepare
        # Always lock the order first, including when opened from a receipt.
        source = by_id(contracts,data["contract"]) if "contract" in data else None
        if posting:
            orders = orders.select_for_update()
        order = by_id(orders,str(source.order_id) if source else data.get("order",""))
        if source:
            key = source.vendor,source.purchase
        else:
            key = next((k for k,pk in purchases(order).items() if str(pk)==data.get("line")), None)
            if key is None:
                raise Http404
        return prepare(request,dict(order=order,now=today()),*key)
    if posting:
        orders = orders.select_for_update()
        contracts = contracts.select_for_update(of=("self",))
        matters = matters.select_for_update()
    if "file" in data:
        if posting or set(data) != {"file"} or len(data.getlist("file")) != 1:
            return HttpResponseBadRequest()
        entry = by_id(contracts.select_related("receipt"), data["file"])
        if not hasattr(entry, "receipt"):
            raise Http404
        response = FileResponse(BytesIO(entry.receipt.content), as_attachment=True,
                                filename=entry.receipt.filename, content_type="application/octet-stream")
        response["X-Content-Type-Options"] = "nosniff"
        return response

    contracts = contracts.select_related("order","receipt","receipt__draft").defer("receipt__content","receipt__draft__content")
    now = today()
    ctx = {"now": now, "tomorrow": now + timedelta(days=1), "week": now + timedelta(days=7)}
    ctx["pending_query"] = _pending_query(data)
    ctx["compliance_categories"] = compliance.CATEGORIES
    entry = None
    if "seasons" in data:
        ctx["saved"] = consume_confirmation(request, key="season_calendar")
        return season_board(request, ctx, matters)
    if "exhibition" in data:
        form = ctx["exhibition"] = ExhibitionForm(request.POST if posting else None)
        if posting:
            action = request.POST.get("action")
            if action not in ("preview", "save"):
                return HttpResponseBadRequest()
            if form.is_valid():
                if action == "save":
                    get_user_model().objects.select_for_update().get(pk=user.pk)
                titles = [m.title for m in form.entries]
                existing = set(matters.filter(title__in=titles).values_list("title", flat=True))
                if existing:
                    form.add_error(None, "以下事项已有记录，请回列表修改，或清空已登记日期再补其他事项。" + "、".join(sorted(existing)))
                elif action == "save":
                    for milestone in form.entries:
                        milestone.owner = user
                    CompanyMilestone.objects.bulk_create(form.entries)
                    return confirmed_redirect(request, reverse("enterprise-deadlines") + "?saved=1",
                                              key="milestone")
                else:
                    ctx["preview"] = sorted(form.entries, key=lambda m: m.due)
        return render(request, "enterprise_portal/deadlines.html", ctx)
    if "contract" in data:
        entry = by_id(contracts, data["contract"])
        ctx["saved"] = (consume_confirmation(request, key="purchase_return")
                        and data.get("save_revision") == str(entry.revision))
        ctx["order"] = entry.order
    elif "order" in data:
        order = ctx["order"] = by_id(orders, data["order"])
        contracts = contracts.filter(order=order)
        options = purchases(order)
        if "line" in data:
            key = next((k for k, pk in options.items() if str(pk) == data["line"]), None)
            if not key:
                raise Http404
            vendor, purchase = key
            previous = contracts.filter(vendor=vendor, purchase=purchase).first()
            if previous and request.POST.get("action") != "supplier_progress":
                if posting:
                    return render(request, "enterprise_portal/deadlines.html",
                                  {"conflict": True, "order": order}, status=409)
                return redirect(f"{request.path}?contract={previous.pk}")
            entry = previous or PurchaseReturn(order=order, vendor=vendor, purchase=purchase)
        else:
            from .purchase_draft import order_copies
            if not posting and data.get("pending") != "1":
                from .purchase_progress import overview
                ctx["supplier_stages"] = overview(order, now)
            ctx["copies"] = order_copies(order)
            tracked = set(contracts.values_list("vendor", "purchase"))
            ctx["options"] = [(key[0], key[1], pk) for key, pk in options.items() if key not in tracked]
    elif "edit" in data:
        entry = by_id(matters, data["edit"])
    elif "new" in data:
        entry = CompanyMilestone(owner=user)
    if isinstance(entry, CompanyMilestone):
        if ("compliance" in data or entry.category in compliance.CATEGORIES
                or request.POST.get("category") in compliance.CATEGORIES):
            return compliance.editor(request, ctx, entry)
        if "milestone" in request.POST:
            return HttpResponseBadRequest("请核对工商财税事项。")
    if entry is not None:
        response = save_entry(request, ctx, entry)
        if response is not None:
            return response
    elif posting:
        return HttpResponseBadRequest()
    else:
        due, follow = reminder_filters(now)
        ctx["saved"] = consume_confirmation(request, key="milestone")
        ctx["pending_only"] = data.get("pending") == "1"
        if ctx["pending_only"]:
            matters, contracts = matters.filter(due), contracts.filter(follow)
        if "order" not in ctx:
            ctx["matters"] = rows(request, matters.order_by(
                Case(When(due, then=0), When(done_on=None, then=1), default=2), "due", "pk"), "m")
        ctx["contracts"] = rows(request, contracts.order_by(
            Case(When(follow, then=0), When(receipt__isnull=True, then=1), default=2),
            F("due").asc(nulls_last=True), "pk"), "p")
    return render(request, "enterprise_portal/deadlines.html", ctx)


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
@timezone.override(CN)
def board(request):
    if (request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}
            or not is_verified_enterprise_session(request)
            or not can_view_business_workflows(request.user)):
        raise PermissionDenied
    if request.method == "POST":
        with transaction.atomic():
            return board_view(request)
    return board_view(request)
