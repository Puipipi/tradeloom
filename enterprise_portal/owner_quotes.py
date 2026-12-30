"""Private owner quote drafts with immutable snapshots and explicit pricing inputs."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
from hashlib import sha256
import json
import re
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BusinessQuoteDraft, BusinessQuoteRevision

_KEY = re.compile(r"^[a-f0-9]{32}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


class OwnerQuoteError(ValueError):
    def __init__(self, message: str, *, status: int = 400):
        super().__init__(message)
        self.status = status


def _text(value, label, limit, *, required=True):
    if not isinstance(value, str):
        raise OwnerQuoteError(f"请填写{label}。")
    result = value.strip()
    if (required and not result) or len(result) > limit or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in result):
        raise OwnerQuoteError(f"请核对{label}。")
    return result


def _day(value, label):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        raise OwnerQuoteError(f"请核对{label}日期。") from None


def quote_date_status(snapshot, today):
    """Only canonical calendar dates from a saved quote authorize a new handoff."""
    try:
        start = date.fromisoformat(snapshot["quote_date"])
        end = date.fromisoformat(snapshot["valid_until"])
    except (KeyError, TypeError, ValueError):
        return "invalid"
    if start.isoformat() != snapshot["quote_date"] or end.isoformat() != snapshot["valid_until"] or start > end:
        return "invalid"
    if start > today:
        return "future"
    return "expired" if end < today else "current"


def _amount(value, label, *, positive=False, max_scale=8):
    if not isinstance(value, str) or not value.strip() or len(value) > 40 or "_" in value:
        raise OwnerQuoteError(f"请核对{label}。")
    try:
        amount = Decimal(value.strip())
    except InvalidOperation:
        raise OwnerQuoteError(f"请核对{label}。") from None
    if not amount.is_finite() or amount < 0 or (positive and amount == 0) or amount > Decimal("1000000000000") or amount.as_tuple().exponent < -max_scale:
        raise OwnerQuoteError(f"请核对{label}。")
    return amount


def quote_snapshot_digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def normalize_quote(raw, *, server_computed_costs=False):
    customer = _text(raw.get("customer_label"), "客户称呼", 160)
    item = _text(raw.get("item_label"), "报价商品或服务", 200)
    unit = _text(raw.get("quote_unit"), "报价单位", 80)
    currency = raw.get("quote_currency", "")
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise OwnerQuoteError("货币请填写三位大写代码；本报价不做汇率换算。")
    today = timezone.localdate().isoformat()
    quote_date = _day(raw.get("quote_date"), "报价")
    valid_until = _day(raw.get("valid_until"), "报价有效期")
    if quote_date > today or valid_until < quote_date or valid_until < today:
        raise OwnerQuoteError("报价日期不能晚于今天；有效期须不早于报价日期和今天。")
    evidence = _text(raw.get("basis_evidence"), "价格依据说明", 4000)
    basis_date = _day(raw.get("basis_date"), "价格依据")
    basis_valid_until = _day(raw.get("basis_valid_until"), "价格依据有效期")
    if basis_date > today or basis_valid_until < valid_until or basis_valid_until < basis_date:
        raise OwnerQuoteError("价格依据须来自今天或更早，并至少有效至报价有效期结束。")
    basis_currency = raw.get("basis_currency", "")
    if not isinstance(basis_currency, str) or not _CURRENCY.fullmatch(basis_currency) or basis_currency != currency:
        raise OwnerQuoteError("价格依据币种必须与报价币种一致；此版本不推算汇率。")
    precision_raw = raw.get("price_precision", "")
    if not isinstance(precision_raw, str) or len(precision_raw) != 1 or precision_raw not in "0123456":
        raise OwnerQuoteError("请明确填写 0 至 6 位报价小数精度。")
    precision = int(precision_raw)
    tiers = []
    for index in range(1, 6):
        qty_raw = raw.get(f"quantity_{index}", "")
        cost_raw = raw.get(f"cost_{index}", "")
        margin_raw = raw.get(f"margin_{index}", "")
        if not any(str(item).strip() for item in (qty_raw, cost_raw, margin_raw)):
            continue
        quantity = _amount(str(qty_raw), f"第 {index} 档数量", positive=True)
        cost = _amount(str(cost_raw), f"第 {index} 档单位成本", positive=True,
                       max_scale=28 if server_computed_costs else 8)
        margin = _amount(str(margin_raw), f"第 {index} 档目标毛利百分比")
        if margin >= 100:
            raise OwnerQuoteError("目标毛利百分比须小于 100。")
        tiers.append((quantity, cost, margin))
    if not tiers:
        raise OwnerQuoteError("至少填写一档完整的数量、单位成本和目标毛利。")
    if any(tiers[i][0] >= tiers[i + 1][0] for i in range(len(tiers) - 1)):
        raise OwnerQuoteError("数量档位须按从小到大填写且不得重复。")
    step = Decimal(1).scaleb(-precision)
    calculated = []
    with localcontext() as context:
        context.prec = 60
        for quantity, cost, margin_percent in tiers:
            margin = margin_percent / Decimal(100)
            unit_price = (cost / (Decimal(1) - margin)).quantize(step, rounding=ROUND_CEILING)
            calculated.append({
                "quantity": format(quantity, "f"), "unit_cost": format(cost, "f"),
                "target_margin_percent": format(margin_percent, "f"),
                "unit_price": format(unit_price, "f"), "tier_total": format(unit_price * quantity, "f"),
                "realized_margin_percent": format(((unit_price - cost) / unit_price * 100), ".8f"),
            })
    return {
        "schema": "owner-quote.v1", "customer_label": customer,
        "customer_identity": "owner_entered_unlinked_label", "item_label": item,
        "quote_unit": unit, "quote_currency": currency, "basis_currency": basis_currency,
        "quote_date": quote_date, "valid_until": valid_until,
        "basis_date": basis_date, "basis_valid_until": basis_valid_until,
        "basis_evidence": evidence,
        "calculation": {
            "method": "unit_price = ceil_to_explicit_precision(unit_cost / (1 - owner_entered_target_margin))",
            "precision": precision, "rounding": "ROUND_CEILING", "fx": "none; basis currency must equal quote currency",
            "tax": "not supplied or inferred", "quantity_conversion": "none; explicit quote unit retained",
            "sku_cost_entry": "not used", "tiers": calculated,
        },
    }


def _valid_key(value):
    key = str(value or "")
    if not _KEY.fullmatch(key):
        raise OwnerQuoteError("表单已失效，请刷新后重试。")
    return key


def create_quote(owner, raw, request_key, *, origin=None, supplier_basis=None):
    key = _valid_key(request_key)
    snapshot = normalize_quote(raw, server_computed_costs=supplier_basis is not None)
    if origin is not None:
        snapshot["origin"] = origin
    if supplier_basis is not None:
        snapshot["supplier_basis"] = supplier_basis
    digest = quote_snapshot_digest(snapshot)
    prior = BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=key).first()
    if prior:
        if prior.create_payload_digest != digest:
            raise OwnerQuoteError("同一表单编号不能提交不同报价，请刷新后重试。", status=409)
        return prior, prior.revisions.get(revision=1), False
    try:
        with transaction.atomic():
            draft = BusinessQuoteDraft.objects.create(owner=owner, create_request_key=key,
                                                       create_payload_digest=digest, latest_revision=1)
            revision = BusinessQuoteRevision.objects.create(draft=draft, owner=owner, revision=1,
                                                             request_key=key, payload_digest=digest, snapshot=snapshot)
            return draft, revision, True
    except IntegrityError:
        prior = BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=key).first()
        if not prior:
            raise
        if prior.create_payload_digest != digest:
            raise OwnerQuoteError("同一表单编号不能提交不同报价，请刷新后重试。", status=409) from None
        return prior, prior.revisions.get(revision=1), False


def revise_quote(owner, draft_id, raw, expected_revision, request_key, *, manual_basis_confirmed=False):
    key = _valid_key(request_key)
    try:
        quote_id = UUID(str(draft_id))
    except (TypeError, ValueError):
        raise OwnerQuoteError("报价草稿编号无效。", status=404) from None
    snapshot = normalize_quote(raw)
    with transaction.atomic():
        draft = BusinessQuoteDraft.objects.select_for_update().filter(id=quote_id, owner=owner).first()
        if draft is None:
            raise OwnerQuoteError("找不到此用户的报价草稿。", status=404)
        current = draft.revisions.filter(revision=draft.latest_revision, owner=owner).first()
        prior = draft.revisions.filter(request_key=key).first()
        reference = prior or current
        if reference and reference.snapshot.get("origin") is not None:
            snapshot["origin"] = reference.snapshot["origin"]
        if reference and reference.snapshot.get("pricing_basis"):
            snapshot["pricing_basis"] = reference.snapshot["pricing_basis"]
        if current and current.snapshot.get("supplier_basis"):
            if manual_basis_confirmed is not True:
                raise OwnerQuoteError("此版本使用供应商回复核价。修订成本或条件前，请明确切换到手工价格依据。", status=409)
            snapshot["pricing_basis"] = {
                "type": "manual_after_supplier.v1",
                "prior_supplier_basis_sha256": quote_snapshot_digest(current.snapshot["supplier_basis"]),
                "reason": "owner_explicitly_switched_to_manual_basis",
            }
        digest = quote_snapshot_digest(snapshot)
        if prior:
            if prior.payload_digest != digest:
                raise OwnerQuoteError("同一表单编号不能提交不同报价，请刷新后重试。", status=409)
            return draft, prior, False
        try:
            expected = int(expected_revision)
        except (TypeError, ValueError):
            raise OwnerQuoteError("页面版本无效，请刷新后重试。", status=409) from None
        if expected != draft.latest_revision:
            raise OwnerQuoteError("报价已在另一窗口更新，请刷新后查看最新版本。", status=409)
        number = draft.latest_revision + 1
        revision = BusinessQuoteRevision.objects.create(draft=draft, owner=owner, revision=number,
                                                         request_key=key, payload_digest=digest, snapshot=snapshot)
        draft.latest_revision = number
        draft.save(update_fields=["latest_revision", "updated_at"])
        return draft, revision, True
