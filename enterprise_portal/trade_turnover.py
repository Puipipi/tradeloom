"""Monthly receipts from posted transactions, kept in each order's currency."""
from collections import Counter
from datetime import date
from decimal import Decimal

from django.db.models import Case, Count, Q, TextField, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce

from .models import TradeStep
from .trade_payment_check import valid_payment
from .trade_logic import show


_MOVEMENTS = ("客户到账", "客户退款", "实际支出")


# Fast exclusion of unambiguous dates outside the window. Leave February 29
# and irregular text for calendar validation, never a database date cast.
_ORDINARY_DAY = (
    r"\A[1-9][0-9]{3}-(?:"
    r"(?:01|03|05|07|08|10|12)-(?:0[1-9]|[12][0-9]|3[01])|"
    r"(?:04|06|09|11)-(?:0[1-9]|[12][0-9]|30)|"
    r"02-(?:0[1-9]|1[0-9]|2[0-8]))\Z"
)


def months(owner,today,selected):
    # The latest month is an incomplete month. Avoid comparing it to a full month.
    end = today.year * 12 + today.month - 1
    period = [date(i//12,i%12+1,1).isoformat()[:7] for i in range(end-11,end+1)]
    first, last = period[0]+"-01", today.isoformat()
    within = Q(day__range=(first, last))
    # An unknown date is pending even if its text sorts before or after this
    # period. Outside the range, retrieve only the currency, day and count.
    posted = (TradeStep.objects.filter(kind="payment", order__owner=owner).order_by()
              .values("order__currency",
                      day=Coalesce(KeyTextTransform("day", "details"), Value(""), output_field=TextField()))
              .filter(within | ~Q(day__regex=_ORDINARY_DAY))
              .annotate(direction=Case(When(within, then=KeyTextTransform("direction", "details"))),
                        amount=Case(When(within, then=KeyTextTransform("amount", "details"))),
                        entries=Count("pk")))
    by_currency = {}
    excluded = Counter()
    for row in posted.iterator():
        day = row["day"]
        if isinstance(day, str) and not first <= day <= last:
            try:
                if date.fromisoformat(day).isoformat() == day:
                    continue
            except ValueError:
                pass
        key = row["order__currency"].strip() or "币种待核"
        data = by_currency.setdefault(key, {})
        if not valid_payment(row) or key == "币种待核":
            excluded[key] += row["entries"]
            continue
        movement = row["direction"]
        point = data.setdefault(row["day"][:7], {"count": 0})
        point[movement] = point.get(movement, Decimal(0)) + Decimal(str(row["amount"])) * row["entries"]
        point["count"] += row["entries"]
    names = sorted(by_currency)
    if not names:
        return {"names":[]}
    currency = selected if selected in names else names[0]
    data = by_currency[currency]
    series = []
    totals = [Decimal(0)]*4
    for i,month in enumerate(period):
        values = data.get(month,{})
        paid,returned,spent = (values.get(m,Decimal(0)) for m in _MOVEMENTS)
        net = paid-returned-spent
        amounts = (paid,returned,spent,net)
        totals = [before+current for before,current in zip(totals,amounts)]
        series.append(dict(month=month,x=33+52*i,count=values.get("count",0),net=net,
                           amounts=[show(a) for a in amounts]))
    peak = max(abs(row["net"]) for row in series) or Decimal(1)
    line = []
    for i,row in enumerate(series):
        if row["count"]:
            row["y"] = format(86-70*row["net"]/peak,".2f")
            line.append(("L" if i and series[i-1]["count"] else "M")+f'{row["x"]},{row["y"]}')
    metrics = list(zip(("客户到账","退款","实际支出","收支净额"),map(show,totals))) if data else []
    if excluded[currency]:
        metrics.insert(0, ("待核对（未计入，含日期不明）", f"{excluded[currency]} 笔"))
    return {"names":names,"currency":currency,"series":series,"line":" ".join(line),
            "totals":metrics,"excluded":excluded[currency]}
