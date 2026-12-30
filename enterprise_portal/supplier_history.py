"""Compare like-for-like quote costs without creating or selecting a quote."""
from collections import defaultdict
from decimal import Decimal, ROUND_CEILING, localcontext

from django.db.models import Window
from django.db.models.functions import RowNumber

from .models import OwnerSupplierReply, OwnerSupplierEstimate
from .supplier_estimates import reverse_cost
from .owner_quotes import OwnerQuoteError
from .owner_supplier_quotes import supplier_tier_cost, freight_scope
from .supplier_checks import offer_block


def display_cost(cost):
    with localcontext() as ctx:
        ctx.prec = 60
        return format(cost.quantize(Decimal("0.000001"), rounding=ROUND_CEILING), "f")


def history(owner, selected):
    req = selected.requirements
    wanted = {Decimal(q): q for q in req["quantities"]}
    # Number each owner's replies as they appear on the original inquiry, before the
    # history limit, eligibility checks and price sort can change their positions.
    replies = OwnerSupplierReply.objects.filter(owner=owner, sourcing__owner=owner).annotate(
        reply_number=Window(RowNumber(), partition_by="sourcing_id", order_by=OwnerSupplierReply._meta.ordering))
    match = dict(
        sourcing__requirements__item_label=req["item_label"],
        sourcing__requirements__specification=req["specification"],
        sourcing__requirements__mode=req["mode"],
        sourcing__requirements__quote_unit=req["quote_unit"])
    same = replies.filter(**match)
    previous = list(same.exclude(sourcing=selected).order_by("-terms__source_date", "-created_at", "pk")[:201])
    current = list(replies.filter(sourcing=selected))
    groups = defaultdict(list)
    for reply in current + previous[:200]:
        terms = reply.terms
        if terms["mode"] != req["mode"] or terms["specification"] != req["specification"]:
            continue
        for quantity in terms["applies_to"]:
            amount = Decimal(quantity)
            if amount not in wanted:
                continue
            issue = offer_block(terms)
            cost = None
            destination = "unspecified"
            try:
                cost = supplier_tier_cost(req, terms, quantity)
                destination = freight_scope(terms.get("freight_basis", ""), terms["freight"])
            except OwnerQuoteError as exc:
                issue = str(exc)
            groups[False, amount, terms["currency"], destination, wanted[amount]].append(dict(
                terms=terms, cost=cost, price=display_cost(cost) if cost is not None else "",
                issue=issue, own=reply.sourcing_id == selected.pk, source=reply.sourcing_id,
                created=reply.created_at, reply_id=reply.pk, reply_number=reply.reply_number))

    return dict(groups=_series(groups), truncated=len(previous)>200, selected=selected, req=req)


def reverse_history(owner, selected):
    req = selected.requirements
    wanted = {Decimal(q): q for q in req["quantities"]}
    match = {f"sourcing__requirements__{k}": req[k] for k in ("item_label", "specification", "mode", "quote_unit")}
    groups = defaultdict(list)
    estimates = OwnerSupplierEstimate.objects.filter(sourcing__owner=owner, **match)
    older = list(estimates.exclude(sourcing=selected).order_by("-terms__source_date", "-created_at", "pk")[:201])
    for record in list(estimates.filter(sourcing=selected)) + older[:200]:
        terms = record.terms
        amount = Decimal(terms["quantity"])
        if amount not in wanted:
            continue
        cost = reverse_cost(terms)
        groups[True, amount, terms["currency"], "pingshan", wanted[amount]].append(dict(
            terms=terms, cost=cost, price=display_cost(cost), own=record.sourcing_id == selected.pk,
            source=record.sourcing_id, created=record.created_at, estimate_id=record.pk))

    return dict(reverse_groups=_series(groups), reverse_truncated=len(older)>200)


def _series(groups):
    result = []
    for (estimate, amount, currency, destination, quantity), rows in sorted(groups.items()):
        # Reply text is historical evidence. A mutable directory label cannot identify a vendor.
        by_label = defaultdict(list)
        for row in sorted(rows, key=lambda r: (r["terms"]["source_date"], r["created"])):
            if row["cost"] is not None:
                by_label[row["terms"]["supplier"]].append(row)
        trends = []
        for name, points in sorted(by_label.items()):
            if len(points) < 2:
                continue
            values = [r["cost"] for r in points]
            low, high = min(values), max(values)
            ends = []
            for i, value in enumerate(values):
                x = 3 + round(234 * i / (len(values) - 1))
                y = 24 if high == low else 45 - round(42 * (value - low) / (high - low))
                ends.append(f"{x},{y}")
            trends.append(dict(name=name, points=" ".join(ends), first=points[0], last=points[-1],
                               count=len(points), source_count=len({r["source"] for r in points}),
                               low=display_cost(low), high=display_cost(high)))
        if estimate:
            result.append(dict(quantity=quantity, currency=currency, trends=trends,
                                rows=sorted(rows, key=lambda r: (not r["own"], r["cost"]))))
            continue
        offered = [r for r in rows if r["own"] and not r["issue"]]
        offered.sort(key=lambda r: r["cost"])
        result.append(dict(quantity=quantity, currency=currency, destination=destination, trends=trends, offered=offered,
                           others=[r for r in rows if not r["own"] or r["issue"]]))
    return result
