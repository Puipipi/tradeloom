"""One owner-only comparison against an immutable, current quote tier."""
from decimal import Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, localcontext

from django import forms
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render

from .models import BusinessQuoteRevision
from .owner_quotes import OwnerQuoteError, normalize_quote, quote_snapshot_digest


def amount(label):
    return forms.DecimalField(label=label, min_value=Decimal("0.00000001"), max_value=Decimal("1e12"),
                              max_digits=21, decimal_places=8)


class NegotiationForm(forms.Form):
    quantity = forms.ChoiceField(label="已保存数量档与单位成本")
    peer_kind = forms.ChoiceField(label="可比对客报价来源", required=False, choices=[
        ("", "同行对客报价"), ("peer", "同行对客报价"), ("factory", "工厂同口径成品对客报价")])
    confirmed = forms.ChoiceField(label="可比性与底线确认", choices=[
        ("", "请逐项核对"),
        ("yes", "已核对同款、规格、交付及税运口径，确认完整保本价为本次硬底线"),
    ])

    def __init__(self, snapshot, data=None):
        super().__init__(data)
        self.snapshot = snapshot
        self.tiers = {r["quantity"]: r for r in snapshot["calculation"]["tiers"]}
        unit, currency = snapshot["quote_unit"], snapshot["quote_currency"]
        self.fields["quantity"].choices = [("", "请选择数量档")] + [
            (qty, f'{qty} {unit} · {row["unit_cost"]} {currency}/{unit}') for qty, row in self.tiers.items()]
        self.groups = []
        for key, label in (("history", "历史成交价"), ("peer", "同行或工厂同口径对客价"),
                           ("retail", "客户零售价反推的采购区间"), ("break_even", "完整保本价")):
            prices = ({"retail_low": amount("采购单价下限"), "retail_high": amount("采购单价上限")}
                      if key == "retail" else {key: amount("单价")})
            fields = {**prices, key+"_source": forms.CharField(label="依据及适用日期", max_length=180),
                      key+"_quantity": amount("数量"), key+"_currency": forms.CharField(label="币种", max_length=3),
                      key+"_unit": forms.CharField(label="计量单位", max_length=80)}
            self.fields.update(fields)
            self.groups.append((label, [self[name] for name in fields]))

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        qty = data["quantity"]
        for key in ("history", "peer", "retail", "break_even"):
            for suffix, expected in (("quantity", Decimal(qty)), ("currency", self.snapshot["quote_currency"]),
                                     ("unit", self.snapshot["quote_unit"])):
                name = f"{key}_{suffix}"
                if data[name] != expected:
                    self.add_error(name, "须与所选报价档一致，不自动换算。")
        if data["retail_low"] > data["retail_high"]:
            self.add_error("retail_low", "反推下限不能高于上限。")
        if data["break_even"] < Decimal(self.tiers[qty]["unit_cost"]):
            self.add_error("break_even", "完整保本价低于本档已保存成本，请先核实成本依据。")
        return data


def compare(data, precision):
    """Keep only ticks inside both observed bounds and above or at break-even."""
    tick = Decimal(1).scaleb(-precision)
    low, high = sorted((data["history"], data["peer"]))
    floor = data["break_even"].quantize(tick, rounding=ROUND_CEILING)
    lower = max(low, data["retail_low"], floor).quantize(tick, rounding=ROUND_CEILING)
    first = min(high, data["retail_high"]).quantize(tick, rounding=ROUND_FLOOR)
    result = dict(low=low, high=high, floor=floor)
    if first >= lower:
        with localcontext() as ctx:
            ctx.prec = 50
            def margin(price):
                return ((price - data["break_even"]) * 100 / price).quantize(Decimal(".0001"), rounding=ROUND_FLOOR)
            result.update(first=first, lower=lower, room=first - lower,
                          first_margin=margin(first), lower_margin=margin(lower))
    return result


def available(revision, initial):
    snapshot = revision.snapshot
    if (revision.revision != revision.draft.latest_revision or not isinstance(snapshot, dict) or
            snapshot.get("schema") != "owner-quote.v1" or quote_snapshot_digest(snapshot) != revision.payload_digest):
        return False
    try:
        raw = initial(snapshot)
        tiers = snapshot["calculation"]["tiers"]
        if not 1 <= len(tiers) <= 5:
            return False
        for i, row in enumerate(tiers, 1):
            raw[f"cost_{i}"] = row["unit_cost"]
        checked = normalize_quote(raw, server_computed_costs=bool(snapshot.get("supplier_basis")))
        if any(snapshot[key] != value for key, value in checked.items()):
            return False
        if "supplier_basis" in snapshot and not supplier_matches(revision):
            return False
        return True
    except (OwnerQuoteError, AttributeError, KeyError, TypeError, ValueError, DecimalException, ValidationError):
        return False


def supplier_matches(revision):
    from .models import OwnerQuoteSourcing, OwnerSupplierReply
    from .owner_supplier_quotes import _tier_costs, _yard_budget
    from .supplier_checks import offer_block

    snapshot = revision.snapshot
    basis = snapshot["supplier_basis"]
    source = OwnerQuoteSourcing.objects.filter(owner=revision.owner, pk=basis["sourcing_id"]).first()
    tiers = snapshot["calculation"]["tiers"]
    if (not source or basis["type"] != "supplier_quote_basis.v1" or
            snapshot.get("origin") != {"type": "owner_supplier_sourcing.v1", "sourcing_id": str(source.pk),
                                       "source": basis.get("origin")} or
            basis["sourcing_digest"] != source.payload_digest or
            quote_snapshot_digest({"requirements": source.requirements, "origin": source.origin}) != source.payload_digest or
            basis["unit"] != snapshot["quote_unit"] or basis["currency"] != snapshot["quote_currency"] or
            len(basis["tiers"]) != len(tiers) or any(
                source.requirements[k] != snapshot[k] for k in ("quote_unit", "item_label", "customer_label"))):
        return False
    for saved, row in zip(basis["tiers"], tiers):
        reply = OwnerSupplierReply.objects.filter(owner=revision.owner, sourcing=source, pk=saved["reply_id"]).first()
        terms = saved["terms"]
        if (not reply or saved["reply_digest"] != reply.payload_digest or reply.terms != terms or
                quote_snapshot_digest({"sourcing_id": str(source.pk), "terms": terms}) != reply.payload_digest or
                terms["valid_until"] < snapshot["valid_until"] or offer_block(terms) or
                saved["quantity"] != row["quantity"] or row["quantity"] not in terms["applies_to"] or
                terms["specification"] != source.requirements["specification"] or
                terms["mode"] != source.requirements["mode"] or
                terms["currency"] != basis["currency"] or saved["unit_cost"] != row["unit_cost"]):
            return False
        factor = _yard_budget(saved.get("budget_yards_per_metre", ""))
        if "worksheet_yards_per_metre" in saved:
            if factor or saved["worksheet_yards_per_metre"] != "1.0936":
                return False
            factor = Decimal("1.0936")
        cost, budget = _tier_costs(source.requirements, terms, row["quantity"], factor)
        if factor and (budget is None or Decimal(saved["physical_unit_cost"]) != cost):
            return False
        if (budget if factor else cost) != Decimal(row["unit_cost"]):
            return False
    return True


def review(request, initial):
    if set(request.GET) != {"negotiation"} or len(request.GET.getlist("negotiation")) != 1:
        raise Http404
    try:
        revision = get_object_or_404(BusinessQuoteRevision.objects.select_related("draft"),
                                     pk=request.GET["negotiation"], owner=request.user, draft__owner=request.user)
    except ValidationError:
        raise Http404 from None
    snapshot = revision.snapshot
    template = "enterprise_portal/owner_quote_negotiation.html"
    from .owner_quote_views import _trade_copy_issue
    original = revision.draft.revisions.filter(owner=request.user, revision=1).first()
    if not original or not available(revision, initial) or _trade_copy_issue(request.user, revision, [original]):
        return render(request, template, {"unavailable": True, "revision": revision}, status=409)
    from .owner_quote_rounds import record
    if request.method == "POST" and request.POST.get("action") == "negotiation_round":
        return record(request, revision, initial)
    form = NegotiationForm(snapshot, request.POST if request.method == "POST" else None)
    result = None
    if form.is_bound:
        allowed = {"action", "revision_id", "csrfmiddlewaretoken", *form.fields}
        if (request.POST.get("action") != "negotiation" or request.POST.get("revision_id") != str(revision.pk)
                or set(request.POST) - allowed or any(len(values) != 1 for _, values in request.POST.lists())):
            return HttpResponseBadRequest("试算表单或版本有误，请重新打开。")
        if form.is_valid():
            result = compare(form.cleaned_data, snapshot["calculation"]["precision"])
    return page(request, revision, form, result)


def page(request, revision, form, result, decision=None, token=None, status=200):
    from .owner_quote_rounds import RoundForm, token_for
    selected = None
    if result:
        selected = form.tiers[form.cleaned_data["quantity"]]
        if decision is None:
            decision = RoundForm()
            token = token_for(revision, form)
    return render(request, "enterprise_portal/owner_quote_negotiation.html", {
        "revision": revision, "form": form, "result": result, "selected": selected,
        "decision": decision, "round_token": token,
    }, status=status)
