"""Owner-private, explicitly attributed market trial notes."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json
import re
from uuid import uuid4

from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, OuterRef, Prefetch, Q, Subquery, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from .customer_evidence import CustomerEvidenceError, owned_customer_event_source
from .models import BusinessQuoteDraft, BusinessQuoteRevision, OwnerMarketTrial, OwnerMarketTrialOutcome
from .owner_sku_period import OwnerSkuCatalogError, normalize_period
from .workbook_customer_sources import PRIVATE, customer_eligibility
from workbench.models import (CustomerEvent, IntakeCandidate, OwnerSku, OwnerSkuCostEntry,
                              OwnerSkuPeriodEstimate, OwnerTradeRun, OwnerTradeSnapshot, Product, ProductRevision)
from .trade import client as trade_client, metrics as trade_metrics
from workbench.sku.unit_cost import calculate_unit_cost

_KEY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_MOQ_QUANTITY = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,6})?\Z")
_STAGES = frozenset(OwnerMarketTrialOutcome.Stage.values)
_REVIEWED_STATUSES = ("confirmed", "approved")


class MarketTrialError(ValueError):
    """A market trial form is invalid or belongs to another owner."""


def new_request_key() -> str:
    return uuid4().hex


def _text(raw, key, limit, *, required=False):
    value = str(raw.get(key, "")).strip()
    if len(value) > limit or (required and not value):
        raise MarketTrialError("市场试验表单无效，请检查必填项和长度。")
    return value


def _day(raw, key):
    try:
        return date.fromisoformat(str(raw.get(key, "")))
    except (TypeError, ValueError):
        raise MarketTrialError("日期无效，请按 YYYY-MM-DD 填写。") from None


def _key(raw):
    value = str(raw.get("request_key", "")).strip()
    if not _KEY.fullmatch(value):
        raise MarketTrialError("表单已失效，请刷新产品资料页后重试。")
    return value


def _digest(payload):
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(serialized.encode()).hexdigest()


def _has_comparison_evidence(items):
    return any((item.get("inquiry_buyers") or 0) > 0 for item in items) and all(
        item.get("gross_margin") is not None and Decimal(item["gross_margin"]) > 0
        and item.get("moq") is not None and item.get("inquiry_buyers") is not None
        for item in items
    )


def _strict_pareto_winner(items):
    """Return the unique positive-margin option that weakly dominates every peer."""
    if len(items) < 2 or not _has_comparison_evidence(items):
        return None
    winners = [i for i, item in enumerate(items) if all(
        Decimal(item["gross_margin"]) >= Decimal(other["gross_margin"])
        and item["inquiry_buyers"] >= other["inquiry_buyers"]
        and (Decimal(item["gross_margin"]) > Decimal(other["gross_margin"])
             or item["inquiry_buyers"] > other["inquiry_buyers"])
        for j, other in enumerate(items) if i != j)]
    return winners[0] if len(winners) == 1 else None


def _optional_trial_inputs(raw, country):
    confirmed = str(raw.get("owner_moq_confirmed", "")).strip() == "yes"
    quantity = _text(raw, "owner_moq_quantity", 40)
    unit = _text(raw, "owner_moq_unit", 64)
    if confirmed:
        if not quantity or not unit or not _MOQ_QUANTITY.fullmatch(quantity):
            raise MarketTrialError("老板确认的起订量须同时填写大于零的数量和单位。")
        try:
            if Decimal(quantity) <= 0:
                raise MarketTrialError("老板确认的起订量须大于零。")
        except InvalidOperation:
            raise MarketTrialError("老板确认的起订量格式无效。") from None
        moq = {"owner_confirmed": True, "quantity": quantity, "unit": unit}
    elif quantity or unit:
        raise MarketTrialError("填写起订量时须同时勾选老板已确认并填写数量和单位。")
    else:
        moq = None

    month = _text(raw, "margin_period_month", 7)
    if month:
        try:
            _market, month = normalize_period(country, month)
        except OwnerSkuCatalogError as exc:
            raise MarketTrialError("毛利估算月份无效，请选择支持的目标市场和 YYYY-MM 月份。") from exc
    return moq, month


def _reviewed_product_choice(raw):
    sku = _text(raw, "reviewed_product_sku", 120)
    version = _text(raw, "reviewed_product_version", 10)
    if not sku and not version:
        return None
    if not sku or not re.fullmatch(r"[1-9][0-9]{0,9}", version):
        raise MarketTrialError("关联审核商品须同时填写商品库 SKU 和正整数版本号。")
    return {"sku": sku, "version": int(version)}


def _capture_reviewed_product(choice):
    products = list(Product.objects.select_for_update().filter(
        sku__iexact=choice["sku"]).order_by("pk")[:2])
    if len(products) != 1:
        raise MarketTrialError("商品库 SKU 须对应唯一商品，请核对重复或缺失的商品。")
    product = products[0]
    revision = ProductRevision.objects.select_for_update().filter(product=product).order_by("-version").first()
    if revision is None or revision.version != choice["version"] or revision.status not in _REVIEWED_STATUSES:
        raise MarketTrialError("请选择该商品当前已确认或批准的版本。")
    return {"product_id": product.pk, "revision_id": revision.pk, "sku": product.sku,
            "version": revision.version, "status": revision.status}


def _annotate_product_reviews(rows):
    refs = {}
    for row in rows:
        reference = (row.basis or {}).get("reviewed_product") if isinstance(row.basis, dict) else None
        if isinstance(reference, dict) and isinstance(reference.get("revision_id"), str):
            refs[row.pk] = reference
    latest = ProductRevision.objects.filter(product_id=OuterRef("product_id")).order_by("-version").values("pk")[:1]
    current = {
        pk: (product_id, sku, version)
        for pk, product_id, sku, version in ProductRevision.objects.filter(
            pk__in={ref["revision_id"] for ref in refs.values()}, status__in=_REVIEWED_STATUSES,
        ).alias(current_pk=Subquery(latest)).filter(pk=F("current_pk")).values_list(
            "pk", "product_id", "product__sku", "version")
    }
    for row in rows:
        ref = refs.get(row.pk)
        row.product_review_current = bool(ref and current.get(ref["revision_id"]) == (
            ref.get("product_id"), ref.get("sku"), ref.get("version")))


def _trial_margin_snapshot(owner, sku, country, month):
    estimate = OwnerSkuPeriodEstimate.objects.filter(
        period__owner=owner, period__market=country, period__month=month,
        sku=sku, sku__owner=owner, cost_entry__sku=sku,
    ).select_related("period", "cost_entry").first()
    if estimate is None:
        return {"status": "missing_estimate", "market": country, "month": month,
                "gross_margin": None, "gap": "所选月份没有此 SKU 的已保存销量估算。"}

    entry = estimate.cost_entry
    snapshot_source = {
        "estimate_id": estimate.pk,
        "estimate_created_at": estimate.created_at.isoformat(),
        "cost_entry_id": entry.pk,
        "cost_source": entry.source,
        "cost_as_of": entry.created_at.isoformat(),
    }
    if (entry.price is None or entry.price <= 0 or not entry.price_currency
            or entry.cost_cny is None or entry.freight_cny is None or entry.commission is None
            or estimate.units is None or estimate.units <= 0
            or estimate.fx_rate is None or estimate.fx_rate <= 0 or estimate.duty_rate is None):
        return {"status": "incomplete_estimate", "market": country, "month": month,
                "gross_margin": None, "source": snapshot_source,
                "gap": "所选月份的已保存估算缺少正售价或明确的汇率、关税假设。"}

    with localcontext() as decimal_context:
        decimal_context.prec = 80
        values = calculate_unit_cost(price=entry.price, cost_cny=entry.cost_cny,
            freight_cny=entry.freight_cny, commission=entry.commission,
            duty_rate=estimate.duty_rate, fx_rate=estimate.fx_rate,
            export_rebate_basis_cny=entry.export_rebate_basis_cny,
            export_rebate_rate=entry.export_rebate_rate)
        revenue = values["price_cny"] * estimate.units
        gross_profit = values["profit"] * estimate.units
        if revenue <= 0:
            return {"status": "nonpositive_revenue", "market": country, "month": month,
                    "gross_margin": None, "source": snapshot_source,
                    "gap": "所选月份的已保存估算没有正的人民币售价收入。"}
        margin = gross_profit / revenue
    snapshot_source.update({
        "price": str(entry.price), "price_currency": entry.price_currency or None,
        "units": str(estimate.units), "duty_rate": str(estimate.duty_rate),
        "fx_rate": str(estimate.fx_rate),
    })
    return {
        "status": "available", "market": country, "month": month,
        "cost_entry_id": entry.pk,
        "revenue_cny": str(revenue),
        "gross_profit_cny": str(gross_profit),
        "gross_margin": str(margin), "currency": "CNY", "source": snapshot_source,
    }


def _trial_basis(owner, sku, country, *, owner_moq=None, margin_period_month="", reviewed_product=None):
    """Capture only owner-scoped inputs that exist now; never fetch or infer demand."""
    cost = OwnerSkuCostEntry.objects.filter(sku=sku, sku__owner=owner).order_by("-created_at", "-id").first()
    raw_hs = str(cost.hs_code or "").strip() if cost else ""
    hs6 = trade_client.normalize_hs6(raw_hs)
    basis = {
        "schema": "owner-market-trial-basis.v1",
        "captured_at": timezone.now().isoformat(),
        "sku": {"id": sku.pk, "code": sku.sku, "name": sku.name, "series": sku.series,
                "sub_category": sku.sub_category, "size": sku.size, "material": sku.material},
        "cost": ({"id": cost.pk, "as_of": cost.created_at.isoformat(), "hs_code": raw_hs,
                  "price": str(cost.price) if cost.price is not None else None,
                  "price_currency": cost.price_currency or None,
                  "cost_cny": str(cost.cost_cny) if cost.cost_cny is not None else None,
                  "freight_cny": str(cost.freight_cny) if cost.freight_cny is not None else None,
                  "units": str(cost.units) if cost.units is not None else None,
                  "commission": str(cost.commission) if cost.commission is not None else None,
                  "source": cost.source} if cost else None),
        "reviewed_product": reviewed_product,
        "gaps": [],
    }
    if not cost:
        basis["gaps"].append("未录入老板名下的 SKU 成本依据")
    elif cost.cost_cny is None:
        basis["gaps"].append("缺少明确的人民币单位成本，不能计算毛利")
    if cost and cost.price is None:
        basis["gaps"].append("缺少老板填写的售价")
    if not sku.name:
        basis["gaps"].append("缺少老板 SKU 名称")
    if reviewed_product is None:
        basis["gaps"].append("无可验证的老板 SKU 与已审核商品版本绑定")
    if owner_moq is None:
        basis["gaps"].append("老板未确认起订量")
    else:
        basis["owner_confirmed_moq"] = dict(owner_moq)
    if margin_period_month:
        margin_snapshot = _trial_margin_snapshot(owner, sku, country, margin_period_month)
        basis["market_margin"] = margin_snapshot
        if margin_snapshot["status"] != "available":
            basis["gaps"].append(margin_snapshot["gap"])
    if not hs6:
        basis["trade"] = {"status": "missing_hs6", "hs6": None, "records": [], "as_of": None,
                           "latest_year": None, "context_only": True}
        basis["gaps"].append("成本依据缺少有效 HS6，未关联贸易分类背景")
        return basis

    market_reporters = set(trade_client.MARKET_REPORTERS.get(country, ()))
    if not market_reporters:
        basis["trade"] = {"status": "unsupported_market", "hs6": hs6, "records": [], "as_of": None,
                           "latest_year": None, "context_only": True}
        basis["gaps"].append("当前贸易数据聚合未覆盖此市场")
        return basis

    # The run's selected SKU ids are the available owner-reviewed linkage from a
    # cost-derived HS6 back to the exact private SKU. No cross-owner records enter.
    eligible_runs = OwnerTradeRun.objects.filter(owner=owner, sku_ids__contains=[sku.pk],
                                                  hs6_list__contains=[hs6]).values_list("pk", flat=True)
    records = []
    if eligible_runs:
        latest = {}
        rows = OwnerTradeSnapshot.objects.filter(
            owner=owner, run_id__in=eligible_runs, hs6=hs6,
            reporter_code__in=market_reporters, partner_code__in=(trade_client.PARTNER_WORLD, trade_client.PARTNER_CHINA),
            flow="M", period__lt=timezone.localdate().year,
        ).order_by("-fetched_at", "-id")
        for row in rows:
            ident = (row.reporter_code, row.partner_code, row.flow, row.period)
            if ident in latest:
                continue
            latest[ident] = row
        records = [{"hs6": row.hs6, "reporter_code": row.reporter_code, "partner_code": row.partner_code,
                    "flow": row.flow, "period": row.period,
                    "primary_value": str(row.primary_value) if row.primary_value is not None else None,
                    "net_wgt": str(row.net_wgt) if row.net_wgt is not None else None,
                    "qty": str(row.qty) if row.qty is not None else None,
                    "qty_unit": row.qty_unit, "source": row.source,
                    "snapshot_id": row.pk, "fetched_at": row.fetched_at.isoformat()} for row in latest.values()]
    records.sort(key=lambda row: (row["period"], row["reporter_code"], row["partner_code"]))
    as_of = max((item["fetched_at"] for item in records), default=None)
    world_records = [item for item in records if item["partner_code"] == trade_client.PARTNER_WORLD]
    years = sorted({item["period"] for item in world_records if item["primary_value"] is not None})
    stale = bool(years and years[-1] < timezone.localdate().year - 2)
    state = ("missing" if not records else "value_missing" if not years
             else "stale" if stale else "available")
    market_metric = trade_metrics.market_metrics(records, country)
    complete_years = []
    expected_reporters = market_reporters
    for year in years:
        valued_reporters = {item["reporter_code"] for item in world_records
                            if item["partner_code"] == trade_client.PARTNER_WORLD
                            and item["period"] == year and item["primary_value"] is not None}
        if valued_reporters == expected_reporters:
            complete_years.append(year)
    basis["trade"] = {"status": state, "hs6": hs6, "records": records, "as_of": as_of,
                       "latest_year": years[-1] if years else None,
                       "market_metric": market_metric, "context_only": True,
                       "complete_world_years": complete_years,
                       "category_caveat": "HS6 年度贸易额仅为分类背景，不代表本 SKU 需求、销量或买家意向。"}
    if state == "missing":
        basis["gaps"].append("尚无与此老板 SKU、HS6 和目标市场匹配的已保存贸易数据")
    elif state == "stale":
        basis["gaps"].append("匹配的贸易数据最近年度较旧")
    elif state == "value_missing":
        basis["gaps"].append("已有贸易查询记录，但没有可用进口额")
    return basis


def create_trial(owner, raw):
    key = _key(raw)
    sku_id = _text(raw, "sku_id", 32, required=True)
    country = _text(raw, "country", 2, required=True).upper()
    cohort = _text(raw, "cohort", 120)
    start, end = _day(raw, "window_start"), _day(raw, "window_end")
    if not _COUNTRY.fullmatch(country) or end < start:
        raise MarketTrialError("国家/地区须使用两位代码，结束日期不能早于开始日期。")
    sku = OwnerSku.objects.filter(owner=owner, pk=sku_id).first()
    if sku is None:
        raise MarketTrialError("找不到当前账号拥有的 SKU。")
    owner_moq, margin_period_month = _optional_trial_inputs(raw, country)
    reviewed_choice = _reviewed_product_choice(raw)
    payload = {
        "sku_id": sku.pk,
        "country": country,
        "cohort": cohort,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
    }
    if owner_moq is not None:
        payload["owner_confirmed_moq"] = owner_moq
    if margin_period_month:
        payload["margin_period_month"] = margin_period_month
    if reviewed_choice is not None:
        payload["reviewed_product_choice"] = reviewed_choice
    digest = _digest(payload)
    with transaction.atomic():
        prior = OwnerMarketTrial.objects.select_for_update().filter(owner=owner, request_key=key).first()
        if prior:
            if prior.payload_digest != digest:
                raise MarketTrialError("此保存请求已用于其他内容，请刷新后重试。")
            return prior
        try:
            with transaction.atomic():
                reviewed_product = _capture_reviewed_product(reviewed_choice) if reviewed_choice else None
                return OwnerMarketTrial.objects.create(owner=owner, sku=sku, country=country, cohort=cohort,
                    window_start=start, window_end=end, request_key=key, payload_digest=digest,
                    basis=_trial_basis(owner, sku, country, owner_moq=owner_moq,
                                       margin_period_month=margin_period_month, reviewed_product=reviewed_product))
        except IntegrityError:
            prior = OwnerMarketTrial.objects.filter(owner=owner, request_key=key).first()
            if prior and prior.payload_digest == digest:
                return prior
            raise MarketTrialError("市场试验未保存，请刷新后重试。") from None


def record_outcome(owner, raw):
    key = _key(raw)
    trial_id = _text(raw, "trial_id", 32, required=True)
    stage = _text(raw, "stage", 16, required=True)
    occurred_on = _day(raw, "occurred_on")
    note = _text(raw, "source_note", 500, required=True)
    if stage not in _STAGES:
        raise MarketTrialError("请选择有效的试验进展。")
    trial = OwnerMarketTrial.objects.filter(owner=owner, pk=trial_id, sku__owner=owner).first()
    if trial is None:
        raise MarketTrialError("找不到当前账号拥有的市场试验。")
    if not trial.window_start <= occurred_on <= trial.window_end:
        raise MarketTrialError("记录日期须在市场试验时间窗内。")
    payload = {
        "trial_id": trial.pk,
        "stage": stage,
        "occurred_on": occurred_on.isoformat(),
        "source_note": note,
    }
    digest = _digest(payload)
    with transaction.atomic():
        prior = OwnerMarketTrialOutcome.objects.select_for_update().filter(owner=owner, request_key=key).first()
        if prior:
            if prior.payload_digest != digest:
                raise MarketTrialError("此保存请求已用于其他内容，请刷新后重试。")
            return prior
        try:
            with transaction.atomic():
                return OwnerMarketTrialOutcome.objects.create(owner=owner, trial=trial, stage=stage,
                    occurred_on=occurred_on, source_note=note, request_key=key, payload_digest=digest)
        except IntegrityError:
            prior = OwnerMarketTrialOutcome.objects.filter(owner=owner, request_key=key).first()
            if prior and prior.payload_digest == digest:
                return prior
            raise MarketTrialError("进展记录未保存，请刷新后重试。") from None


def _event_source_reference(event, candidate, workbook, mapping, snapshot, row_refs):
    return {
        "schema": "owner-market-trial-customer-event.v1",
        "customer_id": event.customer_id,
        "event_id": event.pk,
        "candidate_id": candidate.pk,
        "workbook_id": str(workbook.pk),
        "mapping_id": mapping.pk,
        "mapping_revision": mapping.revision,
        "snapshot_id": snapshot.pk,
        "source_id": snapshot.source_id,
        "source_sha256": candidate.source_sha256,
        "row_refs": row_refs,
    }


def _explicit_scope_value(candidate, keys):
    payload = candidate.typed_payload if isinstance(candidate.typed_payload, dict) else {}
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    for key in keys:
        if key not in fields:
            continue
        values = fields[key]
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            raise MarketTrialError("来源中的商品或市场标识无法核验。")
        if values[0].get("state") == "empty":
            return None
        if (values[0].get("state") != "present" or not isinstance(values[0].get("value"), str)
                or not values[0]["value"].strip()):
            raise MarketTrialError("来源中的商品或市场标识无法核验。")
        return values[0]["value"].strip()
    return None


def _validate_event_scope(trial, candidate):
    frozen_sku = ((trial.basis or {}).get("sku") or {}).get("code")
    explicit_sku = _explicit_scope_value(candidate, ("sku_code", "sku"))
    explicit_country = _explicit_scope_value(candidate, ("country", "market_code", "market"))
    if explicit_sku is not None and not isinstance(frozen_sku, str):
        raise MarketTrialError("该历史试验没有冻结的 SKU 标识，不能核验来源中的 SKU。")
    if explicit_sku is not None and explicit_sku.casefold() != frozen_sku.casefold():
        raise MarketTrialError("客户事件来源明确标注了其他 SKU，不能关联此试验。")
    if explicit_country is not None and explicit_country.upper() != trial.country:
        raise MarketTrialError("客户事件来源明确标注了其他国家/地区，不能关联此试验。")


def trial_customer_event_choices(owner, trial, *, page=1):
    """Return a small owner-scoped list of revalidated INQUIRY/ORDER events for one trial."""
    choices = []
    rows = CustomerEvent.objects.filter(
        source_candidate__in=IntakeCandidate.objects.filter(
            customer_eligibility(owner.pk), candidate_type=PRIVATE).values("pk"),
        alias__decision="confirmed",
        event_type__in=(CustomerEvent.Kind.INQUIRY, CustomerEvent.Kind.ORDER),
        occurred_on__gte=trial.window_start,
        occurred_on__lte=min(trial.window_end, timezone.localdate()),
    ).select_related("customer").order_by("-occurred_on", "-created_at", "id")
    offset = (page - 1) * 25
    rows = list(rows[offset:offset + 26])
    has_next = len(rows) > 25
    rows = rows[:25]
    for event in rows:
        try:
            _event, candidate, _workbook, _mapping, _snapshot, _row_refs = owned_customer_event_source(
                owner.pk, event.customer_id, event.pk, event.event_type)
            _validate_event_scope(trial, candidate)
        except (CustomerEvidenceError, MarketTrialError):
            continue
        choices.append({"id": event.pk, "customer_id": event.customer_id,
                        "label": f"{event.customer.display_name} · {event.get_event_type_display()} · {event.occurred_on:%Y-%m-%d}"})
        if len(choices) >= 25:
            break
    return {"choices": choices, "has_previous": page > 1, "has_next": has_next}


def link_customer_event(owner, trial_id, raw):
    key = _key(raw)
    event_id = _text(raw, "event_id", 32, required=True)
    explanation = _text(raw, "explanation", 500, required=True)
    trial = OwnerMarketTrial.objects.select_related("sku").filter(
        owner=owner, pk=trial_id, sku__owner=owner).first()
    if trial is None:
        raise MarketTrialError("找不到当前账号拥有的市场试验。")
    scoped_event = CustomerEvent.objects.filter(
        source_candidate__in=IntakeCandidate.objects.filter(
            customer_eligibility(owner.pk), candidate_type=PRIVATE).values("pk"),
        pk=event_id,
        event_type__in=(CustomerEvent.Kind.INQUIRY, CustomerEvent.Kind.ORDER),
        occurred_on__gte=trial.window_start, occurred_on__lte=min(trial.window_end, timezone.localdate()),
    ).select_related("customer").first()
    if scoped_event is None:
        raise MarketTrialError("找不到当前账号可关联的已核验客户事件或来源。")
    try:
        event, candidate, workbook, mapping, snapshot, row_refs = owned_customer_event_source(
            owner.pk, scoped_event.customer_id, scoped_event.pk, scoped_event.event_type)
    except CustomerEvidenceError as exc:
        raise MarketTrialError("找不到当前账号可关联的已核验客户事件或来源。") from exc
    if event.occurred_on > timezone.localdate() or not trial.window_start <= event.occurred_on <= trial.window_end:
        raise MarketTrialError("客户事件日期须在本试验时间窗内且不得晚于今天。")
    _validate_event_scope(trial, candidate)
    provenance = _event_source_reference(event, candidate, workbook, mapping, snapshot, row_refs)
    stage = (OwnerMarketTrialOutcome.Stage.INQUIRY if event.event_type == CustomerEvent.Kind.INQUIRY
             else OwnerMarketTrialOutcome.Stage.ORDERED)
    payload = {"trial_id": trial.pk, "event_id": event.pk, "customer_id": event.customer_id,
               "stage": stage, "occurred_on": event.occurred_on.isoformat(),
               "explanation": explanation, "source_reference": provenance}
    digest = _digest(payload)
    with transaction.atomic():
        prior = OwnerMarketTrialOutcome.objects.select_for_update().filter(owner=owner, request_key=key).first()
        if prior:
            if prior.payload_digest != digest:
                raise MarketTrialError("此保存请求已用于其他内容，请刷新后重试。")
            return prior
        linked = OwnerMarketTrialOutcome.objects.select_for_update().filter(
            owner=owner, trial=trial, customer_event=event).first()
        if linked:
            if linked.payload_digest != digest:
                raise MarketTrialError("此客户事件已关联到该试验，不能重复计入或更改关联说明。")
            return linked
        try:
            with transaction.atomic():
                return OwnerMarketTrialOutcome.objects.create(
                    owner=owner, trial=trial, stage=stage, occurred_on=event.occurred_on,
                    source_note=explanation, request_key=key, payload_digest=digest,
                    provenance="customer_event_link", customer_event=event,
                    source_reference=provenance)
        except IntegrityError:
            linked = OwnerMarketTrialOutcome.objects.filter(owner=owner, trial=trial, customer_event=event).first()
            prior = OwnerMarketTrialOutcome.objects.filter(owner=owner, request_key=key).first()
            if prior and prior.payload_digest == digest:
                return prior
            if prior:
                raise MarketTrialError("此保存请求已用于其他内容，请刷新后重试。") from None
            if linked and linked.payload_digest == digest:
                return linked
            raise MarketTrialError("客户事件关联未保存，请刷新后重试。") from None


def _buyer_conversion(inquiries, orders):
    # Per buyer, compare first inquiry with last order. Dates don't establish
    # the sequence of two events recorded on the same day.
    paired = inquiries.keys() & orders.keys()
    later = sum(orders[buyer] > inquiries[buyer] for buyer in paired)
    same_day = sum(orders[buyer] == inquiries[buyer] for buyer in paired)
    return {"buyers": len(inquiries), "later": later, "same_day": same_day,
            "unmatched": len(orders) - later - same_day,
            "percent": Decimal(later) * 100 / len(inquiries) if inquiries else None}


def trial_rows(owner, *, include_customer_events=True, page=1, focus_id=None):
    outcomes = OwnerMarketTrialOutcome.objects.filter(owner=owner)
    if not include_customer_events:
        outcomes = outcomes.filter(customer_event__isnull=True)
    owned = OwnerMarketTrial.objects.filter(owner=owner, sku__owner=owner)
    paginator = Paginator(owned.select_related("sku")
        .prefetch_related(Prefetch("outcomes", queryset=outcomes.select_related("customer_event__customer",
                                                                              "customer_event__alias")))
        .order_by("-created_at", "id"), 50)
    if focus_id:
        # Earlier inserts can move the trial between opening and saving an outcome.
        stamp = owned.filter(pk=focus_id).values_list("created_at", flat=True).first()
        if stamp is not None:
            ahead = owned.filter(Q(created_at__gt=stamp) | Q(created_at=stamp, id__lt=focus_id)).count()
            page = 1 + ahead // paginator.per_page
    result = paginator.get_page(page)
    rows = result.object_list
    _annotate_product_reviews(rows)
    for row in rows:
        row.outcome_request_key = new_request_key()
        row.market_outcomes = list(row.outcomes.all())
    ids = [row.pk for row in rows]
    revisions = BusinessQuoteRevision.objects.filter(
        owner=owner, draft__owner=owner, snapshot__origin__type="owner_market_trial_selected_prospect.v1",
        snapshot__origin__trial_id__in=ids,
    ).annotate(position=Window(expression=RowNumber(), partition_by=[F("draft_id")],
                                order_by=[F("revision").desc(), F("created_at").desc()]))
    revisions = list(revisions.filter(position=1).select_related("draft"))
    row_by_id = {row.pk: row for row in rows}
    quotes_by_trial = {row.pk: [] for row in rows}
    for revision in revisions:
        origin = (revision.snapshot or {}).get("origin") or {}
        trial_id = origin.get("trial_id")
        trial = row_by_id.get(trial_id)
        if (trial is None or origin.get("owner_id") != str(owner.pk)
                or origin.get("sku_id") != trial.sku_id
                or origin.get("country") != trial.country
                or origin.get("window_start") != trial.window_start.isoformat()
                or origin.get("window_end") != trial.window_end.isoformat()
                or not origin.get("candidate_id") or not origin.get("search_id")
                or not origin.get("candidate_evidence_present")):
            continue
        draft_created_at = revision.draft.created_at
        quotes_by_trial[trial.pk].append({"draft_id": str(revision.draft_id),
            "revision": revision.revision, "created_at": revision.created_at,
            "draft_created_at": draft_created_at,
            "customer_label": (revision.snapshot or {}).get("customer_label", ""),
            "quote_date": (revision.snapshot or {}).get("quote_date"),
            "valid_until": (revision.snapshot or {}).get("valid_until"),
            "candidate_label": origin.get("candidate_label", ""),
            "window_eligible": (trial.window_start <= timezone.localdate(draft_created_at) <= trial.window_end)})
    for row in rows:
        row.market_quote_drafts = quotes_by_trial[row.pk]
        row.basis_status = "unknown" if row.basis is None else "captured"
        row.market_trial_comparison = []
        row.market_trial_recommendation = "比较只使用同市场、同分组、同时间窗且各 SKU 最新的老板记录；贸易数据仅作背景。"

    # Revalidate only the exact private candidate ids already immutably linked to
    # inquiry and order outcomes. One batched access check, no private narratives.
    inquiry_counts = {row.pk: None for row in rows}
    if include_customer_events:
        event_kinds = {OwnerMarketTrialOutcome.Stage.INQUIRY: CustomerEvent.Kind.INQUIRY,
                       OwnerMarketTrialOutcome.Stage.ORDERED: CustomerEvent.Kind.ORDER}
        today = timezone.localdate()
        candidate_ids = set()
        for row in rows:
            for outcome in row.market_outcomes:
                ref = outcome.source_reference or {}
                if outcome.provenance == "customer_event_link" and outcome.stage in event_kinds:
                    candidate_id = (ref.get("candidate_id") if ref.get("schema") == "owner-market-trial-customer-event.v1" else None)
                    if candidate_id:
                        candidate_ids.add(candidate_id)
        eligible_ids = set(IntakeCandidate.objects.filter(
            customer_eligibility(owner.pk), pk__in=candidate_ids, candidate_type=PRIVATE,
        ).values_list("pk", flat=True)) if candidate_ids else set()
        for row in rows:
            inquiries, orders = {}, {}
            for outcome in row.market_outcomes:
                outcome.event_in_conversion = False
                event = outcome.customer_event
                ref = outcome.source_reference or {}
                if (outcome.provenance != "customer_event_link"
                        or outcome.stage not in event_kinds
                        or event is None or event.event_type != event_kinds[outcome.stage]
                        or event.source_candidate_id not in eligible_ids
                        or event.alias.decision != "confirmed" or event.alias.customer_id != event.customer_id
                        or ref.get("schema") != "owner-market-trial-customer-event.v1"
                        or ref.get("event_id") != event.pk or ref.get("customer_id") != event.customer_id
                        or ref.get("candidate_id") != event.source_candidate_id
                        or event.occurred_on != outcome.occurred_on
                        or not row.window_start <= event.occurred_on <= min(today, row.window_end)):
                    continue
                outcome.event_in_conversion = True
                buyer, day = event.customer_id, event.occurred_on
                if event.event_type == CustomerEvent.Kind.INQUIRY:
                    inquiries[buyer] = min(day, inquiries.get(buyer, day))
                else:
                    orders[buyer] = max(day, orders.get(buyer, day))
            inquiry_counts[row.pk] = len(inquiries)
            row.buyer_conversion = _buyer_conversion(inquiries, orders)

    # A previous page can contain a later observation for the same SKU and cohort.
    # Keep the existing comparison window on the most recent 50 trials only.
    if result.number > 1:
        return result
    groups = {}
    for row in rows:  # already newest-first
        if not row.sku.active:
            continue
        key = (row.country, row.cohort, row.window_start, row.window_end)
        by_sku = groups.setdefault(key, {})
        by_sku.setdefault(row.sku_id, row)
    for peers_by_sku in groups.values():
        peers = sorted(peers_by_sku.values(), key=lambda peer: peer.sku.sku)
        if len(peers) < 2:
            continue
        def safe_basis(peer):
            return peer.basis if isinstance(peer.basis, dict) else {}

        months = {((safe_basis(peer).get("market_margin") or {}).get("month")) for peer in peers}
        same_month = len(months) == 1 and None not in months
        displays = []
        for peer in peers:
            basis = safe_basis(peer)
            margin = basis.get("market_margin") or {}
            moq = basis.get("owner_confirmed_moq")
            trade = basis.get("trade") or {}
            metric = trade.get("market_metric") or {}
            years = metric.get("years") or []
            complete = set(trade.get("complete_world_years") or [])
            growth = None
            if (trade.get("status") == "available" and len(years) >= 2
                    and years[-1] == years[-2] + 1 and years[-1] in complete and years[-2] in complete):
                growth = metric.get("growth")
            item = {"sku": (basis.get("sku") or {}).get("code", peer.sku.sku),
                "margin_month": margin.get("month"),
                "gross_margin": margin.get("gross_margin") if margin.get("status") == "available" else None,
                "gross_margin_percent": (str(Decimal(margin["gross_margin"]) * 100)
                    if margin.get("status") == "available" and margin.get("gross_margin") is not None else None),
                "moq": f"{moq['quantity']} {moq['unit']}" if moq else None,
                "inquiry_buyers": inquiry_counts[peer.pk], "trade_growth": growth,
                "trade_growth_percent": str(Decimal(str(growth)) * 100) if growth is not None else None,
                "hs6": trade.get("hs6") if growth is not None else None,
                "cost_cny": (basis.get("cost") or {}).get("cost_cny"),
                "price": (basis.get("cost") or {}).get("price"),
                "price_currency": (basis.get("cost") or {}).get("price_currency"),
                "trade_year": trade.get("latest_year"),
                "import_value": metric.get("import_value"),
                "trade_coverage_complete": metric.get("coverage_complete")}
            displays.append(item)
        recommendation = "当前资料不足以作出可比较的选品优先建议。"
        winner = _strict_pareto_winner(displays) if same_month else None
        if winner is not None:
            recommendation = f"{displays[winner]['sku']} 在同月毛利率和已关联核验询盘买家数比较中领先。"
            if peers[winner].product_review_current:
                recommendation += "领先项已关联当前审核版本，可优先试单。"
            elif safe_basis(peers[winner]).get("reviewed_product"):
                recommendation += "领先项所关联的审核版本已失效，优先试单待确认。"
            else:
                recommendation += "当前老板 SKU 尚缺关联的已审核商品版本，优先试单待确认。"
        elif same_month and _has_comparison_evidence(displays):
            metrics = {(Decimal(item["gross_margin"]), item["inquiry_buyers"]) for item in displays}
            recommendation = ("同组指标相同，没有可支持的优先顺序。" if len(metrics) == 1
                              else "同组指标存在持平或取舍，没有 SKU 严格优于所有其他项。")
        peers[0].market_trial_comparison = displays
        peers[0].market_trial_recommendation = recommendation
    return result
