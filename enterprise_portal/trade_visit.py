"""An owner explicitly records one actual visit per saved lead in their private CRM."""
from collections import defaultdict

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone

from .customer_operations import _fresh_post_caps, _lock_customer_identity
from .customer_outreach import paused_customers
from .customer_profiles import CommunicationForm, check_followup_date
from .models import OwnerCustomerCommunication, OwnerCustomerProfile, TradeContact, TradeOrder
from .trade_buyer import buyer_boundary
from .trade_logic import state
from .trade_samples import parcel_key


class VisitForm(CommunicationForm):
    visit_target = forms.ChoiceField(label="我的客户档案", error_messages={
        "invalid_choice": "档案已更新、已停联或不可用，请重新核对。"})
    visit_styles = forms.MultipleChoiceField(label="客户感兴趣的款式", widget=forms.CheckboxSelectMultiple)
    visit_samples = forms.MultipleChoiceField(label="相关样品和运单（选填）", required=False,
                                             widget=forms.CheckboxSelectMultiple)
    visit_confirm = forms.BooleanField(label="我已核对客户身份、实际会面和联系意愿，按此日期更新档案下次跟进",
                                      widget=forms.CheckboxInput(attrs={"value": "yes"}))

    def __init__(self, snapshot, targets, data, contacts=()):
        action = snapshot["lead"].get("action")
        super().__init__([], data=data, auto_id="visit_%s",
                         initial={"next_follow_up_on": snapshot["lead"].get("next_date"),
                                  "summary": action if isinstance(action, str) else ""})
        del self.fields["channel"], self.fields["resolves"]
        self.fields["happened_on"].label = "实际会面日期"
        self.fields["summary"].label = "沟通要点与下一步"
        if not self.is_bound and self.initial["summary"]:
            self.fields["summary"].label += "（已带入本单最近一次跟进的下一步，请核对或修改）"
        self.fields["next_follow_up_on"].required = True
        self.fields["visit_target"].choices = [("", "请核对后选择")] + list(targets)
        if contacts:
            self.fields["visit_contact"] = forms.ChoiceField(
                label="实际会面联系人（选填，核对当时的公司和职务后选择）", required=False,
                choices=[("", "未指定联系人")] + [
                    (c["id"], f'{c["name"]} · {c.get("title") or "未填职务"} · {c["id"][-8:]}')
                    for c in contacts],
                error_messages={"invalid_choice": "联系人已更新或不属于本档案，请刷新后重新核对。"})
        self.styles = {str(r.pk): code for code, r in snapshot["items"].items()}
        self.fields["visit_styles"].choices = [(str(r.pk), f'{code} · {r.details["name"]}（款式 #{r.pk}）')
                                               for code, r in snapshot["items"].items()]
        parcels = defaultdict(list)
        for row in snapshot["parcels"]:
            if row.unverified_samples:
                continue
            for key in row.details.get("swatches", ()):
                parcels[str(key)].append(f'{row.details["carrier"]} · {row.details["tracking"]}（运单 #{row.pk}）')
        self.samples = {str(r.pk): r.details["item"] for r in snapshot["groups"]["sample"]}
        self.fields["visit_samples"].choices = [
            (str(r.pk), f'{r.details["item"]} · {r.details["sample_id"]}（样品 #{r.pk}）'
             + "".join(f" · {parcel}" for parcel in parcels[str(r.pk)])) for r in snapshot["groups"]["sample"]]
        if not self.samples:
            del self.fields["visit_samples"]
        self.order_fields(["visit_target", "visit_contact", "visit_styles", "visit_samples", "happened_on",
                           "summary", "next_follow_up_on", "visit_confirm"])

    def clean(self):
        data = super().clean()
        styles = {self.styles[k] for k in data.get("visit_styles", [])}
        if any(self.samples[k] not in styles for k in data.get("visit_samples", [])):
            self.add_error("visit_samples", "请只选本次意向款对应的样品，另请核对样品版次。")
        if data.get("next_follow_up_on") and data["next_follow_up_on"] < timezone.localdate():
            self.add_error("next_follow_up_on", "回访日期不能早于今天。")
        return data


def visit_context(owner, order, snapshot, data=None):
    leads = snapshot["groups"]["lead"]
    if not leads or not snapshot["items"]:
        return {"visit_notice": "先保存客户跟进和款式，再从这里安排展会或拜访回访。"}
    # An exact refused directory label can veto a handoff, never identify the target.
    cards = TradeContact.objects.filter(owner=owner, kind="buyers", label=order.customer)
    if data is not None:
        cards = cards.select_for_update()
    if snapshot["lead"].get("stage") in ("暂停", "拒绝联系") or "拒绝联系" in cards.values_list("status", flat=True):
        return {"visit_notice": "本单或同名客户名录已停联，不能安排回访。"}
    boundary = buyer_boundary(snapshot["groups"])
    if boundary:
        # The change itself is the first lead for this buyer. Keep the full order history intact.
        leads = [r for r in leads if r.pk >= boundary]
        items = {code: r for code, r in snapshot["items"].items() if r.pk > boundary}
        if not items:
            return {"visit_notice": "客户关联已变更。请先在「款式与包装」登记当前客户的款式，或到客户档案手工登记回访。"}
        samples = [r for r in snapshot["groups"]["sample"] if r.pk > boundary and r.details["item"] in items]
        # An edit to a previous buyer's waybill appends a new row under its original key.
        previous = {parcel_key(r.details) for r in snapshot["groups"]["parcel"] if r.pk < boundary}
        parcels = [r for r in snapshot["parcels"] if r.pk > boundary
                   and parcel_key(r.details) not in previous and not r.unverified_samples]
        snapshot = dict(snapshot, items=items, parcels=parcels, groups=dict(snapshot["groups"], sample=samples))
    first, latest = leads[0], leads[-1]
    if any(not isinstance(value, str) or not value.strip()
           for row in (first, latest) for value in (row.details.get("channel"), row.details.get("source"))):
        return {"visit_notice": "来源资料不完整。请先核对原始记录，再到客户档案手工登记。"}
    marker = f"【业务跟进 #{latest.pk}】"
    prior = OwnerCustomerCommunication.objects.filter(
        profile__owner=owner, summary__startswith=marker).select_related("profile__customer").first()
    if prior:
        return {"visit_notice": "这次跟进已写入客户档案。新会面请先在本单保存新的跟进记录。",
                "visit_customer": None if prior.profile.customer.merged_into_id else prior.profile.customer_id}
    profiles = OwnerCustomerProfile.objects.filter(
        owner=owner, customer__merged_into__isnull=True, archived=False).exclude(paused_customers(owner))
    # An existing explicit acquisition link can constrain the choice, never select it.
    linked = next((r.details["buyer_record"] for r in reversed(leads) if r.details.get("buyer_record")), None)
    contacts = ()
    if linked and linked != "unlink":
        profiles = profiles.filter(customer_id=linked)
        # Never offer another customer's contacts or infer the attendee from a name.
        contacts = profiles.values_list("contacts", flat=True).first() or ()
    targets = [(f"{pk}:{revision}", f"{name or shared} · {key[-8:]}") for pk, revision, name, shared, key
               in profiles.order_by("customer__display_name", "pk").values_list(
                   "pk", "revision", "details__display_name", "customer__display_name", "customer_id")]
    source = (f"{marker} 单号 {order.number} · 首次来源 #{first.pk} "
              f'{first.details["channel"]} · {first.details["source"]}')
    if first != latest:
        source += f' · 本次依据 {latest.details["channel"]} · {latest.details["source"]}'
    return {"visit_form": VisitForm(snapshot, targets, data, contacts), "visit_source": source,
            "visit_available": bool(targets)}


@transaction.atomic
def save_visit(request, order, ctx):
    _lock_customer_identity()
    current = get_object_or_404(TradeOrder.objects.select_for_update(), pk=order.pk, owner=request.user)
    if not _fresh_post_caps(request, "owner_tools")["customer_insights"]:
        raise PermissionDenied
    post = request.POST
    ctx["visit_status"] = 409
    if post.get("revision") != str(current.revision):
        ctx["visit_notice"] = "本单已更新，请刷新后重新核对客户与款式。"
        return
    ctx.update(visit_context(request.user, current, state(current), post))
    form = ctx.get("visit_form")
    if not form:
        return
    ctx["visit_status"] = 400
    if "visit_samples" in post and "visit_samples" not in form.fields:
        form.add_error(None, "没有可选的本次样品，请刷新后重新核对款式和寄样记录。")
        return
    allowed = {"csrfmiddlewaretoken", "revision", "visit", *form.fields}
    if (post.get("visit") != "save" or request.FILES or set(post) - allowed
            or any(len(v) > 1 and (k not in ("visit_styles", "visit_samples") or len(set(v)) != len(v))
                   for k, v in post.lists())):
        form.add_error(None, "提交内容重复或无效，请重新核对。")
        return
    if not form.is_valid():
        return
    data = form.cleaned_data
    pk, revision = data["visit_target"].split(":")
    profile = OwnerCustomerProfile.objects.select_for_update().filter(
        owner=request.user, pk=pk, revision=revision, archived=False, customer__merged_into__isnull=True).first()
    if not profile or post["visit_confirm"] != "yes":
        form.add_error(None, "请刷新后重新核对客户档案和联系意愿。")
        return
    if profile.communications.filter(happened_on__gt=data["happened_on"]).exists():
        form.add_error("happened_on", "档案已有更晚的沟通。请到客户档案核对当前计划，勿覆盖后续跟进。")
        return
    if not check_followup_date(profile, form):
        return
    styles = "、".join(f"{form.styles[k]}（款式 #{k}）" for k in data["visit_styles"])
    summary = f'{ctx["visit_source"]} · 意向款 {styles}'
    if data.get("visit_contact"):
        contact = next((c for c in profile.contacts if c["id"] == data["visit_contact"]), None)
        if not contact:
            form.add_error("visit_contact", "联系人已更新，请刷新后重新核对。")
            return
        # Keep this visit's attribution with its original date, independent of later edits.
        company = profile.details.get("display_name") or profile.customer.display_name
        summary += (f' · 登记时客户档案 {company} · 联系人 {contact["name"]}'
                    f'（{contact.get("title") or "未填职务"} · #{contact["id"]}）')
    if data.get("visit_samples"):
        labels = dict(form.fields["visit_samples"].choices)
        summary += " · 样品记录 " + "、".join(labels[k] for k in data["visit_samples"])
    summary += " · " + data["summary"]
    if len(summary) > form.fields["summary"].max_length:
        form.add_error("summary", "含来源、款式和样品的记录最多 2000 字，请精简内容或减少选择。")
        return
    profile.revision += 1
    profile.save()
    OwnerCustomerCommunication.objects.create(profile=profile, channel="meeting", summary=summary,
        happened_on=data["happened_on"], next_follow_up_on=data["next_follow_up_on"])
    messages.success(request, "会面和回访日期已保存到客户档案。")
    return redirect(reverse("enterprise-workbench-customer-detail", args=[profile.customer_id])
                    + "?tab=overview#followups")
