"""Read-only comparison of the latest style per order and reconciled sales evidence."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from itertools import groupby
from json import dumps
from statistics import median, quantiles

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator

from .models import TradeStep
from .trade_attributes import attribute_fields
from .trade_buyer import current_shipping_documents
from .trade_dispatch import invoice_data
from .trade_units import in_metres


class Filters(forms.Form):
    keyword = forms.CharField(label="款号、客户货号或品名", max_length=120, required=False)
    region = forms.CharField(label="订单市场", max_length=80, required=False)
    color = forms.CharField(label="色号或颜色样板", max_length=180, required=False)
    trend = forms.ChoiceField(label="按年度与市场看成交分布", required=False, choices=[
        ("", "暂不汇总"), ("all", "全部款式"), ("item", "款号"), ("color","颜色"), ("motif","图案"),
        ("fabric","底布"), ("fabric_color", "底布与颜色"), ("theme","主题")])
    sold = forms.BooleanField(label="只看已核对发票的款式", required=False)

    def __init__(self, params):
        super().__init__(params)
        self.fields.update(attribute_fields())
        for name in ("fabric","theme","roll_unit"):
            self.fields[name].choices = [("", "不限")] + list(self.fields[name].choices)[1:]

    def clean(self):
        data = super().clean()
        if bool(data.get("roll_size")) != bool(data.get("roll_unit")):
            raise ValidationError("按卷长筛选时请同时选择米或码。")
        if data.get("roll_size"):
            data["metres"] = in_metres(data["roll_size"], data["roll_unit"])
        return data


def matches(d, filters):
    if any(filters[k] and d.get(k) != filters[k] for k in ("fabric","theme","motif","color")):
        return False
    for field, key in (("width_mm","width_mm"),("length_metres","metres")):
        if filters.get(key) and (not d.get(field) or Decimal(d[field]) != filters[key]):
            return False
    if not set(filters["finishes"]).issubset(d.get("finishes") or []):
        return False
    return any(filters["keyword"].casefold() in (d.get(k) or "").casefold()
               for k in ("item","customer_part","name"))


def order_lines(rows, filters, links=None):
    missing_item = False
    groups = defaultdict(list)
    designs, estimates = {}, {}
    for step in rows:
        if step.kind in ("lead", "invoice_info", "booking_info", "contract"):
            if links is not None and step.kind == "lead" and not groups["contract"]:
                # The same pre-contract link history as the channel report. Blank keeps the link.
                record = step.details.get("buyer_record")
                if record == "unlink":
                    links.pop(step.order_id, None)
                elif isinstance(record, str) and record:
                    links[step.order_id] = record
            groups[step.kind].append(step)
            continue
        d = step.details
        key = d.get("item")
        if not key:
            if step.kind == "design":
                missing_item = True
            continue
        if step.kind in ("design", "offer", "labor"):
            estimates.pop(key, None)
        if step.kind == "design":
            designs[key] = step
        elif step.kind == "cost" and d["source"] == "供应商实报":
            estimates[key] = d
    current_shipping_documents(groups)
    invoice = {}
    if not missing_item and groups["contract"] and groups["invoice_info"]:
        try:
            data = invoice_data(dict(groups=groups, items=designs, contract=groups["contract"][-1].details))
            date.fromisoformat(data["issued"])
            if all(int(row.details["qty"]) > 0 for row in designs.values()):
                invoice = data
        except (ValidationError, KeyError, TypeError, ValueError, InvalidOperation):
            pass  # Incomplete or superseded evidence cannot support any sale on this invoice.
    if filters["sold"] and not invoice:
        return
    for code, row in designs.items():
        if not matches(row.details, filters):
            continue
        price = None
        if code in estimates:
            cost = estimates[code]
            price = (Decimal(cost["unit_cost"]) / (1 - Decimal(cost["margin"])/100)).quantize(
                Decimal("0.0001"), rounding=ROUND_CEILING)
        sale = Decimal(invoice[f"sale_{row.pk}"]) if invoice else None
        yield dict(order=row.order, design=row.details, suggested=price, sale=sale, issued=invoice.get("issued"))


def _market_key(value):
    return value.strip().casefold()


def _market_label(order, labels):
    # Group like the region filter and the market sample, keeping the first recorded spelling.
    label = order.market.strip()
    return labels.setdefault(_market_key(label), label)


def annual(lines, dimension, buyers=None):
    """Group comparable invoice rows only. A large order is not multiple independent prices."""
    buckets = defaultdict(list)
    totals = defaultdict(int)
    markets = {}
    for line in lines:
        if line["sale"] is None:
            continue
        order, style = line["order"], line["design"]
        market = _market_label(order, markets)
        year = int(line["issued"][:4])
        if dimension == "fabric_color":
            group = (style.get("fabric") or "", style.get("color") or "")
        else:
            group = "全部" if dimension == "all" else style.get(dimension) or ""
        qty = int(style["qty"])
        buckets[year, market, order.currency, group].append(line)
        totals[year, market, order.currency] += qty
    stats = []
    for (year,market,currency,group), samples in buckets.items():
        prices = [s["sale"] for s in samples]
        prior = buckets.get((year-1,market,currency,group))
        previous = sum(int(s["design"]["qty"]) for s in prior) if prior else None
        total = sum(int(s["design"]["qty"]) for s in samples)
        orders = {getattr(s["order"], "pk", None) for s in samples}
        order_count = len(orders) if None not in orders else None
        customer_count = unresolved = None
        if buyers is not None and order_count is not None:
            customer_count = len({buyers[key] for key in orders if key in buyers})
            unresolved = len(orders - buyers.keys())
        # Preserve the raw tuple. Different combinations can have the same display label.
        key = dumps([year, _market_key(market), currency, dimension, group], ensure_ascii=False)
        incomplete = not all(group) if dimension == "fabric_color" else not group
        if dimension == "fabric_color":
            group = f"{group[0] or '底布未填'} / {group[1] or '颜色未填'}"
        result = dict(year=year, market=market, currency=currency, group=group, qty=total, previous=previous,
                      share=100 * Decimal(total) / totals[year,market,currency],
                      n=len(prices), middle=median(prices), key=key, members=samples,
                      order_count=order_count, customer_count=customer_count, unresolved=unresolved,
                      incomplete=incomplete)
        if len(prices) >= 4:
            lo, _, hi = quantiles(prices, n=4, method="inclusive")
            result.update(low=lo,high=hi)
        stats.append(result)
    return sorted(stats, key=lambda x: (-x["year"], x["market"], x["currency"], -x["qty"], x["group"]))


def style_context(request):
    from .trade_market_sample import MarketSample, regions
    from .trade_market_annual import AnnualSample, annual_groups

    if request.method == "GET":
        return dict(market_form=MarketSample(), annual_form=AnnualSample(), **comparison(request.user, request.GET))
    data = request.POST
    form_type = {"market_sample": MarketSample, "market_annual": AnnualSample}.get(data.get("action"))
    if (request.GET.getlist("report") != ["styles"] or form_type is None
            or request.FILES or set(data) - set(form_type.base_fields) - {"action", "csrfmiddlewaretoken"}
            or any(len(data.getlist(k)) > 1 for k in data)):
        raise PermissionDenied
    if form_type is AnnualSample:
        form = AnnualSample(data)
        context = dict(style_form=Filters(None), market_form=MarketSample(), annual_form=form)
        if form.is_valid():
            context.update(annual_basis=form.cleaned_data, annual_groups=annual_groups(form.cleaned_data["annual_rows"]))
        return context
    form = MarketSample(data)
    context = dict(style_form=Filters(None), market_form=form, annual_form=AnnualSample())
    if form.is_valid():
        rows = form.cleaned_data["samples"]
        context.update(market_basis=form.cleaned_data, market_unit=rows[0][3], market_regions=list(regions(rows)))
    return context


def comparison(user, params):
    form = Filters(params)
    if not form.is_valid():
        return {"style_form": form}
    filters = form.cleaned_data
    rows = TradeStep.objects.filter(order__owner=user,
        kind__in=("design","offer","labor","cost","lead","booking_info","invoice_info","contract"))
    if filters["region"]:
        # Compare only this owner's distinct spellings using the same Unicode
        # rules as annual(). Keep the invoice query restricted to matching names.
        region = _market_key(filters["region"])
        names = rows.order_by().values_list("order__market", flat=True).distinct()
        rows = rows.filter(order__market__in=[name for name in names if _market_key(name) == region])
    rows = rows.select_related("order").only("pk","kind","details","order_id","order__number","order__market",
            "order__currency").order_by("-order__updated","order_id","pk").iterator()
    results = []
    links = {} if filters["trend"] else None
    sales = defaultdict(lambda: [0, Decimal(0)])
    markets = {}
    for _, group in groupby(rows, key=lambda r:r.order_id):
        for line in order_lines(group, filters, links):
            results.append(line)
            if line["sale"] is not None:
                qty = int(line["design"]["qty"])
                order = line["order"]
                t = sales[_market_label(order, markets), order.currency]
                t[0] += qty
                t[1] += line["sale"] * qty
    query = params.copy()
    for field in ("page", "groups_page", "style_group", "detail_page"):
        query.pop(field, None)
    page = Paginator(results, 25).get_page(params.get("page"))
    origin = page.number
    groups = selected = buyers = None
    detail = params.getlist("style_group")
    if filters["trend"]:
        from .policy import capability_policy
        from .trade_channels import _current_buyers

        if capability_policy(user)["customer_insights"]:
            orders = {line["order"].pk for line in results if line["sale"] is not None}
            linked = {k: links[k] for k in orders if k in links}
            resolved = _current_buyers(set(linked.values()))
            buyers = {k: resolved[v] for k, v in linked.items() if v in resolved}
        stats = annual(results, filters["trend"], buyers)
        groups = Paginator(stats, 20).get_page(params.get("groups_page"))
        # Match only a complete key rebuilt from this owner's current filtered results.
        selected = next((g for g in stats if detail == [g["key"]]), None)
    style_query = query.urlencode()
    if groups is not None:
        query["groups_page"] = groups.number
    if detail:
        members = selected["members"] if selected else []
        if buyers is not None:
            # Group-local numbers let the reader reconcile counts without exposing profile IDs.
            known = {buyers[s["order"].pk] for s in members if s["order"].pk in buyers}
            numbers = {v: i for i, v in enumerate(sorted(known), 1)}
            for line in members:
                line["customer_number"] = numbers.get(buyers.get(line["order"].pk))
        if selected:
            query["page"] = origin
            query["style_group"] = selected["key"]
        page = Paginator(members, 25).get_page(params.get("detail_page"))
    page_query = query.urlencode() + ("&detail_page" if detail else "&page")
    return dict(style_form=form, style_page=page, trend_page=groups, style_query=style_query, style_page_query=page_query,
                style_origin=origin, style_detail=bool(detail), style_selected=selected, show_customers=buyers is not None,
                averages=[] if detail else [(market, currency, n, amount/n)
                          for (market, currency), (n, amount) in sorted(sales.items())])
