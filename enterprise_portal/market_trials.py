"""Owner-private, explicitly attributed market trial notes."""
from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
import re
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.db.models import Prefetch

from .models import OwnerMarketTrial, OwnerMarketTrialOutcome
from workbench.models import OwnerSku

_KEY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_STAGES = frozenset(OwnerMarketTrialOutcome.Stage.values)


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
    payload = {
        "sku_id": sku.pk,
        "country": country,
        "cohort": cohort,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
    }
    digest = _digest(payload)
    with transaction.atomic():
        prior = OwnerMarketTrial.objects.select_for_update().filter(owner=owner, request_key=key).first()
        if prior:
            if prior.payload_digest != digest:
                raise MarketTrialError("此保存请求已用于其他内容，请刷新后重试。")
            return prior
        try:
            with transaction.atomic():
                return OwnerMarketTrial.objects.create(owner=owner, sku=sku, country=country, cohort=cohort,
                    window_start=start, window_end=end, request_key=key, payload_digest=digest)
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


def trial_rows(owner):
    rows = list(OwnerMarketTrial.objects.filter(owner=owner, sku__owner=owner).select_related("sku")
        .prefetch_related(Prefetch("outcomes", queryset=OwnerMarketTrialOutcome.objects.filter(owner=owner)))
        .order_by("-created_at", "id")[:50])
    for row in rows:
        row.outcome_request_key = new_request_key()
        row.market_outcomes = list(row.outcomes.all())
    return rows
