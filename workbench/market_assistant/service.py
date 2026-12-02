from datetime import timedelta
from importlib.util import find_spec
from django import forms
from django.utils import timezone

from workbench.customers.service import resolve_customer
from workbench.models import Customer, CustomerEvent
from .models import MarketHandoff, MarketOutcome, MarketTrial

STAGES = {"inquiry": "询盘", "quoted": "已报价", "sampled": "已打样", "ordered": "已下单", "abandoned": "已放弃", "buyer_confirmed": "买家已确认"}
COUNTRIES = {"US":"美国", "CA":"加拿大", "GB":"英国", "AU":"澳大利亚", "JP":"日本", "CN":"中国", "HK":"中国香港",
             "DE":"德国", "FR":"法国", "IT":"意大利", "ES":"西班牙", "NL":"荷兰"}
MODES = {"retailer":"下游零售商", "intermediary":"销售或采购中间人"}


class TrialForm(forms.Form):
    country = forms.ChoiceField(label="目标市场", choices=COUNTRIES.items())
    skus = forms.CharField(label="比较 SKU（每行一个，最多 12 个）", max_length=1452, widget=forms.Textarea(attrs={"rows":3}))
    cohort = forms.CharField(label="试单批次", max_length=120)
    mode = forms.ChoiceField(label="目标买家", choices=MODES.items())

    evidence_start = forms.DateField(label="历史询盘起日", required=False, widget=forms.DateInput(attrs={"type":"date"}))
    evidence_end = forms.DateField(label="历史询盘止日", required=False, widget=forms.DateInput(attrs={"type":"date"}))
    followup_days = forms.IntegerField(label="批次跟踪天数", min_value=1, max_value=366, required=False, initial=90)

    def clean(self):
        data = super().clean()
        today = timezone.localdate()
        end = data.get("evidence_end") or today
        start = data.get("evidence_start") or end - timedelta(days=364)
        if start > end or end > today or (end-start).days >= 1096:
            raise forms.ValidationError("历史证据窗口应在今天以前，且不超过三年。")
        data.update(evidence_start=start, evidence_end=end, followup_days=data.get("followup_days") or 90)
        return data

    def clean_skus(self):
        values = list(dict.fromkeys(s.strip() for s in self.cleaned_data["skus"].splitlines() if s.strip()))
        if not 1 <= len(values) <= 12 or any(len(s) > 120 for s in values):
            raise forms.ValidationError("请输入 1 至 12 个 SKU，每个最多 120 字。")
        return values


class OutcomeForm(forms.Form):
    customer_id = forms.CharField(label="客户档案 ID", max_length=32)
    sku = forms.CharField(label="SKU", max_length=120)
    stage = forms.ChoiceField(label="结果", choices=STAGES.items())
    occurred_on = forms.DateField(label="发生日期", widget=forms.DateInput(attrs={"type":"date"}))
    source_type = forms.ChoiceField(label="证据来源", choices=[
        ("operator","业务员明确记录"), ("customer_event","复核归属的客户事件 ID")])
    evidence = forms.CharField(label="原始凭据或记录 ID", max_length=500)
    reason = forms.CharField(label="归属依据或放弃原因（如起订量过高）", required=False, max_length=250)


def quote_context(owner, trial_id, sku, candidate_id=None):
    trial = MarketTrial.objects.filter(pk=trial_id, owner=owner).first()
    if not trial or sku not in {p["sku"] for p in trial.snapshot["products"]}:
        raise ValueError("试单批次或 SKU 不匹配")
    handoff = MarketHandoff.objects.filter(trial=trial,sku=sku).first()
    candidate = None
    if candidate_id not in (None, ""):
        from workbench.models import ProspectCompany
        if not handoff or not str(candidate_id).isdigit() or len(str(candidate_id)) > 18:
            raise ValueError("候选公司不属于该批次和 SKU")
        candidate = ProspectCompany.objects.filter(pk=candidate_id, search__criteria=handoff.search_key).first()
        if not candidate or not candidate.evidence:
            raise ValueError("候选公司缺少该批次搜索的来源凭据")
    return dict(market_trial_id=trial.pk, market_country=trial.country, market_sku=sku,
                market_candidate_id=candidate.pk if candidate else None,
                market_search_key=handoff.search_key if handoff else "")


def trial_window(trial):
    start = timezone.localdate(trial.created_at)
    return start, start + timedelta(days=trial.snapshot.get("followup_days", 90)-1)


def quote_observations(trial, sku, start, end):
    if find_spec("workbench.quotation") is None:
        return []
    from workbench.quotation.models import QuoteRevision
    revisions = QuoteRevision.objects.filter(quote__owner=trial.owner,
        snapshot__market_trial_id=trial.pk,snapshot__market_sku=sku,snapshot__market_country=trial.country,
        created_at__date__range=(start,end)).select_related("quote__customer").order_by("created_at","pk")
    results = []
    for revision in revisions:
        state = revision.snapshot
        stage, ref = {
            "inquiry": ("inquiry", state.get("inquiry")),
            "sent": ("quoted", state.get("sent_reference")),
            "sample": ("sampled", state.get("sample_reference")),
            "order": ("ordered", state.get("order_event_id")),
            "abandon": ("abandoned", state.get("abandon_reference")),
            "buyer_confirm": ("buyer_confirmed", state.get("buyer_confirmation_reference")),
        }.get(revision.action, (None, None))
        if not ref:
            continue
        buyer = resolve_customer(revision.quote.customer)
        day = timezone.localdate(revision.created_at)
        if stage == "ordered":
            event = CustomerEvent.objects.filter(pk=ref,event_type=CustomerEvent.Kind.ORDER).select_related("customer").first()
            if not event or resolve_customer(event.customer).pk != buyer.pk or not start <= event.occurred_on <= end:
                continue
            day = event.occurred_on
        results.append(dict(stage=stage, label=STAGES[stage], customer_id=buyer.pk,customer=buyer.display_name,
            occurred_on=day.isoformat(), evidence=ref, reason=revision.reason, source_type="quote_revision",
            quote_id=revision.quote_id, revision=revision.number, candidate_id=state.get("market_candidate_id")))
    return results


def record(trial, data):
    customer = Customer.objects.filter(pk=data["customer_id"]).first()
    if not customer:
        raise ValueError("客户档案不存在")
    customer = resolve_customer(customer)
    stage, day, sku = data["stage"], data["occurred_on"], data["sku"]
    if sku not in {r["sku"] for r in trial.snapshot["products"]}:
        raise ValueError("SKU 不属于此批次")
    start, end = trial_window(trial)
    if not start <= day <= min(end,timezone.localdate()):
        raise ValueError("记录日期须处于本批次开始至今天之间")
    if stage == "abandoned" and not data.get("reason"):
        raise ValueError("请注明放弃原因")
    ref = data["evidence"]
    if data["source_type"] == "customer_event":
        event = CustomerEvent.objects.filter(pk=ref).select_related("customer").first()
        expected = {"inquiry":"inquiry", "quoted":"quotation", "ordered":"order"}.get(stage)
        if not event or (resolve_customer(event.customer).pk, event.event_type, event.occurred_on) != (customer.pk, expected, day):
            raise ValueError("客户事件与买家、阶段或日期不匹配")
        if not data.get("reason"):
            raise ValueError("请说明该原始事件为何属于此市场、SKU 与批次")
        if event.payload.get("country") not in (None, "", trial.country) or event.payload.get("sku") not in (None, "", sku):
            raise ValueError("原始事件的市场或 SKU 与归属冲突")
    elif data["source_type"] == "quote_revision":
        raise ValueError("从批次创建的报价版本会自动同步，请查看报价凭据")
    MarketOutcome.objects.get_or_create(trial=trial, customer=customer, sku=sku, stage=stage, occurred_on=day,
        evidence=ref, defaults={"source_type": data["source_type"], "reason":data.get("reason","")})


def performance(trial):
    result = []
    start, end = trial_window(trial)
    end = min(timezone.localdate(), end)
    for item in trial.snapshot["products"]:
        rows = trial.outcomes.filter(sku=item["sku"], occurred_on__range=(start,end)).select_related("customer").order_by("occurred_on","pk")
        seen, buyers, evidence = {s:set() for s in STAGES}, set(), []
        for row in rows:
            buyer = resolve_customer(row.customer).pk
            buyers.add(buyer)
            seen[row.stage].add(buyer)
            evidence.append(dict(customer_id=buyer, customer=row.customer.display_name, stage=row.stage,
                                 label=STAGES[row.stage], occurred_on=row.occurred_on.isoformat(), evidence=row.evidence,
                                 reason=row.reason, source_type=row.source_type))
        for event in quote_observations(trial, item["sku"], start, end):
            buyers.add(event["customer_id"])
            seen[event["stage"]].add(event["customer_id"])
            evidence.append(event)
        evidence.sort(key=lambda event: event["occurred_on"])
        stages = [dict(stage=k, label=v, observed=len(seen[k]), unknown=len(buyers-seen[k])) for k,v in STAGES.items()]
        result.append(dict(sku=item["sku"], buyers=len(buyers), stages=stages, evidence=evidence))
    return result


def briefs(trial):
    result = []
    for r in trial.snapshot["products"]:
        product = r["name"][:100]
        criteria = (f"优先核实在{COUNTRIES[trial.country]}销售{product}的商家，查看商品页、零售渠道及包装规格。"
                    if trial.snapshot["mode"] == "retailer" else
                    f"优先核实覆盖{COUNTRIES[trial.country]}、代理{product}相关品类且服务零售买家的公司，查看品牌代理清单。")
        facts = r.get("specification", {})
        details = "、".join(str(v) for v in facts.values() if v)
        if details:
            criteria += f"核对规格：{details}。"
        result.append(dict(sku=r["sku"], product=product, market=trial.country, mode=trial.snapshot["mode"],
                           specification=facts, moq_unit=r.get("moq_unit",""), hs=r.get("hs",""),
                           criteria=criteria, moq=r["moq"], source=r["revision"] or r["ledger_source"],
                           priority=("优先试单" if r["ready"] else "优先验证当地需求") if trial.snapshot["selected"] == r["sku"] else "并行验证" if r["viable"] else "先补验证依据"))
    return result
