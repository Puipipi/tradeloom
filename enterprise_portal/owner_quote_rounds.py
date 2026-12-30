"""Explicit append of one selected negotiation tier to the owner's immutable quote history."""
from copy import deepcopy
from decimal import Decimal, ROUND_FLOOR, localcontext
import secrets

from django import forms
from django.core import signing
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from .models import BusinessQuoteDraft, BusinessQuoteRevision
from .owner_quotes import OwnerQuoteError, normalize_quote, quote_snapshot_digest

SALT = "owner.negotiation.v1"


class RoundForm(forms.Form):
    round_date = forms.DateField(label="本轮日期", widget=forms.DateInput(attrs={"type": "date"}),
                                 initial=timezone.localdate)
    buyer_price = forms.DecimalField(label="客户还价（没有则留空）", required=False, max_digits=21, decimal_places=8,
                                     min_value=Decimal(".00000001"), max_value=Decimal("1e12"))
    round_price = forms.DecimalField(label="我方本轮报价单价", max_digits=21, decimal_places=6,
                                     min_value=Decimal(".000001"), max_value=Decimal("1e12"))
    round_reason = forms.CharField(label="内部记录 · 本轮依据、沟通情况和决定", max_length=500, widget=forms.Textarea)
    round_confirmed = forms.ChoiceField(label="核实本轮", choices=[
        ("", "待核实"), ("yes", "已核实本轮单价与上述试算依据，其他报价条件和档位不变，追加一版")])

    def clean_round_date(self):
        value = self.cleaned_data["round_date"]
        if value > timezone.localdate():
            raise forms.ValidationError("本轮日期不能晚于今天。")
        return value


def token_for(revision, form):
    return signing.dumps(dict(owner=str(revision.owner_id), revision=str(revision.pk), digest=revision.payload_digest,
                              evidence={k: str(v) for k, v in form.cleaned_data.items()}), salt=SALT)


def _update_tier(snapshot, initial, quantity, price):
    # Preserve the original cost string, including supplier precision. Only change a reproducible target margin.
    raw = initial(snapshot)
    tiers = snapshot["calculation"]["tiers"]
    for i, tier in enumerate(tiers, 1):
        raw[f"cost_{i}"] = tier["unit_cost"]
    supplier = bool(snapshot.get("supplier_basis"))
    checked = normalize_quote(raw, server_computed_costs=supplier)
    if checked["calculation"] != snapshot["calculation"]:
        raise OwnerQuoteError("原始档位与核价结果不一致，请先核对当前报价。", status=409)
    index = next(i for i, row in enumerate(tiers) if row["quantity"] == quantity)
    old = tiers[index]
    if price != Decimal(old["unit_price"]):
        with localcontext() as ctx:
            ctx.prec = 70
            margin = ((price - Decimal(old["unit_cost"])) * 100 / price).quantize(Decimal("1e-8"), rounding=ROUND_FLOOR)
        raw[f"margin_{index+1}"] = format(margin, "f")
        revised = normalize_quote(raw, server_computed_costs=supplier)["calculation"]["tiers"][index]
        if Decimal(revised["unit_price"]) != price:
            raise OwnerQuoteError("按现有毛利率精度不能准确生成该单价，请更换单价后核对。")
        tiers[index] = revised
    return old["unit_price"], tiers[index]["unit_price"]


@transaction.atomic
def _append(owner, revision, initial, evidence, result, values):
    from .owner_quote_negotiation import available
    from .owner_quote_views import _trade_copy_issue

    draft = BusinessQuoteDraft.objects.select_for_update().get(pk=revision.draft_id, owner=owner)
    current = draft.revisions.filter(owner=owner, revision=draft.latest_revision).first()
    if (not current or current.pk != revision.pk or current.payload_digest != revision.payload_digest or
            not available(current, initial)):
        raise OwnerQuoteError("报价已变更，请在最新版本重新核对。", status=409)
    original = draft.revisions.filter(owner=owner, revision=1).first()
    if not original or _trade_copy_issue(owner, current, [original]):
        raise OwnerQuoteError("原测算来源待核实，请先返回当前报价复核。", status=409)
    snapshot = deepcopy(current.snapshot)
    quantity = evidence["quantity"]
    price = values["round_price"]
    if price < result["floor"]:
        raise OwnerQuoteError("本轮我方报价低于已确认保本硬底线。客户还价请单独填写。")
    if price != price.quantize(Decimal(1).scaleb(-snapshot["calculation"]["precision"])):
        raise OwnerQuoteError("请按当前版本的小数位数填写本轮报价。")
    old, new = _update_tier(snapshot, initial, quantity, price)
    comparison = ("没有共同参考区间" if "first" not in result else
                  "共同参考区间内" if result["lower"] <= price <= result["first"] else "共同参考区间外")
    snapshot["negotiation"] = dict(
        parent=current.revision, prior_digest=current.payload_digest, quantity=quantity, previous_price=old,
        price=new, difference=format(Decimal(new)-Decimal(old), "f"), comparison=comparison,
        buyer_price=format(values["buyer_price"], "f") if values["buyer_price"] is not None else "",
        reason=values["round_reason"], date=values["round_date"].isoformat(),
        evidence={k: str(v) for k, v in evidence.items()}, reference={k: str(v) for k, v in result.items()})
    draft.latest_revision += 1
    row = BusinessQuoteRevision.objects.create(draft=draft, owner=owner, revision=draft.latest_revision,
        snapshot=snapshot, request_key=secrets.token_hex(16), payload_digest=quote_snapshot_digest(snapshot))
    draft.save(update_fields=["latest_revision", "updated_at"])
    return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision={row.revision}")


def record(request, revision, initial):
    from .owner_quote_negotiation import NegotiationForm, compare, page

    fields = {"action", "revision_id", "round_token", "csrfmiddlewaretoken", *RoundForm.base_fields}
    if (set(request.POST) - fields or any(len(values) != 1 for _, values in request.POST.lists())
            or request.POST.get("revision_id") != str(revision.pk)):
        return HttpResponseBadRequest("议价版本或字段有误。")
    token = request.POST.get("round_token", "")
    try:
        if len(token) > 24000:
            raise signing.BadSignature
        payload = signing.loads(token, salt=SALT, max_age=1800)
    except signing.BadSignature:
        return HttpResponseBadRequest("试算已失效，请重新试算后核实。")
    if (payload["owner"], payload["revision"], payload["digest"]) != (
            str(request.user.pk), str(revision.pk), revision.payload_digest):
        return HttpResponseBadRequest("请使用当前版本的试算。")
    form = NegotiationForm(revision.snapshot, payload["evidence"])
    if not form.is_valid():
        return HttpResponseBadRequest("请重新核对可比依据。")
    result = compare(form.cleaned_data, revision.snapshot["calculation"]["precision"])
    decision = RoundForm(request.POST)
    status = 400
    if decision.is_valid():
        try:
            return _append(request.user, revision, initial, form.cleaned_data, result, decision.cleaned_data)
        except OwnerQuoteError as exc:
            decision.add_error(None, str(exc))
            status = exc.status
    return page(request, revision, form, result, decision, token, status)
