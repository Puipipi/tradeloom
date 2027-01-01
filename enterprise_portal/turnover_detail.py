"""Resolve points against the same ledger facts used by trade_turnover.months."""
from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.db.models.fields.json import KeyTextTransform
from django.urls import reverse

from .models import RetailObservation, TradeStep
from .trade_logic import show
from .trade_payment_check import valid_payment
from .trade_turnover import _MOVEMENTS


PAGE_SIZE = 20


class ChangedSeries(Exception):
    """A second read did not agree with the selected chart point."""


def end_day(month):
    start = date.fromisoformat(month + "-01")
    return start.replace(day=monthrange(start.year, start.month)[1])


def ledger(owner, currency, point, through, page=1, entry=None):
    """Bound displayed rows, retaining a stable entry even if a late posting moves it."""
    month = point["month"]
    last = min(end_day(month), through)
    source = (TradeStep.objects.filter(order__owner=owner, kind="payment")
              .annotate(day=KeyTextTransform("day", "details"))
              .filter(day__range=(month + "-01", last.isoformat()))
              .values("pk", "order_id", "order__currency", "day",
                      direction=KeyTextTransform("direction", "details"),
                      amount=KeyTextTransform("amount", "details"))
              .order_by("-day", "-pk"))
    if len(currency) == 3:
        source = source.filter(order__currency=currency)
    totals = dict.fromkeys(_MOVEMENTS, Decimal(0))
    count = 0
    orders = set()
    rows = []
    picked = None
    for row in source.iterator():
        if row["order__currency"].strip() != currency or not valid_payment(row):
            continue
        orders.add(row["order_id"])
        totals[row["direction"]] += Decimal(str(row["amount"]))
        current = count // PAGE_SIZE + 1
        # Keep just one page in memory while resolving a link by immutable step id.
        if entry and not picked:
            if current != page:
                rows = []
                page = current
            if row["pk"] == entry:
                picked = row
        if current == page:
            rows.append(row)
        count += 1

    if count != point["count"] or [show(v) for v in totals.values()] != point["amounts"][:3]:
        raise ChangedSeries
    if (entry and not picked) or not rows:
        return None
    # Load names and the optional reference only for this authorized page.
    details = (TradeStep.objects.filter(order__owner=owner, kind="payment", pk__in=[r["pk"] for r in rows])
               .values("pk", "order_id", "order__number", "order__customer", "order__market",
                       reference=KeyTextTransform("ref", "details")))
    by_id = {r["pk"]: r for r in details}
    for row in rows:
        info = by_id.get(row["pk"])
        if not info or info["order_id"] != row["order_id"]:
            raise ChangedSeries
        row.update(number=info["order__number"], customer=info["order__customer"],
                   market=info["order__market"], amount=show(Decimal(str(row["amount"]))))
        if row is picked:
            row["ref"] = info["reference"]
            row["order_url"] = reverse("enterprise-trade-shipping") + f'?order={row["order_id"]}&tab=payment'
    return dict(records=rows, picked=picked, page=page, pages=(count+PAGE_SIZE-1)//PAGE_SIZE,
                orders=len(orders), count=count)


def context_facts(owner, currency, month, through):
    """Related independent series. A price observation is never a realized order price."""
    start = date.fromisoformat(month + "-01")
    last = min(end_day(month), through)
    reports = (TradeStep.objects.filter(order__owner=owner, order__currency=currency, kind="report")
               .annotate(day=KeyTextTransform("day", "details"), hours=KeyTextTransform("hours", "details"))
               .filter(day__range=(start.isoformat(), last.isoformat())).order_by()
               .values("day", "hours"))
    hours = Decimal(0)
    excluded = 0
    for item in reports.iterator():
        try:
            day = date.fromisoformat(item["day"])
            value = Decimal(item["hours"] or "")
            if (day.isoformat() != item["day"] or not value.is_finite()
                    or not Decimal(".000001") <= value <= 999999999 or value.as_tuple().exponent < -6):
                raise ValueError
        except (ValueError, ArithmeticError):
            excluded += 1
        else:
            hours += value
    prices = RetailObservation.objects.filter(owner=owner, currency=currency, day__range=(start, last))
    return dict(hours=show(hours) if hours else None, excluded=excluded, observations=prices.count(),
                recent=list(prices.order_by("-day", "-pk").values(
                    "pk", "day", "item", "market", "store", "spec", "price", "unit", "amount")[:3]))


def comparisons(point, other):
    """No percentages against zero or negative baselines. Preserve a missing value."""
    for name, current, base in [
        ("流水笔数", point["count"], other["count"]),
        *zip(("客户到账", "客户退款", "实际支出", "收支净额"), point["amounts"], other["amounts"]),
        ("报工人时", point["facts"]["hours"], other["facts"]["hours"]),
        ("零售价观察条数", point["facts"]["observations"] or None, other["facts"]["observations"] or None),
    ]:
        change = None
        if current is not None and base is not None:
            delta = Decimal(current) - Decimal(base)
            change = ("+" if delta > 0 else "") + show(delta)
        yield name, current, base, change
