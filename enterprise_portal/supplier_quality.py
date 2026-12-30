"""Read-only evidence by exact supplier label. A customer proof never names the supplier."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef

from .models import TradeOrder, TradeStep
from .trade_inspection import credited_quantity


def _late(arrival, day):
    try:
        return max(0, (date.fromisoformat(day) - date.fromisoformat(arrival)).days)
    except (ValueError, TypeError):
        return None


def _key(details, field):
    value = details.get(field)
    return value if isinstance(value, str) and value.strip() else None


def _batch_credit(batch):
    """Report accepted receipts only, never a balance or a sum of inspection attempts."""
    material = batch["material"].details
    if not _key(material, "unit"):
        return None
    credited_lots = set()
    for event in batch["events"]:
        d = event.details
        if d["movement"] != "到货验收":
            continue
        try:
            amount = credited_quantity(d, credited_lots)
            if not amount.is_finite() or amount < 0 or amount > Decimal(str(d["amount"])):
                return None
        except (KeyError, DecimalException, TypeError, ValueError):
            return None
        if amount > 0:
            return dict(amount=amount, event=event, late=_late(material.get("arrival"), d.get("day")))
    return dict(amount=Decimal(0), event=None, late=None)


def _order_history(order, rows, label):
    designs, materials = {}, {}
    for row in rows:
        d = row.details
        if row.kind == "design" and _key(d, "item"):
            designs[d["item"]] = row.pk
        if row.kind == "material" and _key(d, "material"):
            materials[d["material"]] = row
    selected = {code: r for code, r in materials.items()
                if r.details.get("vendor") == label and _key(r.details, "purchase")
                and _key(r.details, "item") in designs}
    if not selected:
        return None
    styles = {r.details["item"] for r in selected.values()}
    proofs, batches, lots = [], {}, {}
    for row in rows:
        d = row.details
        item = _key(d, "item")
        if row.kind == "proof":
            design_id = d.get("design_id")
            if item in styles and type(design_id) is int and design_id == designs[item] and design_id < row.pk:
                proofs.append(row)
            continue
        if row.kind not in ("stock", "claim") or not isinstance(d.get("lot", ""), str):
            continue
        material = selected.get(_key(d, "material"))
        if not material or material.pk >= row.pk:
            continue
        basis = material.details
        lot = d.get("lot") or ""
        if row.kind == "stock" and d.get("movement") in ("到货验收", "整批退回"):
            # As in trade_claims.receipts, no lot number means a separate receipt every time.
            key = d["material"], lot.casefold()
            if d["movement"] == "到货验收":
                same = d.get("accepted_vendor") == label and d.get("accepted_purchase") == basis["purchase"]
                if lot and key not in lots:
                    lots[key] = str(row.pk) if same else None
                if not same:
                    continue
            elif (not lot or key not in lots or d.get("accepted_vendor") not in (None, label)
                  or d.get("accepted_purchase") not in (None, basis["purchase"])):
                continue
            ref = lots.get(key) if lot else str(row.pk)
            if ref == str(row.pk):
                batches[ref] = dict(receipt=row, material=material, events=[],
                                    late=_late(basis.get("arrival"), d.get("day")))
            if ref in batches:
                batches[ref]["events"].append(row)
        elif row.kind == "claim":
            batch = batches.get(_key(d, "receipt"))
            if (batch and batch["material"].pk == material.pk and d.get("vendor") == label
                    and d.get("purchase") == basis["purchase"] and item == basis["item"]
                    and lot == (batch["receipt"].details.get("lot") or "")):
                # Each correction stores cumulative amounts. Show the last matching snapshot once.
                batch["claim"] = row
    for batch in batches.values():
        batch["credit"] = _batch_credit(batch)
    return dict(order=order, materials=selected.values(), proofs=proofs, batches=list(batches.values()))


def quality_history(card, number):
    """Page by order before loading evidence in one batch, without per-order lookups."""
    materials = TradeStep.objects.filter(order__owner_id=card.owner_id, kind="material")
    newer = materials.filter(order_id=OuterRef("order_id"), details__material=OuterRef("details__material"),
                             pk__gt=OuterRef("pk"))
    current = materials.filter(~Exists(newer), details__vendor=card.label).order_by().values("order_id")
    orders = TradeOrder.objects.filter(owner_id=card.owner_id, pk__in=current).only("number").order_by("-updated", "pk")
    page = Paginator(orders, 12).get_page(number)
    grouped = defaultdict(list)
    records = TradeStep.objects.filter(order__owner_id=card.owner_id, order_id__in=[o.pk for o in page],
        kind__in=("design", "material", "proof", "stock", "claim")).only("order_id", "kind", "details", "created")
    for row in records.order_by("pk"):
        if isinstance(row.details, dict):
            grouped[row.order_id].append(row)
    history = [_order_history(order, grouped[order.pk], card.label) for order in page]
    return dict(page=page, history=[entry for entry in history if entry])
