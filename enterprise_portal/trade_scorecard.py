"""Owner-scoped supplier history. No implicit vendor aliases or automatic purchasing."""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import groupby

from django import forms
from django.db.models import Q
from django.utils import timezone

from .models import TradeStep
from .supplier_checks import offer_block, process_block, process_costs, process_requirements
from .trade_claims import supplier_followups
from .trade_inspection import credited_quantity
from .trade_logic import material_quantities
from .trade_units import arrival_issue, minimum_issue, offer_billable, offer_comparison_issue


@dataclass
class History:
    due: int = 0
    on_time: int = 0
    inspected: int = 0
    clean: int = 0
    pending: int = 0
    transferred: int = 0
    followups: list = field(default_factory=list)

    @property
    def delivery(self):
        return Decimal(100) * self.on_time / self.due if self.due else None

    @property
    def quality(self):
        return Decimal(100) * self.clean / self.inspected if self.inspected else None


def collect_order(history, rows, today):
    """One decision per confirmed material line, one initial inspection per physical lot."""
    items, materials, events = {}, {}, defaultdict(list)
    approved = False
    for kind, d in rows:
        if kind in ("design", "material", "proof"):
            approved = False
        if kind == "design":
            items[d["item"]] = d
        elif kind == "material":
            materials[d["material"]] = d
        elif kind == "review":
            approved = d["decision"] == "核对通过"
        elif kind == "stock" and d["day"] <= today:
            events[d["material"]].append(d)
    if not approved:
        return False
    for code, m in materials.items():
        stats = history.get(m["vendor"])
        if stats is None or m["item"] not in items:
            continue
        needed, _ = material_quantities(items[m["item"]]["qty"], m)
        deadline = m["arrival"]
        received = Decimal(0)
        on_time = Decimal(0)
        transferred = False
        seen = set()
        # A held first inspection consumes the quality sample, but no stock.
        credited_lots = set()
        for entry in events[code]:
            if entry["movement"] == "余料转入":
                transferred = True
            if entry["movement"] != "到货验收":
                continue
            quantity = credited_quantity(entry, credited_lots)
            received += quantity
            if entry["day"] <= deadline:
                on_time += quantity
            lot = (entry.get("lot") or "").casefold()
            if lot and lot in seen:
                continue
            seen.add(lot)
            stats.inspected += 1
            # Use the same acceptance decision as stock, including older incomplete lots.
            if quantity > 0 and not Decimal(str(entry["bad"])):
                stats.clean += 1
        if transferred:
            stats.transferred += 1
        elif deadline < today or received >= needed:
            stats.due += 1
            stats.on_time += int(on_time >= needed)
        else:
            stats.pending += 1
    return True


def _process_review_current(rows):
    """Before first receipt or scheduling, the reviewed factory costs must still match."""
    groups = defaultdict(list)
    for row in rows:
        if row.kind in ("stock", "plan"):
            return True
        groups[row.kind].append(row)
    designs = {r.details["item"]: r for r in groups["design"]}
    critical, _ = process_requirements(designs)
    if not critical:
        return True
    if not groups["review"]:
        return False
    for offer in groups["offer"]:
        d = offer.details
        if d["item"] in critical:
            offer.exclusion = offer_block(d, offer.order.due) or process_block(d, designs[d["item"]])
    verified = process_costs(critical, groups)
    reviewed = groups["review"][-1].details.get("process_costs")
    return critical.keys() == verified.keys() and reviewed == {code: v["cost"] for code, v in verified.items()}


def performance(order, vendors):
    history = {vendor: History() for vendor in sorted(set(vendors))}
    if not history:
        return history
    prior = TradeStep.objects.filter(order__owner_id=order.owner_id).exclude(order_id=order.pk)
    relevant = prior.filter(kind="material", details__vendor__in=list(history)).order_by().values("order_id")
    reviewed = prior.filter(kind="review", details__has_key="process_costs").order_by().values("order_id")
    claimed = prior.filter(kind="claim").order_by().values("order_id")
    records = prior.filter(
        Q(kind__in=("design", "proof", "material", "review", "stock", "claim"))
        | Q(kind__in=("pack", "lot_link", "complaint", "ship", "report"), order_id__in=claimed)
        | Q(kind__in=("labor", "offer", "cost", "plan"), order_id__in=reviewed),
        order_id__in=relevant,
    ).select_related("order").only("order__due", "order__number", "kind", "details").order_by("order_id", "pk")
    today = timezone.localdate().isoformat()
    for _, group in groupby(records.iterator(), key=lambda row: row.order_id):
        rows = list(group)
        if _process_review_current(rows) and collect_order(history, ((r.kind, r.details) for r in rows), today):
            for vendor, prompt in supplier_followups(rows, today):
                if vendor in history:
                    history[vendor].followups.append(prompt)
    for stats in history.values():
        stats.followups.sort(key=lambda d: d["deadline"] or "")
    return history


WEIGHTS = {
    "price_weight": "到厂成本", "quality_weight": "初验品质", "delivery_weight": "按期收齐",
    "design_weight": "设计上新", "response_weight": "配合度",
}


class MatchForm(forms.Form):
    basis = forms.ChoiceField(label="本次要比较的采购需求")
    ceiling = forms.DecimalField(label="为保留利润可接受的整批到厂上限（元）", min_value=Decimal("0.01"),
                                 max_digits=20, decimal_places=2, required=False)

    def __init__(self, offers, data):
        super().__init__(data, auto_id="match_%s")
        self.offers = {str(row.pk): row for row in offers}
        self.fields["basis"].choices = [(key, f'{row.details["item"]} · {row.details["need"]} '
            f'{row.details["unit"]} · 参考 {row.details["vendor"]} #{key}') for key,row in reversed(self.offers.items())]
        for (field, label), weight in zip(WEIGHTS.items(), (40, 30, 30, 0, 0)):
            self.fields[field] = forms.IntegerField(label=label+"权重", initial=weight, min_value=0, max_value=100)

    def clean(self):
        data = super().clean()
        if all(data.get(field) == 0 for field in WEIGHTS):
            raise forms.ValidationError("至少选一项关注点，把权重填成大于 0 的数。")
        return data


def _checked_batch_cost(d):
    if issue := minimum_issue(d):
        return None, issue
    from .trade_forms import SECTIONS

    fields = SECTIONS["offer"][1]
    basis = d.get("tax")
    if not fields["tax"].valid_value(basis) or arrival_issue(d):
        return None, "请核实税费、运费或补价"
    # Validate this historical row before adding its fees to a comparison.
    try:
        inbound = fields["inbound"].clean(d.get("inbound"))
        tax = fields["charge_tax"].clean(d.get("charge_tax"))
    except forms.ValidationError:
        return None, "到厂税运费待核对"
    if (inbound and "不含运" not in basis) or (tax and "不含税" not in basis):
        return None, "税运口径与另列费用不符，请核对"
    total = offer_billable(d) * Decimal(d["price"]) + sum(
        (Decimal(d.get("extra") or 0), inbound or 0, tax or 0))
    return total, ""


def batch_cost(d):
    return _checked_batch_cost(d)[0]


def compare(snapshot, history, form):
    """Rank only comparable and eligible offers. Do not penalize missing history as zero."""
    weights = form.cleaned_data
    basis = form.offers[weights["basis"]].details
    code = basis["item"]
    current = snapshot["items"][code].pk
    results, excluded = [], []
    seen = set()
    for row in reversed(form.offers.values()):
        d = row.details
        if d["item"] != code:
            continue
        vendor = d["vendor"]
        record = history[vendor]
        cost, cost_issue = _checked_batch_cost(d)
        reason = row.exclusion
        if d.get("design_id") != current:
            reason = "请按当前版款式重新核实"
        elif cost_issue and not str(d.get("unit") or "").strip():
            reason = reason or cost_issue
        elif issue := offer_comparison_issue(basis, d):
            reason = reason or issue
        elif vendor in seen:
            reason = "同厂同一需求已有更新的回复"
        else:
            seen.add(vendor)
        if not reason:
            if d.get("sample_status") != "passed" or d.get("delivery_status") != "possible":
                reason = "请核实样品与交期"
            elif cost is None:
                reason = cost_issue
            elif weights["ceiling"] is not None and cost > weights["ceiling"]:
                reason = "超过整批到厂上限"
        scores = {
            "price_weight": Decimal(100),
            "quality_weight": record.quality,
            "delivery_weight": record.delivery,
            "design_weight": d.get("design_stars") and d["design_stars"] * 20,
            "response_weight": d.get("response_stars") and d["response_stars"] * 20,
        }
        missing = [label for k,label in WEIGHTS.items() if weights[k] and scores[k] is None]
        if not reason and missing:
            reason = "缺少依据：" + "、".join(missing)
        if reason:
            excluded.append((vendor, row.pk, reason))
        else:
            results.append(dict(vendor=vendor, key=row.pk, cost=cost, scores=scores))
    if results:
        cheapest = min(r["cost"] for r in results)
        total = sum(weights[key] for key in WEIGHTS)
        for r in results:
            r["scores"]["price_weight"] = cheapest * 100 / r["cost"]
            r["points"] = sum(value * weights[k] for k,value in r["scores"].items() if weights[k]) / total
            r["breakdown"] = [(label, r["scores"][k]) for k,label in WEIGHTS.items() if weights[k]]
        results.sort(key=lambda r: (-r["points"], r["cost"], r["vendor"]))
    return dict(results=results, excluded=excluded)
