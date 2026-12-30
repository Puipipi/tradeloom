"""Reprice an order without mutating the original offer or creating drafts."""
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP, localcontext
from functools import cached_property
from uuid import UUID

from django import forms
from django.db.models import Case, When, prefetch_related_objects

from .trade_forms import ExplicitCheck, SECTIONS, number
from .trade_logic import checked_arrival_fees, state
from .trade_units import minimum_issue, offer_billable


class PurchaseTaxTrial(forms.Form):
    """Compare one batch of goods only. Never treat an unverified refund as income."""
    base_quote = number("甲 · 不含税报价总额（元）", 0.01)
    invoiced = number("乙 · 含税应付总额（元）", 0.01)
    net_basis = number("乙 · 专票不含税金额（元）", 0.01)
    refund_pct = number("乙 · 已核实的退税率 %（如 9% 填 9）", max_value=100, required=False)
    refund_checked = forms.BooleanField(widget=ExplicitCheck, required=False, label="已核对免退税资格、发票、商品及出口日期适用税率")

    def clean(self):
        d = super().clean()
        for k in ("base_quote", "invoiced", "net_basis"):
            if k in d and d[k] != d[k].quantize(Decimal("0.01")):
                self.add_error(k, "整批金额请精确到分。")
        if self.errors:
            return d
        tax = d["invoiced"] - d["net_basis"]
        if tax < 0:
            self.add_error("net_basis", "专票不含税金额不能大于含税总额。")
            return d
        refund = None
        if d["refund_checked"]:
            if d["refund_pct"] is None:
                self.add_error("refund_pct", "请填核实后的退税率。确认为零时填 0。")
                return d
            refund = (d["net_basis"] * d["refund_pct"] / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if refund > tax:
                self.add_error("refund_pct", "试算金额超过本批票面税额，请核对金额、税率和适用办法。")
                return d
        payable = d["invoiced"]
        net = payable if refund is None else payable - refund
        self.result = {"cash": payable, "tax": tax, "refund": refund, "net": net,
                       "difference": net - d["base_quote"], "cash_gap": payable - d["base_quote"]}
        return d


class TrialOrders(forms.ModelMultipleChoiceField):
    def label_from_instance(self, order):
        return f"{order.number} · {order.currency}"


class PriceTrial(forms.Form):
    material_change = number("原材料涨跌 %", -100, initial=0)
    delivery_change = number("运输和报关费用涨跌 %", -100, initial=0)
    new_rate = number("每单位收款币种折人民币（留空用各款原汇率）", .000001, required=False)
    floor = number("毛利警戒线 %（留空按各款目标）", -100, max_value=100, required=False)
    price_basis = forms.ChoiceField(label="固定哪个售价看毛利", choices=[
        ("suggested", "原测算建议价"), ("historic", "历史成交价")])

    trial_orders = TrialOrders(label="只试算勾选的订单（至少两单）", required=False, queryset=None,
                               widget=forms.CheckboxSelectMultiple,
                               error_messages={"invalid_choice": "所选订单不可用，请重新选择。"})
    trial_search = forms.CharField(label="按订单号查找", max_length=80, required=False)
    extra_names = ("trial_orders", "trial_search")
    suggestion_limit = 60

    def __init__(self, data=None, *, orders, current):
        super().__init__(data)
        self.current = current
        self.looking_up = self.data.get("action") == "price_lookup"
        # Validation always uses the entire owner queryset. Only the widget is bounded.
        field = self.fields["trial_orders"]
        field.queryset = orders.only("number", "currency", "due", "carton_limit", "market")
        field.widget.choices = ()

    @cached_property
    def picker(self):
        field = self.fields["trial_orders"]
        orders = field.queryset.only("number", "currency")
        selected = ()
        query = ""
        if self.is_bound:
            if self.has_error("trial_orders"):
                # A malformed, unavailable or repeated ID invalidates the whole trial.
                # Recover only still-owned checked options for correction, never for calculation.
                ids = set()
                for raw in self["trial_orders"].data or ():
                    try:
                        ids.add(UUID(str(raw)))
                    except ValueError:
                        continue
                selected = orders.filter(pk__in=ids)
            else:
                selected = self.cleaned_data["trial_orders"]
            query = self.cleaned_data.get("trial_search")
        limit = self.suggestion_limit
        if query is None:
            rows = []
        elif query:
            exact = Case(When(number=query, then=0), default=1)
            rows = list(orders.filter(number__icontains=query).order_by(exact, "-updated", "number")[:limit + 1])
        else:
            rows = [self.current, *orders.exclude(pk=self.current.pk)[:limit]]
        options = {str(order.pk): field.label_from_instance(order) for order in selected}
        for order in rows[:limit]:
            options.setdefault(str(order.pk), field.label_from_instance(order))
        field.widget.choices = list(options.items())
        return {"field": self["trial_orders"], "more": len(rows) > limit, "limit": limit,
                "empty": bool(query) and not rows}

    def clean(self):
        data = super().clean()
        selected = data.get("trial_orders")
        if self.errors or not selected:
            return data
        if (not self.looking_up and len(selected) < 2) or len(selected) != len(self["trial_orders"].data):
            self.add_error("trial_orders", "请勾选至少两个不同订单，每单只选一次。")
            return data
        if hasattr(self.data, "getlist") and any(
                len(self.data.getlist(key)) > 1 for key in self.fields if key != "trial_orders"):
            raise forms.ValidationError("每项试算条件只能填写一次。")
        currencies = {order.currency for order in selected}
        if data["new_rate"] is not None:
            if len(currencies) > 1:
                self.add_error("new_rate", "多币种不能共用一个汇率。请留空，或按币种分开试算。")
            elif currencies == {"CNY"} and data["new_rate"] != 1:
                self.add_error("new_rate", "人民币结算时汇率应为 1。")
        return data


def _cost_inputs(details, historic):
    """Keep an incomplete historical cost from invalidating other styles."""
    keys = ("qty", "margin", "unit_cost", "exchange", "usage", "loss", "freight", "customs")
    if details.get("cost_cny") not in (None, ""):
        keys += ("cost_cny",)
    if historic and details.get("old") not in (None, ""):
        keys += ("old",)
    try:
        amounts = {key: Decimal(details[key]) for key in keys}
    except (KeyError, TypeError, InvalidOperation):
        return None
    if any(not value.is_finite() or value < 0 for value in amounts.values()):
        return None
    if amounts["margin"] >= 100 or amounts.get("cost_cny") == 0:
        return None
    if not all(amounts[key] for key in ("qty", "exchange", "usage", "unit_cost")):
        return None
    return amounts


def _consistent_unit_cost(amounts):
    # Match the original writer before applying any trial exchange rate.
    if "cost_cny" not in amounts:
        return True  # Older estimates only have the rounded unit cost.
    try:
        foreign = amounts["cost_cny"] / amounts["exchange"]
        return amounts["unit_cost"] == foreign.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)
    except InvalidOperation:
        return False


def checked_cost_basis(details, offer, design, *, currency, historic=False):
    """Validate the stored cost before trial, handoff or material prefill. Never apply a trial rate."""
    if not design or offer.get("item") != details.get("item"):
        raise forms.ValidationError("请核对款式与供应商报价，重新测算。")
    if issue := minimum_issue(offer):
        raise forms.ValidationError(issue)
    fields = SECTIONS["offer"][1]
    pieces = SECTIONS["design"][1]["qty"].clean(design.details.get("qty"))
    need = fields["need"].clean(offer.get("need"))
    price_cny = fields["price"].clean(offer.get("price"))
    tax, inbound = checked_arrival_fees(offer)
    mode = details.get("arrival_costs")
    allowed_modes = ("include", "included") if inbound or tax else (None, "")
    if mode not in allowed_modes:
        raise forms.ValidationError("请核对供应商另列税运费及带入方式，重新测算")
    amounts = _cost_inputs(details, historic)
    if amounts is None:
        raise forms.ValidationError("原测算的成本或计价依据不完整，请重新测算")
    if currency == "CNY" and amounts["exchange"] != 1:
        raise forms.ValidationError("请核对原测算汇率，人民币结算时汇率应为 1。")
    if not _consistent_unit_cost(amounts):
        raise forms.ValidationError("原测算的人民币成本、汇率与单件成本不一致，请重新测算")
    if historic and not amounts.get("old"):
        raise forms.ValidationError("缺历史成交价")
    with localcontext() as ctx:
        ctx.prec = 64
        use = (amounts["qty"] * amounts["usage"] * (1 + amounts["loss"]/100)).quantize(
            Decimal("0.000001"), rounding=ROUND_CEILING)
    if amounts["qty"] != pieces or use != need:
        raise forms.ValidationError("款式数量或计入损耗后的用量与原询价不符，请重新测算")
    if "roll_basis" in details or "roll_trace" in details:
        from .trade_roll_cost import check_saved
        check_saved(details, offer, design.details, tax + inbound if mode == "include" else Decimal(0))
    return amounts, price_cny, inbound if mode == "include" else Decimal(0)


def trial(snapshot, values, *, currency):
    historic = values["price_basis"] == "historic"
    latest = {r.details["item"]: r for r in snapshot["firm_costs"]}
    offers = {str(r.pk): r for r in snapshot["groups"]["offer"]}
    updated = {r.details["item"]: r.pk for r in snapshot["rows"] if r.kind in ("design", "labor", "offer")}
    lines = []
    for item, design in snapshot["items"].items():
        line = dict(item=item, name=design.details["name"])
        lines.append(line)
        source = latest.get(item)
        if not source:
            line["issue"] = "缺实报测算"
            continue
        d = source.details
        offer = offers.get(str(d.get("offer")))
        if not offer or offer.exclusion or offer.details.get("item") != item or updated.get(item, 0) > source.pk:
            line["issue"] = "款式、工时或供应商报价有变，请重新测算"
            continue
        try:
            amounts, price_cny, inbound = checked_cost_basis(
                d, offer.details, design, currency=currency, historic=historic)
        except forms.ValidationError as exc:
            line["issue"] = exc.messages[0]
            continue
        with localcontext() as ctx:
            ctx.prec = 64
            qty = amounts["qty"]
            margin = amounts["margin"]
            original = amounts["unit_cost"]
            old_rate = amounts["exchange"]
            rate = values["new_rate"] or old_rate
            step = Decimal("0.0001")
            price = (amounts["old"] if historic else
                     (original / (1 - margin/100)).quantize(step, rounding=ROUND_CEILING))
            if price <= 0:
                line["issue"] = "待核对原售价"
                continue
            material = offer_billable(offer.details) * price_cny
            if d.get("roll_basis") == "declared" and values["delivery_change"]:
                line["issue"] = "申报总额未拆分运输和报关费，请核实明细后再试算。"
                continue
            transport = amounts["freight"] + amounts["customs"] + inbound
            change = (material * values["material_change"] + transport * values["delivery_change"]) / 100
            base = amounts["cost_cny"] if "cost_cny" in amounts else original * old_rate
            unit = (base + change/qty) / rate
            profit = (price - unit) / price * 100
            threshold = margin if values["floor"] is None else values["floor"]
            up = unit.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)
            line.update(price=price, cost=unit, before=base / old_rate, qty=qty,
                        margin=profit, threshold=threshold, below=profit < threshold,
                        suggested=(up / (1 - margin/100)).quantize(step, rounding=ROUND_CEILING),
                        rate=rate, estimated="cost_cny" not in amounts)
    return dict(lines=lines, low=sum(1 for r in lines if r.get("below")),
                pending=sum(1 for r in lines if r.get("issue")))


def batch_trial(values):
    """One scenario, one independent result per authorized order, no cross-currency total."""
    orders = values["trial_orders"]
    prefetch_related_objects(orders, "steps")
    results = []
    for order in orders:
        result = trial(state(order), values, currency=order.currency)
        result.update(number=order.number, currency=order.currency)
        lines = result["lines"]
        if lines and not result["pending"]:
            # Round once per order, before display rounding of individual unit costs.
            with localcontext() as ctx:
                ctx.prec = 64
                change = sum((row["cost"] - row["before"]) * row["qty"] for row in lines)
                result["change"] = change.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        results.append(result)
    return results
