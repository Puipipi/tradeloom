"""Acquisition trials: one inquiry per order with a lead, first signed order per buyer."""
from collections import Counter, defaultdict, deque
from decimal import Decimal, ROUND_HALF_UP
from unicodedata import normalize

from django import forms
from django.utils import timezone

from .models import TradeStep
from .trade_forms import SECTIONS, date, number
from .trade_units import _FULLWIDTH


_UNKNOWN = "未登记来源"


def _month():
    return timezone.localdate().replace(day=1)


class ChannelTrial(forms.Form):
    start = date("起始日")
    end = date("截止日", today=True)
    channel = forms.ChoiceField(label="费用所属渠道", choices=SECTIONS["lead"][1]["channel"].choices)
    spend = number("期间获客费用合计（元）", required=False)
    contribution = number("扣获客费前的期间收益（元）", minimum=-999999999, required=False)

    def __init__(self, data=None):
        super().__init__(data, initial={"start": _month(), "channel": "展会"})
        self.today = timezone.localdate()

    def clean(self):
        fields = super().clean()
        if fields.get("start") and fields.get("end") and not fields["start"] <= fields["end"] <= self.today:
            raise forms.ValidationError("起始日不能晚于截止日，截止日不能晚于今天。")
        if fields.get("contribution") is not None and fields.get("spend") is None:
            self.add_error("spend", "请补填同一渠道、同一期间的获客费用。")
        return fields


def _divide(amount, count):
    if count:
        return (Decimal(amount) / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def buyer_choices(user):
    from workbench.models import Customer
    from .policy import capability_policy
    if not user or not capability_policy(user)["customer_insights"]:
        return []
    return [(key, f"{name} · {key[-8:]}") for key, name in
            Customer.objects.filter(merged_into__isnull=True).values_list("pk", "display_name")]


def _current_buyers(selected):
    """Resolve only explicit buyer links, including later confirmed merges."""
    from workbench.models import Customer
    parents = {}
    pending = set(selected)
    while pending:
        level = dict(Customer.objects.filter(pk__in=pending).values_list("pk", "merged_into_id"))
        parents.update(level)
        pending = {parent for parent in level.values() if parent and parent not in parents}
    resolved = {}
    for key in selected:
        current, seen = key, set()
        while current in parents and current not in seen:
            if not parents[current]:
                resolved[key] = current
                break
            seen.add(current)
            current = parents[current]
    return resolved


_REASONS = {
    "linked": "计入 · 已关联档案",
    "labels": "暂计 · 未关联简称",
    "repeat_link": "未另计 · 档案已有签约单",
    "repeat_label": "未另计 · 简称已有签约单",
    "returning": "未另计 · 签约前已标老客",
    "missing": "未计 · 缺少客户简称",
    "unresolved": "未计 · 档案待核对",
}


def _buyer_basis(counts, examples, summary, channel):
    """Reconcile first contracts in this period, independently of the inquiry cohort."""
    groups = []
    totals = Counter()
    for name, reasons in sorted(counts.items()):
        totals.update(reasons)
        orders = list(reversed(examples[name]))
        signed = sum(reasons.values())
        excluded = [dict(reason=text, count=reasons[key]) for key, text in _REASONS.items()
                    if key not in ("linked", "labels") and reasons[key]]
        groups.append(dict(name=name, signed=signed, orders=orders, omitted=signed - len(orders),
                           linked=reasons["linked"], labels=reasons["labels"], reasons=excluded,
                           excluded=signed - reasons["linked"] - reasons["labels"]))
    # Leave the original report rows intact for callers that consume cohort statistics.
    rows = [dict(row, linked=counts[row["name"]]["linked"], labels=counts[row["name"]]["labels"])
            for row in summary]
    return dict(groups=groups, rows=rows, signed=sum(totals.values()),
                pending=counts[channel]["missing"] + counts[channel]["unresolved"],
                linked=totals["linked"], labels=totals["labels"],
                total=totals["linked"] + totals["labels"],
                mixed=bool((totals["linked"] or totals["repeat_link"]) and
                           (totals["labels"] or totals["repeat_label"])))


def channel_report(owner, start, end, channel="展会", spend=None, contribution=None):
    # Include earlier contracts to exclude repeat buyers from today's acquisitions.
    rows = (TradeStep.objects.filter(order__owner=owner, kind__in=("lead", "contract"), created__date__lte=end)
            .order_by("created", "pk")
            .values_list("order_id", "order__customer", "kind", "created", "details__channel", "details__stage",
                         "details__buyer_record", "order__number"))
    selected = {}
    sources, signed, buyers, returning = {}, {}, set(), set()
    inquiries, converted, new = Counter(), Counter(), Counter()
    counts = defaultdict(Counter)
    examples = defaultdict(lambda: deque(maxlen=20))

    def explain(channel_name, order_id, number, reason):
        counts[channel_name][reason] += 1
        examples[channel_name].append(dict(id=str(order_id), number=number, reason=_REASONS[reason]))

    for order_id, name, kind, stamp, source, stage, record, number in rows.iterator():
        day = timezone.localdate(stamp)
        if kind == "lead":
            if order_id not in signed and record == "unlink":
                selected.pop(order_id, None)
            elif order_id not in signed and isinstance(record, str) and record:
                selected[order_id] = record
            source = (source.strip() if isinstance(source, str) else "") or _UNKNOWN
            # A returning-buyer marker before signing affects CAC, never first-source credit.
            maintenance = isinstance(stage, str) and stage.strip() == "老客维护"
            if order_id not in signed and (source == "老客户" or maintenance):
                returning.add(order_id)
            if order_id not in sources:
                # Never attribute a missing first source to a later follow-up.
                sources[order_id] = (source, day)
                if day >= start:
                    inquiries[source] += 1
            continue
        if order_id in signed:
            continue
        # A first follow-up logged after signing still counts in the inquiry
        # cohort but cannot retroactively supply the acquisition channel.
        first = sources.get(order_id)
        signed[order_id] = (day, name, first[0] if first else _UNKNOWN, number)
    current = _current_buyers({selected[order] for order in signed if order in selected})
    unresolved = 0
    for order_id, (day, name, signed_channel, number) in signed.items():
        original = sources.get(order_id)
        # Width, case and whitespace are presentation variants. Keep ² distinct from 2.
        key = normalize("NFC", " ".join(name.split()).translate(_FULLWIDTH)).casefold()
        if original and original[1] >= start:
            converted[original[0]] += 1
        if order_id in selected:
            linked = current.get(selected[order_id])
            if linked is None:
                unresolved += 1
                if day >= start:
                    explain(signed_channel, order_id, number, "unresolved")
                continue
            key = ("customer", linked)
        if day >= start and key and key not in buyers and order_id not in returning:
            new[signed_channel] += 1
            reason = "linked" if order_id in selected else "labels"
        elif not key:
            reason = "missing"
        elif order_id in returning:
            reason = "returning"
        else:
            reason = "repeat_link" if order_id in selected else "repeat_label"
        if day >= start:
            explain(signed_channel, order_id, number, reason)
        buyers.add(key)
    summary = [dict(name=k, inquiries=inquiries[k], converted=converted[k], new=new[k],
                    rate=_divide(converted[k]*100, inquiries[k]))
               for k in sorted(set(inquiries) | set(new) | {channel})]
    result = dict(rows=summary, channel=channel, start=start, end=end, basis=_buyer_basis(counts, examples, summary, channel))
    if unresolved:
        result["unresolved"] = unresolved
    if spend is not None:
        result.update(spend=spend, acquired=new[channel], cost=_divide(spend, new[channel]))
        if contribution is not None:
            profit = contribution - spend
            result.update(profit=profit, roi=_divide(profit * 100, spend))
    return result
