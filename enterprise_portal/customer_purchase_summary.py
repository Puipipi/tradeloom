"""Compare confirmed quantities without combining unlike units or documents."""
from collections import defaultdict
from decimal import Decimal


def _total(rows):
    values = [Decimal(row["quantity"]) for row in rows if row["quantity"]]
    return format(sum(values).normalize(), "f") if values else ""


def compare(groups):
    purchases, plans, unknown_unit = {}, [], set()
    for group in groups:
        key = (group["year"], group["product"], group["unit"])
        if group["is_plan"]:
            plans.append(group)
        elif group["items"][0]["kind"] == "purchase":
            if group["unit"]:
                purchases[key] = group
            else:
                unknown_unit.add(key[:2])

    for key, group in purchases.items():
        monthly = defaultdict(list)
        for row in group["items"]:
            monthly[int(row["issued"][5:7])].append(row)
        group["monthly"] = [(month, _total(items)) for month, items in sorted(monthly.items())]
        if group["known"] != group["count"] or key[:2] in unknown_unit:
            group["incomplete"] = True
            continue
        amounts = {month: Decimal(total) for month, total in group["monthly"]}
        if len(amounts) < 2:
            continue
        high, low = max(amounts.values()), min(amounts.values())
        if high == low:
            group["level"] = True
        else:
            group["high"] = [month for month, amount in amounts.items() if amount == high]
            group["low"] = [month for month, amount in amounts.items() if amount == low]

    comparisons = []
    for group in plans:
        key = (group["year"], group["product"], group["unit"])
        purchase = purchases.get(key)
        versions = defaultdict(list)
        for row in group["items"]:
            versions[row["reference"], row["issued"]].append(row)
        for (reference, issued), rows in versions.items():
            comparisons.append({
                "year": group["year"], "product": group["product"], "unit": group["unit"],
                "reference": reference, "issued": issued, "planned": _total(rows),
                "plan_partial": not all(row["quantity"] for row in rows),
                "ordered": purchase["total"] if purchase else "",
                "partial": bool(purchase and purchase.get("incomplete")),
            })
    return comparisons
