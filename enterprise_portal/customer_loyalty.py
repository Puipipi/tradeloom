"""Customer-specific internal reviews. Never create contacts or change order decisions."""
from datetime import timedelta
from uuid import uuid4

from django import forms
from django.core import signing
from django.core.paginator import Paginator
from django.utils import timezone

from workbench.customers.service import CustomerError
from workbench.models import OwnerSku
from .customer_outreach import paused, pending_stops, waiting_until
from .models import OwnerCustomerCommunication

OPERATIONS = {"save_care", "finish_care", "cancel_care"}
TYPES = {"visit": "周期回访", "preview": "新品预推"}
CHANNELS = dict(OwnerCustomerCommunication._meta.get_field("channel").choices)
SALT = "owner-customer-care-v1"


class CareForm(forms.Form):
    kind = forms.ChoiceField(label="计划类型", choices=TYPES.items())
    sku = forms.CharField(label="新品预推必填本人在用 SKU，回访留空", required=False, max_length=120)
    due = forms.DateField(label="复核日", initial=timezone.localdate, widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date"}))
    interval = forms.IntegerField(label="回访周期（天），新品预推留空", min_value=1, max_value=3650, required=False)
    channel = forms.ChoiceField(label="拟用方式", choices=CHANNELS.items())
    note = forms.CharField(label="复核重点（仅本人）", max_length=180)

    def clean(self):
        data = super().clean()
        if data.get("due") and not timezone.localdate() <= data["due"] <= timezone.localdate() + timedelta(days=3650):
            self.add_error("due", "请选择今天起十年内的复核日期。")
        if data.get("kind") == "visit":
            if data.get("sku") or not data.get("interval"):
                raise forms.ValidationError("回访需填写周期，商品编码请留空。")
        elif not data.get("sku") or data.get("interval"):
            raise forms.ValidationError("新品预推只安排一次，请填写商品编码并留空周期。")
        return data


def _stamp(sku):
    return [str(sku.pk), sku.sku, sku.updated_at.isoformat()]


def _ticket(profile, key):
    return signing.dumps([profile.owner_id, profile.customer_id, profile.pk, profile.revision, key], salt=SALT)


def context(profile, blocked):
    if not profile:
        return {}
    data = profile.details.get("loyalty", {})
    rows = sorted(data.get("plans", []), key=lambda p: p["due"])
    codes = [p["sku"] for p in rows if p["sku"]]
    current = {s.sku: _stamp(s) for s in OwnerSku.objects.filter(owner_id=profile.owner_id, active=True, sku__in=codes)}
    today = timezone.localdate().isoformat()
    result = []
    for plan in rows:
        stale = bool(plan["sku"] and plan["stamp"] != current.get(plan["sku"]))
        result.append(dict(plan, label=TYPES[plan["kind"]], via=CHANNELS[plan["channel"]], stale=stale,
                           due_now=plan["due"] <= today, ticket=_ticket(profile, plan["id"]),
                           form=CareForm(initial=plan, auto_id="care_" + plan["id"] + "_%s") if not blocked else None))
    return {"plans": result, "history": data.get("history", []), "blocked": blocked,
            "ticket": _ticket(profile, ""), "form": CareForm(auto_id="care_%s")}


def agenda(profiles, blocked, number):
    """One entry per current customer on the unfiltered owner directory."""
    today = timezone.localdate().isoformat()
    rows = profiles.filter(customer__merged_into__isnull=True, details__loyalty__next__lte=today).exclude(
        blocked).order_by("details__loyalty__next", "customer_id").values_list(
            "customer_id", "details__display_name", "customer__display_name", "details__loyalty__next")
    return Paginator(rows, 12).get_page(number)


def change(profile, operation, post, form):
    """Under the same identity, canonical customer and profile locks as the CRM editor."""
    try:
        actor, customer, profile_id, revision, key = signing.loads(post.get("care_ticket", ""), salt=SALT, max_age=86400)
    except signing.BadSignature:
        raise CustomerError("care_stale", 409)
    if (actor, customer, profile_id, revision) != (profile.owner_id, profile.customer_id, profile.pk, profile.revision):
        raise CustomerError("care_stale", 409)
    data = profile.details.setdefault("loyalty", {"plans": [], "history": []})
    plans = data["plans"]
    old = next((p for p in plans if p["id"] == key), None)
    if not old and (key or operation != "save_care"):
        raise CustomerError("care_stale", 409)
    if operation != "cancel_care" and (paused(profile) or pending_stops(profile.owner, profile.customer_id, profile)
                                      or waiting_until(profile)):
        raise CustomerError("care_paused", 409)
    today = timezone.localdate()
    gap = profile.details.get("contact_gap") or 0
    replacement = None
    if operation == "save_care":
        new = dict(form.cleaned_data)
        if old and (old["kind"], old["sku"]) != (new["kind"], new["sku"]):
            raise CustomerError("care_identity", 400)
        if any(p["id"] != key and p["sku"] == new["sku"] for p in plans):
            raise CustomerError("care_duplicate", 409)
        if not old and len(plans) >= 12:
            raise CustomerError("care_limit", 400)
        if new["interval"] and new["interval"] < gap:
            raise CustomerError("care_interval", 400)
        stamp = None
        if new["sku"]:
            sku = OwnerSku.objects.select_for_update().filter(owner=profile.owner, active=True, sku=new["sku"]).first()
            if not sku or (old and old["stamp"] != _stamp(sku)):
                raise CustomerError("care_sku", 409)
            stamp = _stamp(sku)
        replacement = dict(new, id=key or uuid4().hex, stamp=stamp, due=new["due"].isoformat())
    elif operation == "finish_care":
        if old["due"] > today.isoformat():
            raise CustomerError("care_early", 400)
        if old["sku"]:
            sku = OwnerSku.objects.select_for_update().filter(owner=profile.owner, active=True, sku=old["sku"]).first()
            if not sku or old["stamp"] != _stamp(sku):
                raise CustomerError("care_sku", 409)
        else:
            next_day = today + timedelta(days=max(gap, old["interval"]))
            replacement = dict(old, due=next_day.isoformat())
    if old:
        plans.remove(old)
        event = {"finish_care": "已完成复核", "save_care": "已调整", "cancel_care": "已取消"}[operation]
        data["history"].insert(0, dict(old, label=TYPES[old["kind"]], via=CHANNELS[old["channel"]],
                                       event=event, day=today.isoformat()))
        del data["history"][100:]
    if replacement:
        plans.append(replacement)
    if plans:
        data["next"] = min(p["due"] for p in plans)
    else:
        data.pop("next", None)
