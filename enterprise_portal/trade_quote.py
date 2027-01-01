"""Human-confirmed handoff of one immutable quotation tier into an internal order."""
from decimal import Decimal, localcontext
from uuid import UUID

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import BusinessQuoteDraft, BusinessQuoteRevision, TradeOrder
from .owner_quotes import quote_date_status, quote_snapshot_digest
from .supplier_checks import offer_block
from .trade_logic import require


def has_handoff_values(quote, *, linked_tier=None):
    """Do not offer a customer copy or a conversion with missing saved amounts."""
    if not all(isinstance(quote.get(key), str) and quote[key].strip()
               for key in ("quote_currency", "quote_unit")):
        return False
    tiers = quote.get("calculation", {}).get("tiers")
    if not isinstance(tiers, list):
        return False
    if linked_tier is not None:
        # A historical order uses only its own tier. Keep a sound sibling readable.
        tiers = tiers[linked_tier - 1:linked_tier]
    return bool(tiers) and all(
        isinstance(row, dict) and all(isinstance(row.get(key), str) and row[key].strip()
                                      for key in ("quantity", "unit_price", "tier_total"))
        for row in tiers
    )


def quote_data(revision, tier_number, *, linked=False):
    quote = revision.snapshot
    if (quote_snapshot_digest(quote) != revision.payload_digest or
            not has_handoff_values(quote, linked_tier=tier_number if linked else None)):
        raise Http404
    tiers = quote["calculation"]["tiers"]
    if not tier_number or not 1 <= tier_number <= len(tiers):
        raise Http404
    tier = tiers[tier_number - 1]
    supplier = quote.get("supplier_basis", {}).get("tiers", [])
    if supplier and len(supplier) != len(tiers):
        raise Http404
    reply = supplier[tier_number - 1] if supplier else {}
    if reply and reply["quantity"] != tier["quantity"]:
        raise Http404
    return dict(revision=revision, tier_number=tier_number, quote=quote, tier=tier,
                reply=reply, terms=reply.get("terms", {}))


def selection(request, *, lock=False):
    if any(len(request.GET.getlist(key)) != 1 for key in ("quote", "version", "tier")):
        raise Http404
    # int() also accepts signs, whitespace and underscores in a numeric selector.
    if any(not request.GET[key].isascii() or not request.GET[key].isdecimal() for key in ("version", "tier")):
        raise Http404
    try:
        ref = UUID(request.GET["quote"])
        version = int(request.GET["version"])
        tier = int(request.GET["tier"])
    except (ValueError, KeyError):
        raise Http404
    drafts = BusinessQuoteDraft.objects.filter(owner=request.user)
    draft = get_object_or_404(drafts.select_for_update() if lock else drafts, pk=ref)
    if version != draft.latest_revision:
        raise Http404
    revision = get_object_or_404(BusinessQuoteRevision, owner=request.user, draft=draft, revision=version)
    if quote_date_status(revision.snapshot, timezone.localdate()) not in ("current", "expired"):
        raise Http404
    return quote_data(revision, tier)


def check_selection(source, due):
    require(quote_date_status(source["quote"], timezone.localdate()) == "current",
            "报价已过期，请重新核价。")
    reason = offer_block(source["terms"], due)
    require(not reason, reason)


def converted_orders(user, source):
    quote = source["quote"]
    matches = list(TradeOrder.objects.filter(
        owner=user, quote_revision=source["revision"], quote_tier=source["tier_number"],
        customer=quote["customer_label"], currency=quote["quote_currency"],
    ).order_by("number").values("pk", "number"))
    # The checkbox acknowledges exactly the links shown, even with two open repeat forms.
    return {"orders": matches, "decision": ",".join(str(row["pk"]) for row in matches)}


def check_conversion(request, source, number):
    # Called after selection(lock=True) so a concurrent conversion is visible here.
    previous = converted_orders(request.user, source)
    if any(row["number"] == number for row in previous["orders"]):
        raise ValidationError({"number": "单号已使用，请打开原单或换一个新编号。"})
    expected = [previous["decision"]] if previous["orders"] else []
    if request.POST.getlist("confirm_separate") != expected:
        raise ValidationError("请核对本档已有单据。确需另建一单时，请勾选确认。")


def linked_source(order):
    if not order.quote_revision_id:
        return None
    # A production order remains usable even if its historical pricing source
    # cannot be verified. Never silently substitute a newer quotation.
    revision = BusinessQuoteRevision.objects.filter(pk=order.quote_revision_id,
        owner_id=order.owner_id, draft__owner_id=order.owner_id).first()
    if revision is None:
        return None
    try:
        source = quote_data(revision, order.quote_tier, linked=True)
    except Http404:
        return None
    if (source["quote"]["quote_currency"] != order.currency or
            source["quote"]["customer_label"] != order.customer):
        return None
    return source


def defaults(source, tab, snapshot):
    """Only propose exact values. Never treat a length as a count, or FX as 1."""
    q, tier, terms = source["quote"], source["tier"], source["terms"]
    qty = Decimal(tier["quantity"])
    per_piece = q["quote_unit"] in ("pc", "件")
    if tab == "design" and not snapshot["items"]:
        initial = dict(name=q["item_label"][:180], spec=terms.get("specification", ""))
        if per_piece and qty == int(qty):
            initial["qty"] = int(qty)
        return initial
    changed_qty = (per_piece and snapshot["items"] and
                   sum(int(r.details["qty"]) for r in snapshot["items"].values()) != qty)
    if tab == "contract" and not snapshot["contract"]:
        rev = source["revision"]
        ref = f"{rev.draft_id} · 版本 {rev.revision} · 第 {source['tier_number']} 档"
        if changed_qty:
            return dict(quote=ref)
        amount = tier["tier_total"]
        return dict(quote=ref, amount=amount.rstrip("0").rstrip(".") if "." in amount else amount)
    if (tab == "material" and terms and len(snapshot["items"]) == 1
            and not snapshot["materials"] and not snapshot["firm_costs"]):
        item, row = next(iter(snapshot["items"].items()))
        from .supplier_conversion import scales
        from .owner_quotes import OwnerQuoteError
        with localcontext() as context:
            context.prec = 90
            try:
                requested, supplied = scales(q["quote_unit"], terms["unit"], {
                    "item_label": q["item_label"], "specification": terms["specification"]}, terms)
            except OwnerQuoteError:
                return {}
        initial = dict(item=item, name=terms["specification"][:180], vendor=terms["supplier"],
                       unit={"m": "米", "yd": "码", "pc": "件", "kg": "公斤"}[terms["unit"]])
        if changed_qty:
            return initial
        if terms["currency"] == "CNY":
            initial["unit_price"] = terms["unit_price"]
            tax = "含税" if terms["tax_basis"] == "included" else "未含税，税率 " + terms["tax_rate"]
            initial["tax"] = f"{tax}，本档运费 {terms['freight']} 元"
        with localcontext() as context:
            context.prec = 90
            demand = qty * requested
            divisor = Decimal(row.details["qty"]) * supplied
            usage = (demand / divisor).normalize()
            if usage.as_tuple().exponent >= -6 and usage * divisor == demand and 0 < usage <= 999999999:
                initial["usage"] = format(usage, "f")
        return initial
    return {}
