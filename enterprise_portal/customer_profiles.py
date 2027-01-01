"""Owner-private customer files on top of the shared, immutable identity graph."""
import re
from uuid import uuid4
from zoneinfo import ZoneInfoNotFoundError

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from workbench.customers.service import CustomerError, decide_alias, normalize_party_text
from workbench.models import Customer, CustomerAlias
from .models import OwnerCustomerCommunication, OwnerCustomerProfile
from .customer_drafts import UpdateDraftForm, preferred_language
from .buyer_suggestions import public_buyer_hint
from .customer_buyer import BuyerEvidenceForm, recommend, record_buyer_evidence
from .customer_breaks import customer_zone, normalize_breaks
from . import customer_loyalty as care, customer_procurement, customer_inquiry_intake as intake
from .customer_contact_history import DIRECTIONS, record_direction, reply_monitor
from .customer_routes import BuyerRouteForm, route_context, retire, season_route, StartSampleForm, cancel_sample
from .models import BuyerRoute
from .customer_outreach import paused, refresh_interval, waiting_until, contact_windows, pending_stops

GRADES = OwnerCustomerProfile._meta.get_field("grade").choices
STATUSES = OwnerCustomerProfile.Status.choices


def can_create(caps):
    return all(caps[key] for key in ("owner_tools", "customer_insights", "customer_alias_create", "customer_create_from_alias"))


def text(label, limit):
    return forms.CharField(label=label, max_length=limit, required=False)


class ProfileForm(forms.Form):
    display_name = text("个人显示名称（留空沿用共享名称）", 200)
    name_en = text("英文名称", 200)
    short_name = text("简称", 80)
    country = text("国家", 80)
    region = text("地区", 80)
    timezone = text("城市时区，例如 Europe/London", 64)
    local_time = forms.TimeField(label="客户当地适宜联系时间（默认 09:00）",required=False,
        input_formats=["%H:%M"],widget=forms.TimeInput(format="%H:%M",attrs={"type":"time"}))
    contact_days = forms.RegexField(label="可联系星期（1 到 7 代表周一到周日，默认 12345）",
        regex=r"^[1-7]{1,7}\Z",required=False,max_length=7,
        error_messages={"invalid":"请用数字 1 到 7 表示星期，例如 12345。"})
    contact_breaks = forms.CharField(
        label="客户休假日期（按当地时区，含首尾，每行一段）", required=False, max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "2027-01-01\n2027-07-10..2027-07-31"}))
    language = text("语言", 32)
    outreach = forms.ChoiceField(label="主动联系（本账号下该客户的全部沟通渠道）",required=False,
        choices=[("","保持原设置"),("stop","客户退订或要求停止联系"),("resume","已复核，解除停止联系")])
    contact_gap = forms.IntegerField(label="每次沟通后至少间隔几天再跟进（留空不改，0 取消）",
        min_value=0,max_value=3650,required=False)
    main_email = forms.EmailField(label="主邮箱", required=False)
    main_phone = text("主电话", 64)
    whatsapp = text("WhatsApp", 64)
    website = text("网站", 300)
    address = text("地址", 500)
    source_channel = text("来源渠道", 64)
    grade = forms.ChoiceField(label="等级", choices=[("", "未分级"), *GRADES], required=False)
    status = forms.ChoiceField(label="客户状态", choices=STATUSES, initial="active")
    owner = text("负责人", 64)
    currency = text("币种", 8)
    payment_terms = text("付款条件", 120)
    tax_id = text("税号", 64)
    tags = text("标签（逗号分隔）", 600)
    notes = forms.CharField(label="备注", max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean_local_time(self):
        value=self.cleaned_data["local_time"]
        return value.strftime("%H:%M") if value else ""

    def clean_contact_days(self):
        return "".join(sorted(set(self.cleaned_data["contact_days"])))

    def clean_contact_breaks(self):
        value = self.cleaned_data["contact_breaks"]
        if not value:
            return ""
        dates = normalize_breaks(value)
        if not dates:
            raise forms.ValidationError("请填写休假日期，清除时请留空。")
        return dates

    def clean(self):
        data = super().clean()
        if data.get("contact_breaks") and "timezone" in data:
            try:
                customer_zone(data["timezone"])
            except (ValueError, ZoneInfoNotFoundError, OSError):
                self.add_error("timezone", "登记休假日期时，请填写有效的客户城市时区，例如 Europe/London。")
        return data

    def clean_display_name(self):
        name = self.cleaned_data["display_name"]
        if name:
            try:
                normalize_party_text(name)
            except CustomerError:
                raise forms.ValidationError("客户名称无效，请核对长度和内容。") from None
        if any(ord(char) < 32 for char in name):
            raise forms.ValidationError("名称不能含控制字符。")
        return name

    def clean_tags(self):
        tags = list(dict.fromkeys(tag.strip() for tag in re.split(r"[,，、;；]", self.cleaned_data["tags"]) if tag.strip()))
        if len(tags) > 20 or any(len(tag) > 24 for tag in tags):
            raise forms.ValidationError("最多 20 个标签，每个不超过 24 个字。")
        return ", ".join(tags)


class CreateForm(ProfileForm):
    display_name = forms.CharField(label="客户名称（共享身份）", max_length=200)



class ContactForm(forms.Form):
    name = forms.CharField(label="姓名", max_length=120)
    title = text("职务", 120)
    email = forms.EmailField(label="邮箱", required=False)
    phone = text("电话", 64)
    notes = text("备注", 300)
    is_primary = forms.BooleanField(label="主联系人", required=False)


class CommunicationForm(forms.Form):
    happened_on = forms.DateField(label="沟通日期", initial=timezone.localdate, widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date"}))
    channel = forms.ChoiceField(label="方式", choices=OwnerCustomerCommunication._meta.get_field("channel").choices)
    direction = forms.ChoiceField(label="沟通方向", choices=list(DIRECTIONS.items()), required=False)
    summary = forms.CharField(label="沟通内容", max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    next_follow_up_on = forms.DateField(label="下次跟进", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    resolves = forms.ChoiceField(label="同步完成已采纳建议", required=False, error_messages={
        "invalid_choice": "原关联建议已不可用，请重新选择或改为“不关联”。",
    })

    def __init__(self, actions, **kwargs):
        super().__init__(**kwargs)
        self.fields["happened_on"].widget.attrs["max"] = timezone.localdate().isoformat()
        self.fields["resolves"].choices = [("", "不关联")] + [(a.pk, a.suggestion) for a in actions if a.status == "accepted"]
        if len(self.fields["resolves"].choices) == 1 and not self.data.get("resolves"):
            self.fields["resolves"].widget = forms.HiddenInput()

    def clean(self):
        data = super().clean()
        day, due = data.get("happened_on"), data.get("next_follow_up_on")
        if day and day > timezone.localdate():
            self.add_error("happened_on", "沟通日期不能晚于今天。")
        if day and due and due < day:
            self.add_error("next_follow_up_on", "下次跟进不能早于本次沟通。")
        return data


def check_followup_date(profile, form):
    """Check the owner's contact policy under the profile lock before appending a communication."""
    due = form.cleaned_data["next_follow_up_on"]
    if due and (paused(profile) or pending_stops(profile.owner, profile.customer_id, profile)):
        form.add_error("next_follow_up_on", "本客户已暂停主动联系。可记录来电来信，请清空下次跟进日期。")
        return False
    earliest = refresh_interval(profile, form.cleaned_data["happened_on"])
    if due and earliest and due < earliest:
        hint = "" if form.fields["next_follow_up_on"].required else "可留空。"
        form.add_error("next_follow_up_on",
                       f"按最短联系间隔，最早可在 {earliest} 安排内部复核。联系前请核对客户当地的休假和可联系时段。{hint}")
        return False
    return True


def _valid_fields(request, form, *extra):
    allowed = {"csrfmiddlewaretoken", "operation", *form.fields, *extra}
    return all(key in allowed and len(vals) == 1 for key, vals in request.POST.lists())


def _name_conflict(owner, normalized, customer_id=None):
    # Called under the identity writer lock. Old shared customers may predate aliases.
    if OwnerCustomerProfile.objects.filter(owner=owner, details__normalized_name=normalized).exclude(
            customer_id=customer_id).exists():
        return True
    aliases = CustomerAlias.objects.filter(normalized_text=normalized)
    if (aliases.exclude(customer_id=customer_id) if customer_id else aliases).exists():
        return True
    for existing in Customer.objects.exclude(pk=customer_id).values_list("display_name", flat=True).iterator():
        try:
            if normalize_party_text(existing)[1] == normalized:
                return True
        except CustomerError:
            continue
    return False


def _save_details(profile, data):
    private = {key: profile.details[key] for key in (
        "reviewed_stops", "buyer_evidence", "procurement", "print_references", "contact_directions", "inquiries", "loyalty")
               if key in profile.details}
    stopped=profile.details.get("outreach")=="stop"
    gap=data.get("contact_gap")
    if gap is None:
        gap=profile.details.get("contact_gap")
    profile.grade = data["grade"]
    profile.status = data["status"]
    profile.details = {key: data[key] for key in ProfileForm.base_fields if key not in ("grade", "status", "display_name")}
    profile.details.update(private)
    if not data.get("outreach") and stopped:
        profile.details["outreach"]="stop"
    elif data.get("outreach")!="stop":
        profile.details.pop("outreach",None)
    if gap:
        profile.details["contact_gap"]=gap
    else:
        profile.details.pop("contact_gap",None)
    refresh_interval(profile)
    if data.get("display_name"):
        name, normalized = normalize_party_text(data["display_name"])
        profile.details.update(display_name=name, normalized_name=normalized)


def create_customer(request, context):
    from .customer_operations import _fresh_post_caps, _lock_customer_identity
    if not can_create(context["caps"]):
        raise PermissionDenied
    form = CreateForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if request.POST.get("operation") != "create_customer" or not _valid_fields(request, form):
            return HttpResponseBadRequest("建档参数无效。")
        if form.is_valid():
            try:
                with transaction.atomic():
                    _lock_customer_identity()
                    if not can_create(_fresh_post_caps(request, "owner_tools")):
                        raise PermissionDenied
                    name, normalized = normalize_party_text(form.cleaned_data["display_name"])
                    if _name_conflict(request.user, normalized):
                        raise CustomerError("duplicate_customer", 409)
                    alias = CustomerAlias.objects.create(raw_text=name, normalized_text=normalized)
                    customer = decide_alias(alias.pk, "confirm", display_name=name).customer
                    profile = OwnerCustomerProfile(owner=request.user, customer=customer)
                    _save_details(profile, {**form.cleaned_data, "display_name": ""})
                    profile.save()
            except (CustomerError, IntegrityError):
                form.add_error("display_name", "请核对名称及已有客户或别名，不能重复建档。")
            else:
                messages.success(request, "客户已建档。")
                return redirect(reverse("enterprise-workbench-customer-detail", args=[customer.pk]))
    return render(request, "workbench/enterprise_customer_create.html", {**context, "profile_form": form})


def remember_followup_receipt(request, customer_id, text):
    # Store only one pending confirmation. Never put a source draft in the session.
    request.session["customer_followup_receipt"] = [str(request.user.pk), str(customer_id), text]


def profile_context(user, customer_id, context, family):
    profile = OwnerCustomerProfile.objects.filter(owner=user, customer_id=customer_id).first()
    initial = {**profile.details, "grade": profile.grade, "status": profile.status} if profile else {}
    contacts = profile.contacts if profile else []
    for contact in contacts:
        contact["form"] = ContactForm(initial=contact, auto_id=f"contact_{contact['id']}_%s")
    actions = context["actions"] if context["owner_followup_enabled"] else []
    logs = OwnerCustomerCommunication.objects.filter(profile__owner=user, profile__customer_id__in=family)
    previous = OwnerCustomerProfile.objects.filter(owner=user, customer_id__in=family).exclude(customer_id=customer_id)
    wait=waiting_until(profile, user, customer_id)
    pending = pending_stops(user, customer_id, profile)
    evidence = profile.details.get("buyer_evidence") if profile else None
    history=list(logs[:50])
    # The timeline includes merged profiles. The agenda uses this profile only.
    current = history[0] if history else None
    if current and current.profile_id != (profile.pk if profile else None):
        current = profile.communications.first() if profile else None
    return {
        "care": care.context(profile, paused(profile) or bool(wait or pending)) if context["caps"]["batch_detail"] else {},
        "crm_profile": profile, "crm_revision": profile.revision if profile else 0,
        "profile_form": ProfileForm(initial=initial), "contacts": contacts,
        "contact_form": ContactForm(auto_id="contact_%s"), "status_choices": STATUSES,
        "inquiry_form": intake.IntakeForm(profile) if profile and not profile.archived else None,
        "inquiry_history": intake.history(user.pk, customer_id, reply_profile=(
            profile if context["caps"]["batch_detail"] and not (paused(profile) or wait or pending) else None
        )),
        "reply_monitor": reply_monitor(logs, history),
        "communication_form": CommunicationForm(actions), "communications": history, "current_communication": current,
        "merged_stops": ",".join(map(str, pending)),
        "buyer_form": BuyerEvidenceForm(initial={**(evidence or {}), "external_purchase": ""}, auto_id="buyer_%s"),
        "buyer_history": evidence.get("history", []) if evidence else [],
        "buyer_advice": recommend(evidence),
        "public_buyer_hint": public_buyer_hint(profile, context["customer"]["display_name"]),
        **customer_procurement.procurement_context(
            profile, context["customer"]["display_name"], discovery=context["caps"].get("customer_insights", False)),
        "route_form": BuyerRouteForm(user, customer_id), "buyer_routes": route_context(user, customer_id, family),
        "update_form": (UpdateDraftForm(user, initial={"locale":preferred_language(profile)})
                        if profile and context["caps"]["batch_detail"] else None),
        "contact_windows":None if pending else contact_windows(profile,history[0] if history else None,timezone.now()),
        "communication_count": logs.count(), "previous_profiles": previous.select_related("customer"),
        "followup_paused": paused(profile) or bool(wait or pending), "contact_after":wait,
    }


OPERATIONS = {*care.OPERATIONS, "save_profile", "change_status", "primary_contact", "save_contact", "remove_contact",
              "log_communication", "archive_profile", "assess_buyer", "apply_buyer_grade", "clear_buyer",
              "add_buyer_route", "confirm_buyer_route", "retire_buyer_route", "start_sample", "void_sample",
              "preview_inquiry", "confirm_inquiry", *customer_procurement.OPERATIONS}


def change_profile(request, customer_id):
    from .customer_insights import CUSTOMER_ID, _detail_filters, render_detail
    from .customer_operations import _fresh_post_caps, _lock_customer_identity, _post_caps, workbook_candidate_url
    from .customer_followups import owner_customer_followup_context, transition_owner_followup_action
    if not _post_caps(request, "owner_tools")["customer_insights"]:
        raise PermissionDenied
    try:
        _, _, origin = _detail_filters(request.GET)
    except ValueError:
        return HttpResponseBadRequest("筛选参数无效。")
    if not CUSTOMER_ID.fullmatch(customer_id):
        return HttpResponseBadRequest("客户编号无效。")
    op = request.POST["operation"]
    tab = "overview" if op in (*care.OPERATIONS, "log_communication", "change_status", "preview_inquiry", "confirm_inquiry") else "profile"
    draft = {"tab": tab}
    changed, buyer_message = True, ""
    try:
        with transaction.atomic():
            _lock_customer_identity()
            customer = get_object_or_404(Customer.objects.select_for_update(), pk=customer_id, merged_into__isnull=True)
            caps = _fresh_post_caps(request, "owner_tools")
            if not caps["customer_insights"]:
                raise PermissionDenied
            profile = OwnerCustomerProfile.objects.select_for_update().filter(owner=request.user, customer=customer).first()
            form, extra = forms.Form(), []
            if op == "log_communication" and not (profile and profile.archived):
                actions = owner_customer_followup_context(request.user, customer_id)["actions"] if caps["customer_action_decide"] else []
                form = CommunicationForm(actions, data=request.POST)
                draft.update(communication_form=form)
            if request.POST.get("revision") != str(profile.revision if profile else 0):
                raise CustomerError("profile_changed", 409)
            if not profile:
                profile = OwnerCustomerProfile(owner=request.user, customer=customer, revision=0)
            if profile.archived and op != "archive_profile":
                raise CustomerError("archived", 409)
            if op in care.OPERATIONS:
                if not caps["batch_detail"]:
                    raise PermissionDenied
                if not profile.pk or request.GET or request.FILES:
                    raise CustomerError("invalid_fields", 400)
                extra = ["care_ticket"]
                if op == "save_care":
                    form = care.CareForm(request.POST)
            elif op in ("preview_inquiry", "confirm_inquiry"):
                if not profile.pk or origin or request.GET or "email_file" in request.POST or (
                        request.FILES and (op != "preview_inquiry" or set(request.FILES) != {"email_file"}
                                          or len(request.FILES.getlist("email_file")) != 1)):
                    raise CustomerError("invalid_fields", 400)
                if op == "preview_inquiry":
                    form = intake.IntakeForm(profile, request.POST, request.FILES)
                    draft["inquiry_form"] = form
                else:
                    extra = ["reviewed", "ticket"]
            elif op == "save_profile":
                extra = ["merged_stops"]
                # Old forms omit schedule fields. Bind saved values for validation and error redisplay.
                fields = request.POST.copy()
                for key in ("timezone", "contact_days", "local_time", "contact_breaks"):
                    if key not in fields and key in profile.details:
                        fields[key] = profile.details[key]
                form = ProfileForm(fields)
                draft.update(profile_form=form, editing=True)
            elif op == "add_buyer_route":
                form = BuyerRouteForm(request.user,customer_id,request.POST)
                draft.update(route_form=form, editing=False)
            elif op in ("retire_buyer_route","confirm_buyer_route"):
                extra = ["route_id"]
            elif op in ("start_sample","void_sample"):
                route = season_route(request.user,customer_id,request.POST.get("route_id",""))
                extra = ["route_id"]
                if op == "start_sample":
                    form = StartSampleForm(route,request.POST)
                    draft.update(sample_route=route.pk, sample_draft=form, editing=False)
                else:
                    extra.append("record_id")
            elif op == "assess_buyer":
                form = BuyerEvidenceForm(request.POST, auto_id="buyer_%s")
                draft.update(buyer_form=form, editing=False)
            elif op == "import_procurement":
                from .customer_shipments import ShipmentImportForm
                if request.FILES:
                    raise CustomerError("invalid_fields", 400)
                form = ShipmentImportForm(profile, request.POST)
                draft.update(shipment_form=form, editing=False)
            elif op == "add_procurement":
                form = customer_procurement.ProcurementForm(profile, request.POST)
                draft.update(procurement_form=form, editing=False)
            elif op in customer_procurement.OPERATIONS:
                extra = ["record_id", "checked"]
            elif op == "apply_buyer_grade":
                result = recommend(profile.details.get("buyer_evidence"))
                if not result or not result.get("grade"):
                    raise CustomerError("profile_changed", 409)
                profile.grade = result["grade"]
            elif op == "clear_buyer":
                if not profile.details.pop("buyer_evidence", None):
                    raise CustomerError("profile_changed", 409)
            elif op == "change_status":
                extra = ["status"]
                if not profile.pk or request.POST.get("status") not in OwnerCustomerProfile.Status.values:
                    raise CustomerError("invalid_status", 400)
                profile.status = request.POST["status"]
            elif op == "archive_profile":
                extra = ["confirm"]
                if not profile.pk or request.POST.get("confirm") != "yes":
                    raise CustomerError("confirm_archive", 400)
                profile.archived = not profile.archived
            elif op in ("save_contact", "remove_contact", "primary_contact"):
                extra = ["contact_id"]
                key = request.POST.get("contact_id", "")
                old = next((c for c in profile.contacts if c["id"] == key), None)
                if (key or op != "save_contact") and not old:
                    raise CustomerError("unknown_contact", 409)
                if op == "save_contact":
                    form = ContactForm(request.POST, auto_id="contact_%s")
                    draft.update(contact_form=form, contact_key=key)
                elif op == "primary_contact":
                    for contact in profile.contacts:
                        contact["is_primary"] = contact == old
                else:
                    profile.contacts.remove(old)
            if origin and not workbook_candidate_url(request.user.pk, caps, origin, customer_id=customer_id):
                raise CustomerError("candidate_stale", 409)
            if not _valid_fields(request, form, "revision", *extra):
                raise CustomerError("invalid_fields", 400)
            if form.is_bound and not form.is_valid():
                raise CustomerError("invalid_form", 400)
            if op == "log_communication" and not check_followup_date(profile, form):
                raise CustomerError("invalid_form",400)
            if op == "preview_inquiry":
                return render_detail(request, customer_id, profile_ui={
                    "tab": "overview", "inquiry_review": intake.preview(profile, form),
                })
            if op in care.OPERATIONS:
                care.change(profile, op, request.POST, form)
            elif op == "confirm_inquiry":
                intake.confirm(profile, request.POST)
            elif op == "save_profile":
                if form.cleaned_data.get("outreach") == "resume":
                    pending = pending_stops(request.user, customer_id, profile)
                    if request.POST.get("merged_stops", "") != ",".join(map(str, pending)):
                        raise CustomerError("profile_changed", 409)
                    if pending:
                        profile.details.setdefault("reviewed_stops", []).extend(pending)
                name = form.cleaned_data["display_name"]
                if name and name != profile.details.get("display_name") and _name_conflict(
                        request.user, normalize_party_text(name)[1], customer_id):
                    form.add_error("display_name", "该名称已用于其他客户或别名，请换一个显示名称。")
                    raise CustomerError("invalid_form", 400)
                _save_details(profile, form.cleaned_data)
            elif op == "add_buyer_route":
                BuyerRoute.objects.create(owner=request.user,purchaser=customer,**form.cleaned_data)
            elif op == "retire_buyer_route":
                retire(request.user, customer_id, request.POST.get("route_id",""))
            elif op == "confirm_buyer_route":
                link = season_route(request.user,customer_id,request.POST.get("route_id",""),confirmed=False)
                link.confirmed = True
                link.save(update_fields=["confirmed"])
            elif op == "start_sample":
                form.record()
            elif op == "void_sample":
                cancel_sample(route,request.POST.get("record_id",""))
            elif op == "assess_buyer":
                changed, buyer_message = record_buyer_evidence(profile, form.cleaned_data)
            elif op in ("add_procurement", "import_procurement"):
                form.record()
            elif op in customer_procurement.OPERATIONS:
                customer_procurement.review(profile, op, request.POST)
            elif op == "save_contact":
                if form.cleaned_data["is_primary"]:
                    for row in profile.contacts:
                        row["is_primary"] = False
                if old:
                    old.update(form.cleaned_data)
                elif len(profile.contacts) < 100:
                    profile.contacts.append({"id": uuid4().hex, **form.cleaned_data})
                else:
                    form.add_error(None, "每个档案最多 100 位联系人。")
                    raise CustomerError("too_many", 400)
            if changed:
                profile.revision += 1
                profile.save()
            if op == "log_communication":
                data = dict(form.cleaned_data)
                key = data.pop("resolves")
                if key:
                    action, _ = transition_owner_followup_action(
                        request.user, customer_id, key, "accepted", "complete", uuid4().hex, "已登记沟通记录",
                    )
                    data["resolves"] = action
                direction = data.pop("direction")
                entry = OwnerCustomerCommunication.objects.create(profile=profile, **data)
                record_direction(profile, entry, direction)
    except (CustomerError, IntegrityError) as exc:
        draft["crm_error"] = ("档案或建议已变化，请刷新核对后重试。" if getattr(exc, "status", 409) == 409
                              else "请检查表单内容后重试。")
        if op in care.OPERATIONS:
            draft["crm_error"] = {
                "care_duplicate": "已有同类回访或同款新品计划，请修改原计划。",
                "care_limit": "每份档案最多同时保留 12 项维护计划。",
                "care_identity": "不能替换计划类型或商品，请先取消原计划。",
                "care_interval": "回访周期不能短于档案中的最短联系间隔。",
                "care_paused": "已暂停或尚在联系间隔内，请先核对档案。",
                "care_sku": "商品已变化或不可用，请核对在用编码，取消失效计划后重新安排。",
                "care_early": "计划尚未到复核日。",
            }.get(getattr(exc, "code", None), draft["crm_error"])
            if getattr(exc, "code", None) == "invalid_form":
                draft["crm_error"] = "；".join(message for errors in form.errors.values() for message in errors)
        if op in ("preview_inquiry", "confirm_inquiry"):
            draft["inquiry_error"] = {
                "inquiry_duplicate": "同一 SKU 的来源编号或正文已经登记，请核对已合并档案。",
                "inquiry_full": "本档案已存 50 份询盘，不能继续添加。",
                "inquiry_stale": "预览已失效或尚未勾选核对，请重新预览。",
            }.get(getattr(exc, "code", ""), draft["crm_error"])
        if "communication_form" in draft and getattr(exc, "status", 409) == 409:
            draft["communication_conflict"] = True
            draft["crm_error"] = "档案或建议已变化，本次未新增沟通记录。请先核对下方跟进记录，已保存的内容无需再提交。"
        if getattr(exc, "code", None) == "candidate_stale":
            draft["crm_error"] = "商业候选或客户归属已变化，本次未保存。请保留填写内容，从客户列表重新核对。"
        response = render_detail(request, customer_id, profile_ui=draft)
        response.status_code = getattr(exc, "status", 409)
        return response
    if op == "log_communication":
        remember_followup_receipt(request, customer_id, "沟通记录已保存。")
    elif buyer_message:
        messages.info(request, buyer_message)
    else:
        messages.success(request, "客户档案已更新。")
    params = request.GET.copy()
    params.pop("edit", None)
    params["tab"] = tab
    anchor = "#buyer-evidence" if op in ("assess_buyer", "apply_buyer_grade", "clear_buyer") else ""
    if op in ("add_buyer_route","confirm_buyer_route","retire_buyer_route","start_sample","void_sample"):
        anchor = "#buyer-routes"
    if op in care.OPERATIONS:
        anchor = "#care-plans"
    if op == "confirm_inquiry":
        anchor = "#inquiry-intake"
    if op in customer_procurement.OPERATIONS:
        anchor = "#customer-procurement"
    return redirect(f"{request.path}?{params.urlencode()}{anchor}")
