"""Small read-only owner projection for the verified ERP landing."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.db.models import Exists, OuterRef, Q, Subquery, TextField, Value
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce, Lower, Trim
from django.urls import reverse
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_forms import CURRENCIES
from .trade_logic import show
from .trade_payment_check import valid_payment
from .trade_turnover import _ORDINARY_DAY


_LIMIT = 5000
_ORDERS = ("业务单与出运", "放单待确认")
_CASH = ("本月净收款", "本月实际支出")


def _card(title, value, scope, today, href, detail, state):
    return dict(title=title, value=value, scope=scope, as_of=today.isoformat(),
                href=href, detail=detail, state=state)


def _day(text):
    try:
        day = date.fromisoformat(text)
        return day if day.isoformat() == text else None
    except (TypeError, ValueError):
        return None


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _orders(user, today, scope, links):
    # One row per order, regardless of assignments, copied shipping notices or reviews.
    steps = TradeStep.objects.filter(order_id=OuterRef("pk"))
    ships = steps.filter(kind="ship").order_by("-pk")
    orders = (TradeOrder.objects.filter(owner=user).order_by().values_list(
        "pk", Subquery(ships.values("details")[:1]),
        Subquery(ships.filter(details__stage="已出运").values("details__day")[:1]),
        Exists(steps.filter(kind="release")))[:_LIMIT + 1])
    if len(orders) > _LIMIT:
        return None
    sailed = unclear = 0
    pending = []
    for order_id, latest, departure, released in orders:
        if latest is None:
            continue
        stage = latest.get("stage") if isinstance(latest, dict) else None
        if stage not in ("已订舱", "已报关", "已出运", "已交提单副本"):
            unclear += 1
            continue
        if stage in ("已出运", "已交提单副本"):
            sailed += 1
            actual, last = _day(departure), _day(latest.get("day"))
            if not (actual and last and actual <= last <= today and _text(latest.get("ref"))):
                unclear += 1
        if stage == "已交提单副本" and not released:
            pending.append(order_id)
    issue = f" {unclear} 单进度、日期或单号待核。" if unclear else ""
    release_url = links[1]
    if len(pending) == 1:
        release_url += "?" + urlencode(dict(order=pending[0], tab="release"))
    return [
        _card(_ORDERS[0], f"{len(orders)} 单 · 已出运 {sailed} 单", scope, today, links[0],
              "含询盘，按单计。最新进度为已出运或已交提单副本，不代表签收。" + issue,
              "incomplete" if unclear else "ready" if orders else "empty"),
        _card(_ORDERS[1], f"{len(pending)} 单", scope, today, release_url,
              "已登记交提单副本、尚未登记放单。请逐单核实收款及放单条件。" + issue,
              "incomplete" if unclear else "ready" if pending else "empty"),
    ]


def _movements(user, month):
    # Keep unknown dates visible, and check a reused receipt number even across months.
    ledger = (TradeStep.objects.filter(order__owner=user, kind="payment").order_by()
              .alias(posted=Coalesce(KT("details__day"), Value(""), output_field=TextField()))
              .annotate(tag=Lower(Trim(KT("details__ref")))))
    current = Q(posted__startswith=month + "-")
    refs = ledger.filter(current).exclude(tag="").values("tag")
    return (ledger.filter(current | ~Q(posted__regex=_ORDINARY_DAY) | Q(tag__in=refs))
            .values_list("order_id", "order__customer", "order__currency", "details")[:_LIMIT + 1])


def _amounts(values):
    return " · ".join(f"{show(values[code])} {code}" for code in sorted(values))


def _postings(rows, today):
    """Keep order shares, never add the whole receipt, paper checks or review history."""
    month = today.isoformat()[:7]
    by_ref = defaultdict(list)
    outside = set()
    missing = conflicts = 0
    for order, customer, code, data in rows:
        data = data if isinstance(data, dict) else {}
        ref = _text(data.get("ref")).casefold()
        day = _day(data.get("day"))
        if day and not data["day"].startswith(month):
            if ref:
                outside.add(ref)
            continue
        if (not valid_payment(data) or day is None or day > today or code not in CURRENCIES
                or data.get("currency", code) != code):
            missing += 1
            if ref:
                outside.add(ref)
            continue
        # Legacy movements without an identifier still have a real amount. Do not
        # merge different entries just because their date and amount happen to match.
        by_ref[ref or ("unknown", len(by_ref))].append((order, customer, code, data))

    net, spent, refunds = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    no_ref = [0, 0]
    no_evidence = 0
    for ref, group in by_ref.items():
        if ref in outside or not _consistent(group):
            conflicts += len(group)
            continue
        for _, _, code, data in group:
            amount = Decimal(str(data["amount"]))
            expense = data["direction"] == "实际支出"
            if not _text(data.get("ref")):
                no_ref[int(expense)] += 1
            if expense:
                spent[code] += amount
                if not _text(data.get("evidence")):
                    no_evidence += 1
            elif data["direction"] == "客户退款":
                net[code] -= amount
                refunds[code] += amount
            else:
                net[code] += amount
    issues = ""
    if missing:
        issues += f" {missing} 笔日期、币种、方向或金额待核，未计入。"
    if conflicts:
        issues += f" {conflicts} 笔同号或分配异常，未计入。"
    return net, spent, refunds, no_ref, no_evidence, issues


def _consistent(group):
    # Mirror trade_views.check_receipt_allocation. Same-order repeats and
    # ambiguous copies cannot establish which version to count.
    if len(group) == 1 and group[0][3].get("receipt_total") in (None, ""):
        return True
    _, customer, code, first = group[0]
    total = first.get("receipt_total")
    if not valid_payment(dict(first, amount=total)):
        return False
    total = Decimal(str(total))
    seen = set()
    allocated = Decimal(0)
    for order, buyer, currency, data in group:
        whole = data.get("receipt_total")
        if (order in seen or buyer != customer or currency != code or data["day"] != first["day"]
                or data["direction"] != "客户到账" or not valid_payment(dict(data, amount=whole))
                or Decimal(str(whole)) != total):
            return False
        seen.add(order)
        allocated += Decimal(str(data["amount"]))
    return allocated <= total


def _cash(user, today, scope, links):
    rows = _movements(user, today.isoformat()[:7])
    if len(rows) > _LIMIT:
        return None
    net, spent, refunds, no_ref, no_evidence, excluded = _postings(rows, today)
    detail = ["登记到账减退款，分单只计本单份额，未核销也计入。", "仅订单实付，分项、核销不重复计入。"]
    if refunds:
        gross = {code: amount + refunds.get(code, 0) for code, amount in net.items()}
        detail[0] += f" 到账 {_amounts(gross)}，已扣退款 {_amounts(refunds)}。"
    warnings = [excluded, excluded]
    if no_evidence:
        warnings[1] += f" {no_evidence} 笔未填凭证位置。"
    cards = []
    for i, values in enumerate((net, spent)):
        if no_ref[i]:
            warnings[i] += f" {no_ref[i]} 笔未填流水号。"
        href = links[i]
        if values:
            href += "&" + urlencode({"currency": min(values)})
        state = "incomplete" if warnings[i] else "ready" if values else "empty"
        value = _amounts(values) if values else ("待核对" if warnings[i] else "暂无流水")
        cards.append(_card(_CASH[i], value, scope, today, href,
                           detail[i] + warnings[i] + " 走势按币种查看原登记。", state))
    return cards


def owner_cards(user):
    """Call only from the verified owner landing. Never reuse Django's cached permissions."""
    if not getattr(user, "is_authenticated", False) or not user.is_active or not user.pk:
        return []
    try:
        owner = (get_user_model().objects.filter(pk=user.pk, is_active=True)
                 .only("pk", "is_active", "is_superuser").first())
        if not owner or not can_view_business_workflows(owner):
            return []
    except DatabaseError:
        return []
    today = timezone.localdate()
    operations = reverse("enterprise-trade-operations")
    shipping = reverse("enterprise-trade-shipping")
    turnover = operations + "?report=turnover"
    cards = []
    for read, titles, scope, links in (
        (_orders, _ORDERS, "本账号全部业务单 · 截至当日", (operations, shipping)),
        (_cash, _CASH, f"本账号订单 · {today.replace(day=1).isoformat()} 至当日 · 按记账日分币种", (turnover, turnover)),
    ):
        try:
            pair = read(owner, today, scope, links)
        except DatabaseError:
            pair = [_card(title, "暂不可用", scope, today, href, "读取失败，请刷新重试。", "unavailable")
                    for title, href in zip(titles, links)]
        if pair is None:
            pair = [_card(title, "请分项核对", scope, today, href,
                          f"相关记录超过 {_LIMIT} 条，未展示部分合计。", "incomplete")
                    for title, href in zip(titles, links)]
        cards.extend(pair)
    return cards
