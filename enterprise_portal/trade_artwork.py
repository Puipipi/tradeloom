"""Owner-only reference checks. A sealed sample alone grants no repeat-use permission."""
from datetime import datetime

from django import forms
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .customer_operations import _fresh_post_caps, _lock_customer_identity
from .customer_outreach import paused, pending_stops
from .models import OwnerCustomerProfile, TradeOrder, TradeStep
from .trade_forms import date
from .save_confirmation import confirmed_redirect, consume_confirmation


def _links(order_id):
    return (TradeStep.objects.filter(order_id=order_id, kind="lead", details__buyer_record__isnull=False)
            .exclude(details__buyer_record="").order_by("-pk"))


def _scope(owner, order, lock=False):
    link = _links(order.pk).first()
    if not link:
        return None, None
    profiles = OwnerCustomerProfile.objects.filter(owner=owner, customer_id=link.details["buyer_record"],
                                                    customer__merged_into__isnull=True)
    if lock:
        profiles = profiles.select_for_update(of=("self",))
    profile = profiles.first()
    if not profile or paused(profile) or pending_stops(owner, profile.customer_id, profile):
        return link, None
    return link, profile


def packing_candidates(rows, owner, order):
    """Keep unlinked text suggestions separate from identified or protected styles."""
    link, profile = _scope(owner, order)
    bindings = _links(OuterRef("order_id"))
    rows = rows.alias(buyer=Subquery(bindings.values("details__buyer_record")[:1]))
    if not link:
        return rows.filter(buyer__isnull=True)
    if not profile:
        return rows.none()
    protected = {r["item"] for r in profile.details.get("print_references", [])}
    return (rows.filter(buyer=profile.customer_id, pk__gt=Subquery(bindings.values("pk")[:1]))
            .exclude(details__item__in=protected))


def _code(label):
    return forms.RegexField(label=label, regex=r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z", max_length=64,
        error_messages={"invalid": "只填编号，可用英文字母、数字、短横线和下划线。"})


class PrintApproval(forms.Form):
    seal = forms.ChoiceField(label="已确认封样的款式")
    artwork_code = _code("客户图稿版号")
    print_code = _code("包装印版或菲林版号")
    permission_code = _code("客户授权凭据编号")
    valid_until = date("核对许可有效至")

    def clean_valid_until(self):
        day = self.cleaned_data["valid_until"]
        if day < timezone.localdate():
            raise forms.ValidationError("许可已过期。")
        return day


def _eligible(design, proof, link):
    return (design and proof and link and link.pk < design.pk < proof.pk and
            proof.details.get("design_id") == design.pk and proof.details.get("decision") == "确认封样"
            and all(str(value or "").strip() for value in (design.details.get("print_note"),
                    proof.details.get("location"), proof.details.get("checkpoint"), proof.details.get("evidence"))))


def _current(order, profile, row):
    if not row or row.get("withdrawn") or not all(isinstance(row.get(k), str) for k in ("source", "valid_until")):
        return False
    # An incomplete latest registration cannot authorize lookup of this or a previous version.
    try:
        for key in ("artwork_code", "print_code", "permission_code"):
            value = row.get(key)
            if not isinstance(value, str) or PrintApproval.base_fields[key].clean(value) != value:
                return False
        until = PrintApproval.base_fields["valid_until"].clean(row.get("valid_until"))
        source_id = forms.UUIDField().clean(row.get("source"))
    except forms.ValidationError:
        return False
    if until.isoformat() != row.get("valid_until") or until < max(timezone.localdate(), order.due):
        return False
    source = TradeOrder.objects.select_for_update().filter(
        pk=source_id, owner_id=profile.owner_id, market=order.market).first()
    if not source:
        return False
    link = _links(source.pk).first()
    steps = source.steps.filter(details__item=row["item"]).order_by("-pk")
    proof = steps.filter(kind="proof").first()
    return (link and link.pk == row.get("link") and link.details["buyer_record"] == profile.customer_id
            and proof and proof.pk == row.get("proof") and _eligible(steps.filter(kind="design").first(), proof, link))


@transaction.atomic
def panel(request, order, snapshot, context, action):
    post = request.POST if action else None
    snapshot_revision = order.revision
    if post is not None:
        _lock_customer_identity()
        if not _fresh_post_caps(request, "owner_tools")["customer_insights"]:
            raise PermissionDenied
        order = get_object_or_404(TradeOrder.objects.select_for_update(), owner=request.user, pk=order.pk)
    link, profile = _scope(request.user, order, lock=post is not None)
    scope = f"{profile.pk}:{profile.revision}" if profile else ""
    if post is not None and (not scope or post.get("print_scope") != scope or
            order.revision != snapshot_revision or post.get("revision") != str(order.revision)):
        return HttpResponse("客户、单据或许可已变化。请返回刷新并重新核对。", status=409)
    context["print_scope"] = scope
    if not profile:
        return
    context["print_customer_suffix"] = profile.customer_id[-8:]
    context["print_saved"] = (consume_confirmation(request, key="print_reference")
                              and request.GET.get("save_revision") == str(profile.revision))
    records = profile.details.get("print_references", [])
    latest_by_item = {row["item"]: row for row in records if row["market"] == order.market}
    proofs, needs_reseal = {}, set()
    for item, proof in snapshot["proofs"].items():
        if not _eligible(snapshot["items"].get(item), proof, link):
            continue
        last = latest_by_item.get(item)
        if last and last.get("withdrawn"):
            # A higher proof ID on another order can still predate withdrawal.
            # Legacy withdrawals have no timestamp. The profile save is a conservative upper bound.
            stamp = last.get("withdrawn_at")
            cutoff = datetime.fromisoformat(stamp) if stamp else profile.updated_at
            if proof.created <= cutoff:
                needs_reseal.add(str(proof.pk))
                continue
        proofs[str(proof.pk)] = proof
    registering = action == "print_register"
    if proofs or registering:
        form = context["print_form"] = PrintApproval(post if registering else None, auto_id="print_%s")
        form.fields["seal"].choices = [("", "选择已核对的款式")] + [
            (key, f'{p.details["item"]} · 封样记录 #{key}') for key, p in proofs.items()]
        if registering and post.get("seal") in needs_reseal:
            form.fields["seal"].error_messages["invalid_choice"] = "该款许可已撤回，请在撤回后重新确认封样再登记。"
    if post is None:
        return
    names = set(PrintApproval.base_fields) if registering else {"ref_sku"}
    if (request.FILES or post.get("confirm") != "on" or any(len(v) != 1 for _, v in post.lists())
            or set(post) - {"csrfmiddlewaretoken", "action", "revision", "confirm", "print_scope"} != names):
        return HttpResponseBadRequest("请在原页面核对客户及许可后重新提交。")
    if registering:
        if not form.is_valid():
            return
        proof = proofs[form.cleaned_data["seal"]]
        item = proof.details["item"]
    else:
        item = post["ref_sku"].strip()
    latest = latest_by_item.get(item)
    if action == "print_lookup":
        if _current(order, profile, latest):
            context["print_result"] = {k: latest[k] for k in ("item", "artwork_code", "print_code", "proof", "valid_until")}
            # The permission belongs to the registered reference. Only this order's
            # own proof for the current design can describe its sample decision.
            design = snapshot["items"].get(item)
            proof = snapshot["proofs"].get(item)
            context["print_sample"] = "当前款式尚未确认" if design else "本单尚未登记此款"
            if design and design.pk <= link.pk:
                context["print_sample"] = "款式早于本次客户关联，请核实客户后重新登记款式并确认封样"
            elif design and proof and design.pk < proof.pk and proof.details.get("design_id") == design.pk:
                context["print_sample"] = proof.details["decision"]
        elif latest and latest.get("withdrawn"):
            context["print_notice"] = "该款核对许可已撤回。再次登记须使用撤回后重新确认的封样。"
        else:
            context["print_notice"] = "没有可核对的有效版本。请核实客户、市场、款号、封样及本单交期内的许可。"
        return
    if registering:
        values = form.cleaned_data
        if latest and (proof.pk < latest["proof"] or proof.pk == latest["proof"] and
                any(latest.get(k) != values[k] for k in ("artwork_code", "print_code"))):
            form.add_error("seal", "更换图稿或印版须先取得新的封样确认。")
            return
        event = dict(item=item, proof=proof.pk, source=str(order.pk), link=link.pk,
                     artwork_code=values["artwork_code"], print_code=values["print_code"],
                     permission_code=values["permission_code"], valid_until=values["valid_until"].isoformat())
    elif action == "print_withdraw" and latest and not latest.get("withdrawn"):
        event = dict(item=item, proof=latest["proof"], withdrawn=True, withdrawn_at=timezone.now().isoformat())
    else:
        return HttpResponse("该款没有可撤回的许可。", status=409)
    event["market"] = order.market
    if event == latest:
        return HttpResponse("本版已经登记。", status=409)
    profile.details.setdefault("print_references", []).append(event)
    profile.revision += 1
    profile.save(update_fields=["details", "revision", "updated_at"])
    url = f"{request.path}?order={order.pk}&tab=design&print_saved=1&save_revision={profile.revision}#artwork"
    return confirmed_redirect(request, url, key="print_reference")
