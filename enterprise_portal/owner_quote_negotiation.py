"""One owner-only comparison against an immutable, current quote tier."""
import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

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
        for key, label in (("history", "历史成交价"), ("peer", "同行对客报价"),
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
        result.update(first=first, lower=lower, room=first - lower)
    return result


def available(revision, initial):
    snapshot = revision.snapshot
    if (revision.revision != revision.draft.latest_revision or not isinstance(snapshot, dict) or
            snapshot.get("schema") != "owner-quote.v1" or quote_snapshot_digest(snapshot) != revision.payload_digest):
        return False
    # Validate the saved basis with the quote engine. Do not use its margin-derived selling price as evidence.
    try:
        checked = normalize_quote(initial(snapshot), server_computed_costs=bool(snapshot.get("supplier_basis")))
        calc = snapshot["calculation"]
        tiers = [(row["quantity"], row["unit_cost"]) for row in calc["tiers"]]
        if checked["calculation"]["precision"] != calc["precision"]:
            return False
        rebuilt = [(row["quantity"], row["unit_cost"]) for row in checked["calculation"]["tiers"]]
        if tiers == rebuilt:
            return True
        # The supplier edit form strips fractional zero padding. Compare only the same saved basis.
        basis = snapshot.get("supplier_basis")
        if (not isinstance(basis, dict) or basis.get("type") != "supplier_quote_basis.v1" or
                basis["unit"] != checked["quote_unit"] or basis["currency"] != checked["quote_currency"] or
                any(checked[key] != snapshot[key] for key in (
                    "quote_unit", "quote_currency", "basis_currency", "basis_evidence", "basis_date", "basis_valid_until")) or
                tiers != [(row["quantity"], row["unit_cost"]) for row in basis["tiers"]]):
            return False
        return len(tiers) == len(rebuilt) and all(
            qty == new_qty and re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,28})?", cost)
            and Decimal(cost) == Decimal(new_cost)
            for (qty, cost), (new_qty, new_cost) in zip(tiers, rebuilt)
        )
    except (OwnerQuoteError, AttributeError, KeyError, TypeError):
        return False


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
    if not available(revision, initial):
        return render(request, template, {"unavailable": True, "revision": revision}, status=409)
    form = NegotiationForm(snapshot, request.POST if request.method == "POST" else None)
    result = None
    if form.is_bound:
        allowed = {"action", "revision_id", "csrfmiddlewaretoken", *form.fields}
        if (request.POST.get("action") != "negotiation" or request.POST.get("revision_id") != str(revision.pk)
                or set(request.POST) - allowed or any(len(values) != 1 for _, values in request.POST.lists())):
            return HttpResponseBadRequest("试算表单或版本有误，请重新打开。")
        if form.is_valid():
            result = compare(form.cleaned_data, snapshot["calculation"]["precision"])
    return render(request, template, {"revision": revision, "form": form, "result": result})
