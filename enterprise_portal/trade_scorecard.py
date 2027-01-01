"""Owner-scoped supplier history. No implicit vendor aliases or automatic purchasing."""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, localcontext, ROUND_FLOOR
from itertools import groupby
from uuid import UUID

from django import forms
from django.db.models import Q
from django.utils import timezone

from .models import TradeStep, TradeContact
from .trade_buyer import buyer_boundary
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


PRESETS = {"price": (70, 30, 0, 0, 0), "quality": (30, 70, 0, 0, 0)}


class MatchForm(forms.Form):
    basis = forms.ChoiceField(label="本次要比较的采购需求")
    ceiling = forms.DecimalField(label="为保留利润可接受的整批到厂上限（元）", min_value=Decimal("0.01"),
                                 max_digits=20, decimal_places=2, required=False)

    preference = forms.ChoiceField(label="本单客户偏好", required=False, choices=(
        ("", "自定五项权重"), ("price", "价格敏感 · 成本 70 / 品质 30"),
        ("quality", "质量敏感 · 成本 30 / 品质 70")))
    batch_revenue = forms.DecimalField(label="同批销售净额（人民币元）", min_value=Decimal("0.01"),
                                       max_digits=20, decimal_places=2, required=False)
    other_costs = forms.DecimalField(label="同批其他全部成本（元，不含本批到厂成本）", min_value=0,
                                    max_digits=24, decimal_places=6, required=False)
    min_margin = forms.DecimalField(label="最低毛利率（%）", min_value=0, max_value=Decimal("99.9999"),
                                    max_digits=6, decimal_places=4, required=False)

    def __init__(self, offers, data):
        super().__init__(data, auto_id="match_%s")
        self.offers = {str(row.pk): row for row in offers}
        self.fields["basis"].choices = [(key, f'{row.details["item"]} · {row.details["need"]} '
            f'{row.details["unit"]} · 参考 {row.details["vendor"]} #{key}') for key,row in reversed(self.offers.items())]
        for (field, label), weight in zip(WEIGHTS.items(), (40, 30, 30, 0, 0)):
            self.fields[field] = forms.IntegerField(label=label+"权重", initial=weight, min_value=0, max_value=100,
                                                   required=not (data and data.get("preference") in PRESETS))

    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in (*self.fields, "revision", "action")):
            raise forms.ValidationError("比选字段重复，请重新核对。")
        preset = data.get("preference")
        if preset in PRESETS:
            data.update(zip(WEIGHTS, PRESETS[preset]))
        values = [data.get(k) for k in ("batch_revenue", "other_costs", "min_margin")]
        if any(v is not None for v in values) and None in values:
            raise forms.ValidationError("请同时填写销售净额、其他全部成本和最低毛利率；无其他成本请明确填 0。")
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


def _stars(offer, field, evidence):
    value = offer.get(field)
    if type(value) is int and 1 <= value <= 5 and str(offer.get(evidence) or "").strip():
        return value * 20
    return None


def _card_issues(offers, owner):
    """Only an explicit M5-01 directory link identifies a card. Never infer by label."""
    keys, issues = {}, {}
    for row in offers:
        if "supplier_card" in row.details:
            try:
                keys[row.pk] = UUID(str(row.details["supplier_card"]))
            except ValueError:
                issues[row.pk] = "供应商名录依据待核对"
    cards = TradeContact.objects.filter(owner=owner, kind="suppliers", pk__in=keys.values()).in_bulk()
    for row in offers:
        if row.pk not in keys:
            continue
        card = cards.get(keys[row.pk])
        if card and card.status == "暂停合作":
            issues[row.pk] = "名录已暂停合作，请另核备供"
        elif not card or card.version != row.details.get("supplier_version") or card.label != row.details["vendor"]:
            issues[row.pk] = "名录资料已变，请重新核实报价"
    return issues


def automatic(snapshot, history, owner):
    """Use the latest live offer for each supplier only within one current demand."""
    rows = snapshot["groups"]["offer"]
    boundary = buyer_boundary(snapshot["groups"], include_first=True)
    active = [r for r in rows if r.pk > boundary and not r.exclusion and
              r.details.get("design_id") == getattr(snapshot["items"].get(r.details["item"]), "pk", None)]
    if not active:
        return None, "暂无本客户的当前报价，请先核实供应商回复。"
    basis = active[-1]
    if any(r.details["item"] != basis.details["item"] or minimum_issue(r.details)
           or offer_comparison_issue(basis.details, r.details) for r in reversed(active)):
        return None, "有多种需求或计量依据尚未核实，请选参考报价后试算。"
    priorities = {r.details.get("priority") for r in active}
    preset = {"价格": "price", "品质": "quality"}.get(basis.details.get("priority"))
    if len(priorities) != 1 or not preset:
        return None, "客户关注点不同或需自定权重，请核实偏好后试算。"
    form = MatchForm(rows, {"basis": str(basis.pk), "preference": preset})
    if form.is_valid():
        return compare(snapshot, history, form, owner), ""
    return None, "请选参考报价后试算。"


def compare(snapshot, history, form, owner):
    with localcontext() as ctx:
        ctx.prec = 64
        return _compare(snapshot, history, form, owner)


def _compare(snapshot, history, form, owner):
    """Rank only comparable and eligible offers. Do not penalize missing history as zero."""
    weights = form.cleaned_data
    basis = form.offers[weights["basis"]].details
    code = basis["item"]
    current = getattr(snapshot["items"].get(code), "pk", None)
    boundary = buyer_boundary(snapshot["groups"], include_first=True)
    issues = _card_issues(form.offers.values(), owner)
    basis_issue = minimum_issue(basis)
    revenue = weights["batch_revenue"]
    allowance = None
    if revenue is not None:
        allowance = revenue * (100 - weights["min_margin"]) / 100 - weights["other_costs"]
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
        if not current or d.get("design_id") != current or basis.get("design_id") != current:
            reason = "请按当前版款式重新核实"
        elif row.pk < boundary or form.offers[weights["basis"]].pk < boundary:
            reason = "客户关联已变，请按当前客户重新核实"
        elif row.pk in issues:
            reason = reason or issues[row.pk]
        elif basis_issue:
            reason = reason or "参考报价：" + basis_issue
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
            elif allowance is not None and cost > allowance:
                reason = "达不到最低毛利率"
            elif weights["ceiling"] is not None and cost > weights["ceiling"]:
                reason = "超过整批到厂上限"
        scores = {
            "price_weight": Decimal(100),
            "quality_weight": record.quality,
            "delivery_weight": record.delivery,
            "design_weight": _stars(d, "design_stars", "novelty"),
            "response_weight": _stars(d, "response_stars", "reliability"),
        }
        missing = [label for k,label in WEIGHTS.items() if weights[k] and scores[k] is None]
        if not reason and missing:
            reason = "缺少依据：" + "、".join(missing)
        if reason:
            excluded.append((vendor, row.pk, reason))
        else:
            results.append(dict(vendor=vendor, key=row.pk, cost=cost, scores=scores,
                                novelty=d.get("novelty"), reliability=d.get("reliability")))
    if results:
        cheapest = min(r["cost"] for r in results)
        total = sum(weights[key] for key in WEIGHTS)
        for r in results:
            r["scores"]["price_weight"] = cheapest * 100 / r["cost"]
            r["points"] = sum(value * weights[k] for k,value in r["scores"].items() if weights[k]) / total
            if revenue is not None:
                profit = revenue - weights["other_costs"] - r["cost"]
                r["profit"] = format(profit, "f")
                r["margin"] = format((100 * profit / revenue).quantize(Decimal("0.0001"), rounding=ROUND_FLOOR), "f")
            r["cost_text"] = format(r["cost"], "f")
            r["profile"] = [(label, r["scores"][k], weights[k]) for k,label in WEIGHTS.items()]
            r["breakdown"] = [(label, r["scores"][k]) for k,label in WEIGHTS.items() if weights[k]]
        results.sort(key=lambda r: (-r["points"], r["cost"], r["vendor"]))
    winners = [r for r in results if r["points"] == results[0]["points"]]
    return dict(results=results, excluded=excluded, winners=winners, preference=weights["preference"],
                allowance=format(allowance, "f") if allowance is not None else None,
                ceiling=weights["ceiling"], basis=weights["basis"])
