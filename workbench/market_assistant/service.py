
from django import forms
from django.utils import timezone

from workbench.customers.service import resolve_customer
from workbench.models import Customer, CustomerEvent
from .models import MarketOutcome

STAGES = {"inquiry": "询盘", "quoted": "已报价", "sampled": "已打样", "ordered": "已下单", "abandoned": "已放弃"}
COUNTRIES = {"US":"美国", "CA":"加拿大", "GB":"英国", "AU":"澳大利亚", "JP":"日本", "CN":"中国", "HK":"中国香港",
             "DE":"德国", "FR":"法国", "IT":"意大利", "ES":"西班牙", "NL":"荷兰"}
MODES = {"retailer":"下游零售商", "intermediary":"销售或采购中间人"}


class TrialForm(forms.Form):
    country = forms.ChoiceField(label="目标市场", choices=COUNTRIES.items())
    skus = forms.CharField(label="比较 SKU（每行一个，最多 12 个）", max_length=1452, widget=forms.Textarea(attrs={"rows":3}))
    cohort = forms.CharField(label="试单批次", max_length=120)
    mode = forms.ChoiceField(label="目标买家", choices=MODES.items())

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
        ("operator","业务员明确记录"), ("customer_event","客户事件 ID"), ("quote_revision","报价版本 ID")])
    evidence = forms.CharField(label="原始凭据或记录 ID", max_length=500)
    reason = forms.CharField(label="放弃原因（如起订量过高）", required=False, max_length=250)


def record(trial, data):
    customer = Customer.objects.filter(pk=data["customer_id"]).first()
    if not customer:
        raise ValueError("客户档案不存在")
    customer = resolve_customer(customer)
    stage, day, sku = data["stage"], data["occurred_on"], data["sku"]
    if sku not in {r["sku"] for r in trial.snapshot["products"]}:
        raise ValueError("SKU 不属于此批次")
    if not timezone.localdate(trial.created_at) <= day <= timezone.localdate():
        raise ValueError("记录日期须处于本批次开始至今天之间")
    if stage == "abandoned" and not data.get("reason"):
        raise ValueError("请注明放弃原因")
    ref = data["evidence"]
    if data["source_type"] == "customer_event":
        event = CustomerEvent.objects.filter(pk=ref).select_related("customer").first()
        expected = {"inquiry":"inquiry", "quoted":"quotation", "ordered":"order"}.get(stage)
        if not event or (resolve_customer(event.customer).pk, event.event_type, event.occurred_on,
                         event.payload.get("sku"), event.payload.get("country")) != (customer.pk, expected, day, sku, trial.country):
            raise ValueError("客户事件与买家、阶段、日期、市场或 SKU 不匹配")
    elif data["source_type"] == "quote_revision":
        from importlib.util import find_spec
        if not find_spec("workbench.quotation"):
            raise ValueError("本工作区尚未接入报价版本")
        from workbench.quotation.models import QuoteRevision
        expected = {"inquiry":"inquiry","sampled":"sample","ordered":"order"}.get(stage)
        try:
            rev = QuoteRevision.objects.select_related("quote__customer").filter(pk=ref, quote__owner=trial.owner).first()
        except (ValueError, OverflowError):
            rev = None
        if not rev or (resolve_customer(rev.quote.customer).pk, rev.action, timezone.localdate(rev.created_at),
                       rev.snapshot.get("sku") or rev.snapshot.get("product")) != (customer.pk, expected, day, sku):
            raise ValueError("报价版本与买家、SKU、阶段或日期不匹配")
        if rev.snapshot.get("country") and rev.snapshot["country"] != trial.country:
            raise ValueError("报价市场与批次不匹配")
    MarketOutcome.objects.get_or_create(trial=trial, customer=customer, sku=sku, stage=stage, occurred_on=day,
        evidence=ref, defaults={"source_type": data["source_type"], "reason":data.get("reason","")})


def performance(trial):
    result = []
    for item in trial.snapshot["products"]:
        rows = trial.outcomes.filter(sku=item["sku"]).select_related("customer").order_by("occurred_on","pk")
        seen, buyers, evidence = {s:set() for s in STAGES}, set(), []
        for row in rows:
            buyer = resolve_customer(row.customer).pk
            buyers.add(buyer)
            seen[row.stage].add(buyer)
            evidence.append(dict(customer_id=buyer, customer=row.customer.display_name, stage=row.stage,
                                 label=STAGES[row.stage], occurred_on=row.occurred_on.isoformat(), evidence=row.evidence,
                                 reason=row.reason, source_type=row.source_type))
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
        result.append(dict(sku=r["sku"], product=product, market=trial.country, mode=trial.snapshot["mode"],
                           criteria=criteria, moq=r["moq"], source=r["revision"] or r["ledger_source"],
                           priority=("优先试单" if r["ready"] else "优先验证当地需求") if trial.snapshot["selected"] == r["sku"] else "并行验证" if r["viable"] else "先补验证依据"))
    return result
