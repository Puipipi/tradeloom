"""Owner-private customer files on top of the shared, immutable identity graph."""
import re
from uuid import uuid4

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
    timezone = text("时区", 64)
    language = text("语言", 32)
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
    summary = forms.CharField(label="沟通内容", max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    next_follow_up_on = forms.DateField(label="下次跟进", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    resolves = forms.ChoiceField(label="同步完成已采纳建议", required=False)

    def __init__(self, actions, **kwargs):
        super().__init__(**kwargs)
        self.fields["happened_on"].widget.attrs["max"] = timezone.localdate().isoformat()
        self.fields["resolves"].choices = [("", "不关联")] + [(a.pk, a.suggestion) for a in actions if a.status == "accepted"]
        if len(self.fields["resolves"].choices) == 1:
            self.fields["resolves"].widget = forms.HiddenInput()

    def clean(self):
        data = super().clean()
        day, due = data.get("happened_on"), data.get("next_follow_up_on")
        if day and day > timezone.localdate():
            self.add_error("happened_on", "沟通日期不能晚于今天。")
        if day and due and due < day:
            self.add_error("next_follow_up_on", "下次跟进不能早于本次沟通。")
        return data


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
    profile.grade = data["grade"]
    profile.status = data["status"]
    profile.details = {key: data[key] for key in ProfileForm.base_fields if key not in ("grade", "status", "display_name")}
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


def profile_context(user, customer_id, context, family):
    profile = OwnerCustomerProfile.objects.filter(owner=user, customer_id=customer_id).first()
    initial = {**profile.details, "grade": profile.grade, "status": profile.status} if profile else {}
    contacts = profile.contacts if profile else []
    for contact in contacts:
        contact["form"] = ContactForm(initial=contact, auto_id=f"contact_{contact['id']}_%s")
    actions = context["actions"] if context["owner_followup_enabled"] else []
    logs = OwnerCustomerCommunication.objects.filter(profile__owner=user, profile__customer_id__in=family)
    previous = OwnerCustomerProfile.objects.filter(owner=user, customer_id__in=family).exclude(customer_id=customer_id)
    return {
        "crm_profile": profile, "crm_revision": profile.revision if profile else 0,
        "profile_form": ProfileForm(initial=initial), "contacts": contacts,
        "contact_form": ContactForm(auto_id="contact_%s"), "status_choices": STATUSES,
        "communication_form": CommunicationForm(actions), "communications": logs[:50],
        "communication_count": logs.count(), "previous_profiles": previous.select_related("customer"),
        "followup_paused": bool(profile and (profile.archived or profile.status == "blacklist")),
    }


OPERATIONS = {"save_profile", "change_status", "primary_contact", "save_contact", "remove_contact", "log_communication", "archive_profile"}


def change_profile(request, customer_id):
    from .customer_insights import CUSTOMER_ID, _filters, render_detail
    from .customer_operations import _fresh_post_caps, _lock_customer_identity, _post_caps
    from .customer_followups import owner_customer_followup_context, transition_owner_followup_action
    if not _post_caps(request, "owner_tools")["customer_insights"]:
        raise PermissionDenied
    try:
        _filters(request.GET, timeline=True)
    except ValueError:
        return HttpResponseBadRequest("筛选参数无效。")
    if not CUSTOMER_ID.fullmatch(customer_id):
        return HttpResponseBadRequest("客户编号无效。")
    op = request.POST["operation"]
    tab = "overview" if op in ("log_communication", "change_status") else "profile"
    draft = {"tab": tab}
    try:
        with transaction.atomic():
            _lock_customer_identity()
            customer = get_object_or_404(Customer.objects.select_for_update(), pk=customer_id, merged_into__isnull=True)
            caps = _fresh_post_caps(request, "owner_tools")
            if not caps["customer_insights"]:
                raise PermissionDenied
            profile = OwnerCustomerProfile.objects.select_for_update().filter(owner=request.user, customer=customer).first()
            if request.POST.get("revision") != str(profile.revision if profile else 0):
                raise CustomerError("profile_changed", 409)
            if not profile:
                profile = OwnerCustomerProfile(owner=request.user, customer=customer, revision=0)
            if profile.archived and op != "archive_profile":
                raise CustomerError("archived", 409)
            form, extra = forms.Form(), []
            if op == "save_profile":
                form = ProfileForm(request.POST)
                draft.update(profile_form=form, editing=True)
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
            elif op == "log_communication":
                actions = owner_customer_followup_context(request.user, customer_id)["actions"] if caps["customer_action_decide"] else []
                form = CommunicationForm(actions, data=request.POST)
                draft.update(communication_form=form)
            if not _valid_fields(request, form, "revision", *extra):
                raise CustomerError("invalid_fields", 400)
            if form.is_bound and not form.is_valid():
                raise CustomerError("invalid_form", 400)
            if op == "save_profile":
                name = form.cleaned_data["display_name"]
                if name and name != profile.details.get("display_name") and _name_conflict(
                        request.user, normalize_party_text(name)[1], customer_id):
                    form.add_error("display_name", "该名称已用于其他客户或别名，请换一个显示名称。")
                    raise CustomerError("invalid_form", 400)
                _save_details(profile, form.cleaned_data)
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
                OwnerCustomerCommunication.objects.create(profile=profile, **data)
    except (CustomerError, IntegrityError) as exc:
        draft["crm_error"] = ("档案或建议已变化，请刷新核对后重试。" if getattr(exc, "status", 409) == 409
                              else "请检查表单内容后重试。")
        response = render_detail(request, customer_id, profile_ui=draft)
        response.status_code = getattr(exc, "status", 409)
        return response
    messages.success(request, "沟通记录已保存。" if op == "log_communication" else "客户档案已更新。")
    params = request.GET.copy()
    params.pop("edit", None)
    params["tab"] = tab
    return redirect(f"{request.path}?{params.urlencode()}")
