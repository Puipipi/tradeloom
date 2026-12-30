"""Read-only evidence by exact supplier label. A customer proof never names the supplier."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .trade_inspection import credited_quantity
from .trade_logic import material_quantities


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


def _shortfall(material, rows, batches):
    """Compare approved need against credited quantities, not inspection attempts."""
    d = material.details
    code = d["material"]
    today = timezone.localdate().isoformat()
    days = _late(d.get("arrival"), today)
    if not days or not _key(d, "unit"):
        return None
    approved = False
    matched = set()
    received = Decimal(0)
    for batch in batches.values():
        if batch["material"] != material:
            continue
        if not batch["credit"]:
            return None
        matched.update(event.pk for event in batch["events"])
        received += batch["credit"]["amount"]
    design = None
    for row in rows:
        entry = row.details
        if row.kind == "design" and entry.get("item") == d["item"]:
            design = row
        if row.kind in ("design", "proof", "material", "erp_bom", "erp_cancel", "erp_pmc"):
            approved = False
        elif row.kind == "review":
            approved = entry.get("decision") == "核对通过"
        elif row.kind == "stock" and entry.get("material") == code:
            if entry.get("movement") == "余料转入":
                return None
            if entry.get("movement") == "到货验收" and (
                    row.pk not in matched or _late(entry.get("day"), today) is None or entry["day"] > today):
                return None
    if not approved or not design:
        return None
    try:
        need, _ = material_quantities(design.details["qty"], d)
        if not need.is_finite() or need <= received:
            return None
        return dict(days=days, need=need, received=received, remaining=need - received)
    except (KeyError, TypeError, ValueError, DecimalException):
        return None


def _order_history(order, rows, card):
    label = card.label
    designs, materials, versions = {}, {}, {}
    for row in rows:
        d = row.details
        if row.kind == "design" and _key(d, "item"):
            designs[d["item"]] = row.pk
            versions[row.pk] = d["item"]
        if row.kind == "material" and _key(d, "material"):
            materials[d["material"]] = row
    selected = {code: r for code, r in materials.items()
                if (r.details.get("supplier_card") == str(card.pk) if "supplier_card" in r.details
                    else r.details.get("vendor") == label) and _key(r.details, "vendor") and _key(r.details, "purchase")
                and _key(r.details, "item") in designs}
    styles = {r.details["item"] for r in selected.values()}
    linked, proofs, batches, lots = [], [], {}, {}
    for row in rows:
        d = row.details
        item = _key(d, "item")
        if row.kind == "proof":
            design_id = d.get("design_id")
            if type(design_id) is not int or not item or versions.get(design_id) != item or design_id >= row.pk:
                continue
            if "proof_supplier_id" in d:
                if (d["proof_supplier_id"] == str(card.pk) and _key(d, "proof_supplier_basis")
                        and _key(d, "proof_supplier_label") and type(d.get("proof_supplier_version")) is int
                        and d["proof_supplier_version"] > 0 and _key(d, "version")):
                    row.old_design = design_id != designs[item]
                    linked.append(row)
            elif item in styles and design_id == designs[item]:
                proofs.append(row)
            continue
        if row.kind not in ("stock", "claim") or not isinstance(d.get("lot", ""), str):
            continue
        material = selected.get(_key(d, "material"))
        if not material or material.pk >= row.pk:
            continue
        basis = material.details
        label = basis["vendor"]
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
    if not selected and not linked:
        return None
    for material in selected.values():
        material.delay = _shortfall(material, rows, batches)
    return dict(order=order, linked=linked, materials=selected.values(), proofs=proofs, batches=list(batches.values()))


def quality_history(card, number):
    """Page by order before loading evidence in one batch, without per-order lookups."""
    materials = TradeStep.objects.filter(order__owner_id=card.owner_id, kind="material")
    newer = materials.filter(order_id=OuterRef("order_id"), details__material=OuterRef("details__material"),
                             pk__gt=OuterRef("pk"))
    current = materials.filter(~Exists(newer)).filter(
        Q(details__supplier_card=str(card.pk)) |
        Q(~Q(details__has_key="supplier_card"), details__vendor=card.label)).order_by().values("order_id")
    linked = TradeStep.objects.filter(order__owner_id=card.owner_id, kind="proof",
                                      details__proof_supplier_id=str(card.pk)).order_by().values("order_id")
    orders = TradeOrder.objects.filter(Q(pk__in=current) | Q(pk__in=linked),
                                       owner_id=card.owner_id).only("number").order_by("-updated", "pk")
    page = Paginator(orders, 12).get_page(number)
    grouped = defaultdict(list)
    records = TradeStep.objects.filter(order__owner_id=card.owner_id, order_id__in=[o.pk for o in page],
        kind__in=("design", "material", "proof", "stock", "claim", "review", "erp_bom", "erp_cancel", "erp_pmc")).only("order_id", "kind", "details", "created")
    for row in records.order_by("pk"):
        if isinstance(row.details, dict):
            grouped[row.order_id].append(row)
    history = [_order_history(order, grouped[order.pk], card) for order in page]
    return dict(page=page, history=[entry for entry in history if entry])
