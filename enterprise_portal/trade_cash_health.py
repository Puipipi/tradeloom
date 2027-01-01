"""Owner review of booked cash. No forecast, currency conversion or new ledger."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import re
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db.models import Q, TextField, Value
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce, Length
from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.utils import timezone

from .models import TradeStep
from .trade_forms import CURRENCIES, SECTIONS
from .trade_logic import check_expense, posted_budget, show
from .trade_month import _ExpenseGroup
from .trade_month_evidence import MonthEvidence, PackLimit
from .trade_payment_check import valid_payment
from .trade_turnover import _ORDINARY_DAY


_PAGE_SIZE = 40
_FIELDS = SECTIONS["payment"][1]
_CATEGORIES = {key or "未分类" for key, _ in _FIELDS["expense_type"].choices}


def _text(value):
    return value if isinstance(value, str) and value.strip() else ""


@dataclass
class _Spending(_ExpenseGroup):
    over: int = 0
    excess: Decimal = Decimal(0)

    def include(self, data, amount, line):
        budget = posted_budget(data)
        self.record(amount, budget)
        if budget is None:
            line["issues"].append("缺少预算" if data.get("expense_budget") in (None, "") else "预算异常")
        else:
            line.update(budget=show(budget), difference=show(amount - budget))
            if amount > budget:
                self.over += 1
                self.excess += amount - budget
                line["over"] = True
        if not _text(data.get("evidence")):
            line["issues"].append("未填凭证位置")
        split = data.get("expense_lines")
        if split is not None and not isinstance(split, str):
            line["issues"].append("分项待核")
        elif split:
            try:
                check_expense(dict(direction="实际支出", amount=amount, expense_lines=split))
            except ValidationError:
                line["issues"].append("分项待核")

    def summary(self, category):
        compared, budget, difference, _ = self.comparison()
        return dict(category=category, count=self.count, paid=show(self.paid), missing=self.missing,
                    unpriced=show(self.without_budget), over=self.over, excess=show(self.excess),
                    compared=show(compared) if compared is not None else None,
                    budget=show(budget) if budget is not None else None,
                    difference=show(difference) if difference is not None else None)


@dataclass
class _Flow:
    amounts: dict = field(default_factory=lambda: defaultdict(Decimal))
    daily: dict = field(default_factory=lambda: defaultdict(Decimal))
    expenses: dict = field(default_factory=lambda: defaultdict(_Spending))

    def include(self, data, line):
        amount = Decimal(str(data["amount"]))
        direction = data["direction"]
        self.amounts[direction] += amount
        self.daily[line["day"]] += amount if direction == "客户到账" else -amount
        line.update(direction=direction, amount=show(amount), ref=_text(data.get("ref")))
        if not line["ref"]:
            line["issues"].append("缺少流水号")
        if not _text(data.get("note")):
            line["issues"].append("缺少用途和依据")
        if direction == "实际支出":
            category = _text(data.get("expense_type"))
            if category not in _CATEGORIES:
                category = "未分类"
                line["issues"].append("类别待核")
            line["category"] = category
            self.expenses[category].include(data, amount, line)

    def summary(self):
        running = low = Decimal(0)
        low_day = None
        for day in sorted(self.daily):
            running += self.daily[day]
            if running < low:
                low, low_day = running, day
        expenses = sorted(self.expenses.items(), key=lambda pair: (-pair[1].excess, -pair[1].paid, pair[0]))
        return dict(income=show(self.amounts["客户到账"]), refunds=show(self.amounts["客户退款"]),
                    spent=show(self.amounts["实际支出"]), net=show(running),
                    sign="净流出" if running < 0 else "净流入" if running else "收支相抵",
                    draw=show(-low), low_day=low_day,
                    expenses=[group.summary(category) for category, group in expenses])


def _originals(owner, lines):
    """Bounded metadata lookup for this page only. A spelling variant can veto, never establish, a match."""
    def key(order_id, ref):
        return order_id, ref.strip().casefold()

    targets = [line for line in lines if line.get("ref")]
    if not targets:
        return
    keys = {key(line["order_id"], line["ref"]) for line in targets}
    # Check the whole order, including other posting months. Never fetch the file body here.
    query = (TradeStep.objects.filter(order__owner=owner, order_id__in={order for order, _ in keys})
             .filter(Q(kind="payment") | Q(kind="attachment", details__category="收付款"))
             .order_by("pk").values_list("order_id", "kind", "pk", "actor_id", "details",
                                         Length("original__content")))
    payments, originals, conflicts = {}, {}, set()
    try:
        for order, kind, pk, actor, data, size in MonthEvidence.bounded(query):
            if not isinstance(data, dict):
                continue
            ref = _text(data.get("ref" if kind == "payment" else "reference"))
            match = key(order, ref)
            if match not in keys:
                continue
            if kind == "payment":
                if match in payments:
                    conflicts.add(match)
                payments[match] = pk
            else:
                if match in originals and originals[match][1]["reference"] != ref:
                    conflicts.add(match)
                originals[match] = pk, data, size, actor
    except PackLimit:
        for line in targets:
            line["reason"] = "超出核对范围，请按订单核对"
        return

    for line in targets:
        match = key(line["order_id"], line["ref"])
        if match in conflicts or payments.get(match) != line["pk"]:
            line["reason"] = "编号不唯一，请核对原件归属"
        elif match not in originals:
            line["reason"] = "未找到同号原件"
        else:
            pk, data, size, actor = originals[match]
            edition = data.get("edition")
            if actor != owner.pk or data["reference"] != line["ref"]:
                line["reason"] = "原件归属或编号写法待核"
            elif not size:
                line["reason"] = "最新版原件缺失，未用旧版替代"
            elif (type(edition) is not int or edition < 1 or size > 8 * 1024**2
                  or not _text(data.get("filename")).lower().endswith((".pdf", ".png", ".jpg", ".jpeg"))):
                line["reason"] = "原件格式、大小或版本待核"
            else:
                line.update(original=pk, edition=edition)


def _entries(owner, month, today):
    # Keep malformed dates visible as unassigned, like the turnover chart.
    rows = (TradeStep.objects.filter(order__owner=owner, kind="payment")
            .alias(posted=Coalesce(KT("details__day"), Value(""), output_field=TextField()))
            .filter(Q(posted__startswith=month + "-") | ~Q(posted__regex=_ORDINARY_DAY))
            .order_by("-posted", "-pk")
            .values_list("order_id", "order__number", "order__currency", "pk", "details"))
    for order_id, number, currency, pk, data in rows.iterator():
        day = data.get("day") if isinstance(data, dict) else None
        try:
            if date.fromisoformat(day).isoformat() != day:
                day = None
        except (ValueError, TypeError):
            day = None
        if day and not day.startswith(month + "-"):
            continue
        line = dict(order_id=order_id, number=number, currency=currency if currency in CURRENCIES else "",
                    pk=pk, day=day, issues=[])
        if not day:
            line["issues"].append("日期不明，无法归月")
        elif day > today.isoformat():
            line["issues"].append("记账日晚于今天")
        elif not valid_payment(data):
            line["issues"].append("流水方向或金额待核")
        elif not line["currency"] or data.get("currency", currency) != currency:
            line["issues"].append("币种待核")
        yield line, data


def _review(owner, month, today, page, currency, category, attention):
    groups = defaultdict(_Flow)
    lines = []
    count = excluded = flagged = 0
    start = (page - 1) * _PAGE_SIZE
    for line, data in _entries(owner, month, today):
        if line["issues"]:
            excluded += 1
        else:
            groups[line["currency"]].include(data, line)
        if line["issues"] or line.get("over"):
            flagged += 1
        elif attention:
            continue
        if (currency and currency != line["currency"]) or (category and category != line.get("category")):
            continue
        if start <= count < start + _PAGE_SIZE:
            lines.append(line)
        count += 1
    _originals(owner, lines)
    return dict(groups={code: groups[code].summary() for code in sorted(groups)},
                lines=lines, count=count, flagged=flagged, excluded=excluded,
                page=page, pages=max(1, (count + _PAGE_SIZE - 1) // _PAGE_SIZE))


def cash_health_page(request):
    params = request.GET
    today = timezone.localdate()
    current = today.isoformat()[:7]
    month = params.get("month", current)
    currency, category = params.get("currency", ""), params.get("category", "")
    page = params.get("page", "1")
    if (set(params) - {"report", "month", "currency", "category", "attention", "page"}
            or any(len(values) != 1 for _, values in params.lists())
            or not re.fullmatch(r"(?:20[0-9]{2}|2100)-(?:0[1-9]|1[0-2])", month) or month > current
            or not re.fullmatch(r"[1-9][0-9]{0,7}", page)
            or ("currency" in params and currency not in CURRENCIES)
            or ("category" in params and (not currency or category not in _CATEGORIES))
            or ("attention" in params and params["attention"] != "1")):
        return HttpResponseBadRequest("请返回经营总览，重新选择月份和核对范围。")
    result = _review(request.user, month, today, int(page), currency, category, "attention" in params)
    query = {k: v for k, v in params.items() if k != "page"}
    query["month"] = month
    result.update(month=month, current=current, query=urlencode(query), currency=currency,
                  category=category, attention="attention" in params)
    return render(request, "enterprise_portal/trade.html", dict(
        title="现金流与支出核对", part="operations", today=today, cash_health=result))
