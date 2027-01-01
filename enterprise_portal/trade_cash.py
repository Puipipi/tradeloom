"""Owner-only forecast in one currency. A trial never posts a payment."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP, localcontext
from itertools import chain, groupby
import re

from django import forms
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .trade_logic import contract_total
from .trade_payment_check import valid_payment
from .trade_payables import obligations
from .trade_forms import CURRENCIES, choices, date as trade_date, number, text


_CURRENCY_LABELS = {
    **{code: code for code in CURRENCIES}, "RMB": "CNY", "人民币": "CNY", "美元": "USD",
    "欧元": "EUR", "英镑": "GBP", "港元": "HKD", "港币": "HKD", "日元": "JPY",
    "澳元": "AUD", "加元": "CAD", "瑞士法郎": "CHF", "新西兰元": "NZD", "新加坡元": "SGD",
    "阿联酋迪拉姆": "AED", "俄罗斯卢布": "RUB", "墨西哥比索": "MXN", "印度卢比": "INR",
}
_CURRENCY_TAG = re.compile(r"(?<![A-Z0-9_])(?:" + "|".join(_CURRENCY_LABELS) + r")(?![A-Z0-9_])")
_FULLWIDTH = str.maketrans({c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)})


def _currency_marker(label, match):
    start, end = match.span()
    if start == 0 or end == len(label):
        return True
    # In a Chinese settlement phrase both sides can touch the currency name.
    # Require both cues so ordinary words like 增加元件 do not signal CAD.
    if (not match[0].isascii() and label[:start].rstrip().endswith(("按", "以", "用"))
            and label[end:].lstrip().startswith(("计价", "结算", "支付", "付款"))):
        return True
    # Within a note, avoid fragments of words and item codes such as A-USD-01.
    left, right = label[start - 1], label[end]
    def boundary(char, separators):
        # Chinese notes often omit spaces around a three-letter currency code.
        return char.isspace() or char in separators or (match[0].isascii() and "一" <= char <= "鿿")
    return boundary(left, "([【{,:;、") and boundary(right, ")]】},:;、。")


class ReceiptTrial(forms.Form):
    CHANNELS = (("a", "甲"), ("b", "乙"))
    principal = number("本次收款（订单币种）", minimum="0.000001")
    target = number("希望至少到账（元）", required=False)
    rate_a = number("甲 · 汇率", minimum="0.000001")
    pct_a = number("甲 · 手续费（%）", max_value="99.999999", initial=0)
    fixed_a = number("甲 · 固定扣费（元）", initial=0)
    rate_b = number("乙 · 汇率", minimum="0.000001")
    pct_b = number("乙 · 手续费（%）", max_value="99.999999", initial=0)
    fixed_b = number("乙 · 固定扣费（元）", initial=0)

    def __init__(self, data, *, order, balance, owner):
        from .owner_sku_rates import MARKETS
        self.currency = order.currency
        self.today = timezone.localdate()
        self.reference = None
        initial = {"principal": balance} if balance is not None and balance > 0 else {}
        if self.currency == "CNY":
            initial.update(rate_a=1, rate_b=1)
        else:
            market = next((k for k, (_, code) in MARKETS.items() if code == self.currency), None)
            if market:
                self.reference = owner.sku_market_rates.filter(
                    market=market, hs_code="", rate__gt=0, observed__lte=self.today).first()
                if self.reference:
                    initial.update(rate_a=self.reference.rate, rate_b=self.reference.rate)
        super().__init__(data, initial=initial)
        if self.currency != "CNY":
            self.extra_title = "手工报价来源与汇率有效期"
            self.extra_note = "按渠道填写来源和报价日。有明确期限时再填起止日，含首尾两天。请勿填写账号。"
            self.extra_names = []
            for key, name in self.CHANNELS:
                field = self.fields["rate_"+key]
                field.error_messages["required"] = f"请手工填写{name}的汇率，每 1 {self.currency} 可兑多少人民币。"
                fields = {
                    "fx_source_"+key: text(name+" · 渠道来源", size=80, required=False),
                    "fx_quoted_"+key: trade_date(name+" · 报价日", required=False),
                    "fx_from_"+key: trade_date(name+" · 生效日", required=False),
                    "fx_until_"+key: trade_date(name+" · 截止日", required=False),
                }
                self.fields.update(fields)
                self.extra_names.extend(fields)
            self.extra_inputs = [self[field] for field in self.extra_names]
            self.extra_open = any(field.value() for field in self.extra_inputs)

    def _rate_basis(self, key, name):
        # A saved observation is never evidence of a channel's validity period.
        data = self.cleaned_data
        source, quoted = data["fx_source_"+key], data["fx_quoted_"+key]
        start, end = data["fx_from_"+key], data["fx_until_"+key]
        if not any((source, quoted, start, end)):
            return None
        if not source or not quoted:
            self.add_error(("fx_source_" if not source else "fx_quoted_")+key, "请填写渠道来源和报价日。")
        elif quoted > self.today:
            self.add_error("fx_quoted_"+key, "报价日不能晚于今天。")
        if bool(start) != bool(end):
            self.add_error(("fx_from_" if not start else "fx_until_")+key, "请同时填写生效日和截止日。")
        elif start:
            if end < start:
                self.add_error("fx_until_"+key, "截止日不能早于生效日。")
            elif end < self.today:
                self.add_error("fx_until_"+key, f"{name}的汇率已过期，请向渠道重新询价并更新汇率及日期。")
            elif start > self.today:
                self.add_error("fx_from_"+key, f"{name}的汇率尚未生效，请核对日期或改用今天的报价。")
        return dict(source=source, quoted=quoted, start=start, end=end)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        bases = {}
        if self.currency != "CNY":
            bases = {key: self._rate_basis(key, name) for key, name in self.CHANNELS}
            if self.errors:
                return data
        self.rows = []
        with localcontext() as precision:
            precision.prec = 64
            for key, name in self.CHANNELS:
                rate, fixed = data["rate_"+key], data["fixed_"+key]
                if self.currency == "CNY" and rate != 1:
                    self.add_error("rate_"+key, "人民币收款汇率请填 1。")
                    continue
                gross = data["principal"] * rate
                retained = data["principal"] * (1 - data["pct_"+key] / 100)
                net = retained * rate - fixed
                if net < 0:
                    self.add_error("fixed_"+key, "扣费超过收款金额，请核对单位。")
                    continue
                target = data["target"]
                floor, out_of_range = None, False
                if target is not None and self.currency != "CNY":
                    # A half-cent tie rounds up to the first whole cent meeting the target.
                    credited = target.quantize(Decimal("0.01"), rounding=ROUND_CEILING)
                    minimum_net = max(Decimal(0), credited - Decimal("0.005"))
                    field = self.fields["rate_"+key]
                    threshold = ((minimum_net + fixed) / retained).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
                    out_of_range = threshold > field.max_value
                    if not out_of_range:
                        floor = max(field.min_value, threshold)
                net = net.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                gross = gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                self.rows.append(dict(name=name, basis=bases.get(key), gross=gross, fee=gross-net, net=net, floor=floor, out_of_range=out_of_range,
                                      below=target is not None and net < target))
            if not self.errors:
                diff = self.rows[0]["net"] - self.rows[1]["net"]
                self.result = ("甲" if diff > 0 else "乙") + f"多到账 {abs(diff):.2f} 元" if diff else "两种方式到账相同"
        return data


class CashPlan(forms.Form):
    currency = choices("试算币种", " ".join(CURRENCIES))
    opening = number("当前可用余额（含已收付）", minimum=-999999999)
    expenses = forms.CharField(label="未来支出（选填，每行填日期 金额 用途）", required=False,
                               max_length=6000, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = timezone.localdate()
        self.fields["expenses"].widget.attrs["placeholder"] = f"{self.today + timedelta(days=7)} 1200 房租"

    def clean_expenses(self):
        rows = []
        for i, line in enumerate(self.cleaned_data["expenses"].splitlines(), 1):
            if not line.strip():
                continue
            try:
                day, amount, note = line.split(maxsplit=2)
                day = date.fromisoformat(day)
            except ValueError:
                raise forms.ValidationError(f"第 {i} 行请按 年-月-日 金额 用途 填写。")
            if not self.today <= day <= self.today + timedelta(days=90):
                raise forms.ValidationError(f"第 {i} 行日期须在今天至第 90 天内。")
            if not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,6})?", amount) or Decimal(amount) <= 0:
                raise forms.ValidationError(f"第 {i} 行金额须大于零，最多 9 位整数、6 位小数。")
            # A pasted currency after the amount otherwise becomes part of the note.
            # Keep the original text and avoid guessing currencies from ambiguous symbols.
            currency = self.cleaned_data.get("currency")
            label = note.translate(_FULLWIDTH).upper().strip().strip("()[]【】").strip()
            if currency and any(_CURRENCY_LABELS[m[0]] != currency for m in _CURRENCY_TAG.finditer(label)
                                if _currency_marker(label, m)):
                raise forms.ValidationError(f"第 {i} 行币种与试算币种 {currency} 不一致，请按币种分开试算。")
            rows.append((day, Decimal(amount), note))
        return rows


def installments(contract, net, *, balance=None):
    """Cap deposit-first scheduling at the already adjusted amount still collectible."""
    if net is None:
        return
    if balance is None:
        total = contract_total(contract)
        if total is None:
            return
        balance = total - net
    unpaid = max(balance, 0)
    deposit=min(unpaid,max(Decimal(str(contract["deposit"]))-net,0)) if contract.get("deposit_date") else 0
    if deposit:
        yield date.fromisoformat(contract["deposit_date"]),deposit,"定金"
    if unpaid>deposit:
        yield date.fromisoformat(contract["balance_date"]),unpaid-deposit,"尾款"


def payable_hold(snapshot, pair=None):
    held = snapshot.get("adjustments", {}).get("ap_hold", ())
    bills = snapshot["obligations"]
    if pair is None:
        return bool(held or any(b.get("adjustment_hold") for b in bills.values()))
    return "*" in held or pair in held or bool(bills[pair].get("adjustment_hold"))


def _cash_rows(user, rows, cache, uncertain):
    """Stream ordinary history. Share one version-checked native snapshot per tracked order."""
    from .trade_logic import state

    values = rows.order_by("order_id", "pk").values_list(
        "order_id", "order__number", "kind", "details", "order__erp_tracking__version",
        "order__erp_tracking__connection__revision", "order__revision")
    for oid, steps in groupby(values.iterator(), key=lambda row: row[0]):
        first = next(steps)
        ref, stamp = first[1], first[4:]
        if not stamp or stamp[0] is None:
            if oid in cache:
                uncertain.add(oid)
                continue
            yield oid, ref, chain((first,), steps), None
            continue
        if oid not in cache:
            current = TradeOrder.objects.filter(
                owner=user, pk=oid, erp_tracking__connection__owner=user, erp_tracking__version=stamp[0],
                erp_tracking__connection__revision=stamp[1], revision=stamp[2])
            order = current.first()
            if not order:
                uncertain.add(oid)
                continue
            snap = state(order)
            if not current.exists():
                uncertain.add(oid)
                continue
            # Keep only the report fields, never the complete production history.
            cache[oid] = stamp, {k: snap[k] for k in (
                "paid", "contract", "balance", "payment_issue", "obligations", "adjustments") if k in snap}
        seen, snapshot = cache[oid]
        if stamp != seen:
            uncertain.add(oid)
            continue
        yield oid, ref, (), snapshot


def receivables(user, currency, *, incomplete=None, _cache=None, _uncertain=None):
    cache = {} if _cache is None else _cache
    uncertain = set() if _uncertain is None else _uncertain
    rows = TradeStep.objects.filter(order__owner=user, order__currency=currency,
                                    kind__in=["contract", "payment"])
    for order_id, number_ref, steps, snapshot in _cash_rows(user, rows, cache, uncertain):
        contract, net = None, Decimal(0)
        balance = None
        for _, _, kind, data, *_ in steps:
            if kind == "contract":
                contract = data
            elif not valid_payment(data):
                net = None
            elif net is not None and data["direction"] == "客户到账":
                net += Decimal(str(data["amount"]))
            elif net is not None and data["direction"] == "客户退款":
                net -= Decimal(str(data["amount"]))
        if snapshot is not None:
            contract, net, balance = snapshot["contract"], snapshot["paid"], snapshot["balance"]
            if snapshot.get("adjustments", {}).get("ar_hold"):
                uncertain.add(order_id)
                continue
        if not contract:
            continue
        if snapshot is None:
            total = contract_total(contract)
            balance = total - net if total is not None and net is not None else None
        if net is None or balance is None or (snapshot is not None and snapshot["payment_issue"]):
            if incomplete is not None:
                incomplete.add(order_id)
            continue
        for day,amount,name in installments(contract, net, balance=balance):
            yield day, amount, number_ref + " · " + name, order_id
    if incomplete is not None:
        incomplete.update(uncertain)


def supplier_schedule(user, *, incomplete=None, _cache=None):
    cache = {} if _cache is None else _cache
    uncertain = set() if incomplete is None else incomplete
    signed = TradeStep.objects.filter(order__owner=user, kind="payable").values("order_id")
    rows = TradeStep.objects.filter(order_id__in=signed, kind__in=["payable", "stock", "settle"])
    for order_id, ref, steps, snapshot in _cash_rows(user, rows, cache, uncertain):
        if snapshot is None:
            grouped = defaultdict(list)
            for _, _, kind, details, *_ in steps:
                grouped[kind].append(details)
            links = {d["transaction_ref"]: d for d in grouped["settle"]}
            bills = obligations(grouped["payable"], grouped["stock"], links)
        else:
            bills = snapshot["obligations"]
            if payable_hold(snapshot):
                uncertain.add(order_id)
        for pair, bill in bills.items():
            if snapshot is not None and payable_hold(snapshot, pair):
                continue
            label = ref + " · " + bill["label"]
            if bill["advance_open"]:
                yield date.fromisoformat(bill["advance_due"]), bill["advance_open"], label + " · 采购定金", order_id
            if bill["balance_open"]:
                yield bill["due"], bill["balance_open"], label + " · 采购尾款", order_id


def forecast(user, today, currency, opening, expenses):
    cache, uncertain = {}, set()
    daily = defaultdict(lambda: [Decimal(0), Decimal(0)])
    details, periods = [], []
    overdue = income = outgo = late_payable = pending = Decimal(0)
    undated = []
    if currency == "CNY":
        for day, amount, label, order_id in supplier_schedule(user, incomplete=uncertain, _cache=cache):
            if day is None:
                pending += amount
                undated.append((label, amount, order_id))
            elif day <= today + timedelta(days=90):
                if day < today:
                    late_payable += amount
                daily[max(day, today)][1] += amount
                details.append((day, label, -amount, order_id))
    incomplete = set()
    for day, amount, label, order_id in receivables(
            user, currency, incomplete=incomplete, _cache=cache, _uncertain=uncertain):
        if day > today + timedelta(days=90):
            continue
        if day < today:
            overdue += amount
        else:
            daily[day][0] += amount
        details.append((day, label, amount, order_id))
    if incomplete:
        result = dict(currency=currency, periods=[], incomplete=len(incomplete))
        if uncertain:
            result["adjustment_incomplete"] = len(uncertain)
        return result
    for day, amount, note in expenses:
        daily[day][1] += amount
        details.append((day, note, -amount, None))
    lowest, low_day = opening, today
    for horizon in (30, 60, 90):
        end = today + timedelta(days=horizon)
        for day in sorted(d for d in daily if d <= end):
            received, spent = daily.pop(day)
            income += received
            outgo += spent
            opening += received - spent
            if opening < lowest:
                lowest, low_day = opening, day
        periods.append(dict(horizon=horizon, end=end, income=income, outgo=outgo, balance=opening,
                            low=lowest, low_day=low_day, gap=max(-lowest, 0)))
    return dict(currency=currency, periods=periods, overdue=overdue, late_payable=late_payable,
                pending=pending, undated=undated,
                details=sorted(details, key=lambda row: row[0]))
