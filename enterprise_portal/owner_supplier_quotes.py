"""Owner-scoped supplier RFQs and deterministic supplier-backed quote costs."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
from hashlib import sha256
import json
import re
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from .customer_evidence import CustomerEvidenceError, verify_owner_inquiry_quote_source
from .models import BusinessQuoteDraft, OwnerQuoteSourcing, OwnerSupplierReply
from .owner_quotes import OwnerQuoteError, create_quote


_CURRENCY = re.compile(r"^[A-Z]{3}$")
_UNITS = {"yd", "m", "pc"}


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def _text(value, label, limit, *, required=True):
    if not isinstance(value, str):
        raise OwnerQuoteError(f"请填写{label}。")
    result = value.strip()
    if (required and not result) or len(result) > limit or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in result):
        raise OwnerQuoteError(f"请核对{label}。")
    return result


def _decimal(value, label, *, required=True, positive=False):
    if value in (None, "") and not required:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise OwnerQuoteError(f"请核对{label}。")
    try:
        amount = Decimal(value.strip())
    except (InvalidOperation, ValueError):
        raise OwnerQuoteError(f"请核对{label}。") from None
    if not amount.is_finite() or amount < 0 or (positive and amount == 0) or amount > Decimal("1000000000000") or amount.as_tuple().exponent < -8:
        raise OwnerQuoteError(f"请核对{label}。")
    return amount


def _day(value, label, *, required=True):
    if value in (None, "") and not required:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise OwnerQuoteError(f"请填写有效的{label}日期。") from None


def _quantities(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 5:
        raise OwnerQuoteError("请填写 1 至 5 个采购数量档位。")
    parsed = []
    for value in values:
        amount = _decimal(str(value), "数量", positive=True)
        parsed.append(amount)
    parsed = sorted(set(parsed))
    if len(parsed) != len(values):
        raise OwnerQuoteError("采购数量档位不能重复。")
    return [format(value, "f") for value in parsed]


def _source_origin(owner, source):
    if not source:
        return {"type": "owner_manual_quote_need.v1", "owner_id": str(owner.pk)}
    if not isinstance(source, dict) or source.get("type") != "owner_customer_inquiry_review.v1":
        raise OwnerQuoteError("询盘来源无效，请从客户资料页重新打开。")
    if source.get("owner_id") != str(owner.pk):
        raise OwnerQuoteError("询盘来源不属于当前账号。")
    try:
        from workbench.models import Customer
        Customer.objects.select_for_update().filter(pk=source.get("customer_id")).first()
        verified = verify_owner_inquiry_quote_source(owner, source)
    except (CustomerEvidenceError, PermissionDenied) as exc:
        raise OwnerQuoteError("询盘复核或工作簿来源已变化，请重新打开。", status=409) from exc
    return verified


def _rfq(requirements):
    mode = {"stock": "现货", "dye": "染色"}[requirements["mode"]]
    quantities = "、".join(requirements["quantities"])
    return (f"请为{requirements['item_label']}（{requirements['specification']}），{mode}，"
            f"按{requirements['quote_unit']}分别报价数量档 {quantities}。请注明供应商名称及原始报价凭据、"
            "报价/有效日期、币种与计价单位、数量门槛和单色起订量、样品费用与包含方式、税费口径、"
            "每档总运费及交期。此内容仅为可复制询价草稿，尚未发送。")


@transaction.atomic
def create_sourcing(owner, data, *, source=None):
    key = _text(data.get("request_key"), "表单编号", 32)
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise OwnerQuoteError("表单已失效，请刷新后重试。")
    origin = _source_origin(owner, source)
    requirements = {
        "customer_label": _text(data.get("customer_label"), "客户称呼", 160),
        "item_label": _text(data.get("item_label"), "商品", 200),
        "quote_unit": _text(data.get("quote_unit"), "报价单位", 80),
        "specification": _text(data.get("specification"), "已确认规格", 500),
        "mode": data.get("mode"),
        "quantities": _quantities([data.get(f"quantity_{i}", "") for i in range(1, 6)
                                    if data.get(f"quantity_{i}", "").strip()]),
    }
    if requirements["mode"] not in ("stock", "dye"):
        raise OwnerQuoteError("请选择现货或染色方案。")
    if requirements["quote_unit"] not in _UNITS:
        raise OwnerQuoteError("供应商核价仅支持 m、yd 或 pc 单位；不猜测其他单位换算。")
    payload = {"requirements": requirements, "origin": origin}
    digest = _digest(payload)
    prior = OwnerQuoteSourcing.objects.filter(owner=owner, request_key=key).first()
    if prior:
        if prior.payload_digest != digest:
            raise OwnerQuoteError("同一表单编号不能提交不同询价。", status=409)
        return prior, False
    try:
        with transaction.atomic():
            row = OwnerQuoteSourcing.objects.create(owner=owner, request_key=key, payload_digest=digest,
                requirements=requirements, origin=origin, rfq_text=_rfq(requirements))
            return row, True
    except IntegrityError:
        prior = OwnerQuoteSourcing.objects.filter(owner=owner, request_key=key).first()
        if prior and prior.payload_digest == digest:
            return prior, False
        raise OwnerQuoteError("同一表单编号已用于其他询价。", status=409) from None


@transaction.atomic
def add_supplier_reply(owner, sourcing_id, data, applies_to):
    try:
        sourcing = OwnerQuoteSourcing.objects.get(pk=UUID(str(sourcing_id)), owner=owner)
    except (OwnerQuoteSourcing.DoesNotExist, TypeError, ValueError):
        raise OwnerQuoteError("找不到此用户的询价记录。", status=404) from None
    _source_origin(owner, sourcing.origin if sourcing.origin.get("type") == "owner_customer_inquiry_review.v1" else None)
    req = sourcing.requirements
    key = _text(data.get("request_key"), "表单编号", 32)
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise OwnerQuoteError("表单已失效，请刷新后重试。")
    currency = data.get("currency", "")
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise OwnerQuoteError("请填写三位大写回复币种代码。")
    unit = data.get("unit", "")
    if unit not in _UNITS:
        raise OwnerQuoteError("供应商单位仅支持 m、yd 或 pc。")
    if (unit == "pc") != (req["quote_unit"] == "pc"):
        raise OwnerQuoteError("件与长度之间没有获准的换算依据。")
    applies = _quantities(applies_to)
    if set(applies) - set(req["quantities"]):
        raise OwnerQuoteError("供应商回复适用的数量档不属于此询价。")
    source_date = _day(data.get("source_date"), "供应商报价")
    valid_until = _day(data.get("valid_until"), "供应商有效期")
    today = timezone.localdate().isoformat()
    if source_date > today or valid_until < source_date:
        raise OwnerQuoteError("供应商报价日期不能晚于今天，且有效期须不早于报价日。")
    tax_basis = data.get("tax_basis")
    if tax_basis not in ("included", "excluded"):
        raise OwnerQuoteError("请明确供应商税费是已含还是未含。")
    tax_rate = _decimal(data.get("tax_rate"), "税率", required=tax_basis == "excluded")
    if tax_rate is not None and tax_rate > 1:
        raise OwnerQuoteError("税率按 0 至 1 的小数填写。")
    sample_included = data.get("sample_fee_included_in_quote")
    if sample_included not in ("yes", "no"):
        raise OwnerQuoteError("请明确是否将供应商另收的本档样费计入客户报价总成本。")
    terms = {
        "supplier": _text(data.get("supplier"), "供应商", 120),
        "reference": _text(data.get("reference"), "供应商报价编号", 200),
        "source": _text(data.get("source"), "供应商原始回复或凭据", 4000),
        "source_date": source_date, "valid_until": valid_until,
        "unit": unit, "currency": currency,
        "unit_price": format(_decimal(data.get("unit_price"), "供应商单价", positive=True), "f"),
        "min_quantity": format(_decimal(data.get("min_quantity"), "最低数量", positive=True), "f"),
        "moq_per_color": format(_decimal(data.get("moq_per_color"), "单色起订量", positive=True), "f"),
        "tax_basis": tax_basis, "tax_rate": format(tax_rate, "f") if tax_rate is not None else "",
        "freight": format(_decimal(data.get("freight"), "本档总运费"), "f"),
        "sample_fee": format(_decimal(data.get("sample_fee"), "样品费用"), "f"),
        "sample_fee_included_in_quote": sample_included == "yes",
        "sample_terms": _text(data.get("sample_terms"), "样品费用依据/条件", 500),
        "lead_time": _text(data.get("lead_time"), "交期", 200),
        "mode": data.get("mode"), "specification": _text(data.get("specification"), "供应商规格", 500),
        "applies_to": applies,
    }
    if terms["mode"] != req["mode"] or terms["specification"] != req["specification"]:
        raise OwnerQuoteError("回复规格或现货/染色方案与当前询价不匹配。")
    payload = {"sourcing_id": str(sourcing.pk), "terms": terms}
    digest = _digest(payload)
    prior = OwnerSupplierReply.objects.filter(owner=owner, request_key=key).first()
    if prior:
        if prior.payload_digest != digest:
            raise OwnerQuoteError("同一表单编号不能提交不同供应商回复。", status=409)
        return prior, False
    try:
        with transaction.atomic():
            row = OwnerSupplierReply.objects.create(owner=owner, sourcing=sourcing, request_key=key,
                                                     payload_digest=digest, terms=terms)
            return row, True
    except IntegrityError:
        prior = OwnerSupplierReply.objects.filter(owner=owner, request_key=key).first()
        if prior and prior.payload_digest == digest:
            return prior, False
        raise OwnerQuoteError("同一表单编号已用于其他供应商回复。", status=409) from None


def _unit_factor(source, target):
    if source == target:
        return Decimal(1)
    meters = {"m": Decimal(1), "yd": Decimal("0.9144")}
    if source not in meters or target not in meters:
        raise OwnerQuoteError("件数与长度之间缺少换算依据。")
    return meters[source] / meters[target]


@transaction.atomic
def create_customer_quote(owner, sourcing_id, data, *, selected_replies):
    request_key = data.get("request_key", "")
    if not isinstance(request_key, str) or not re.fullmatch(r"[a-f0-9]{32}", request_key):
        raise OwnerQuoteError("表单已失效，请刷新后重试。")
    try:
        sourcing_uuid = UUID(str(sourcing_id))
    except (TypeError, ValueError):
        raise OwnerQuoteError("找不到此用户的询价记录。", status=404) from None
    request_digest = _digest({
        "sourcing_id": str(sourcing_uuid), "currency": data.get("quote_currency"),
        "valid_until": data.get("valid_until"), "price_precision": data.get("price_precision"),
        "quantities": [data.get(f"quantity_{i}", "") for i in range(1, 6)],
        "margins": [data.get(f"margin_{i}", "") for i in range(1, 6)],
        "replies": selected_replies,
    })
    prior_draft = BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=request_key).first()
    if prior_draft:
        prior_revision = prior_draft.revisions.filter(owner=owner, revision=1).first()
        prior_basis = prior_revision.snapshot.get("supplier_basis", {}) if prior_revision else {}
        if prior_basis.get("request_digest") == request_digest:
            return prior_draft, prior_revision, False
        raise OwnerQuoteError("同一表单编号不能提交不同的供应商报价。", status=409)
    try:
        sourcing = OwnerQuoteSourcing.objects.get(pk=sourcing_uuid, owner=owner)
    except (OwnerQuoteSourcing.DoesNotExist, TypeError, ValueError):
        raise OwnerQuoteError("找不到此用户的询价记录。", status=404) from None
    origin = _source_origin(owner, sourcing.origin if sourcing.origin.get("type") == "owner_customer_inquiry_review.v1" else None)
    req = sourcing.requirements
    quantities = _quantities([data.get(f"quantity_{i}", "") for i in range(1, 6)
                              if data.get(f"quantity_{i}", "").strip()])
    if quantities != req["quantities"]:
        raise OwnerQuoteError("报价数量档必须与此询价需求完全一致。")
    valid_until = _day(data.get("valid_until"), "客户报价有效")
    today = timezone.localdate().isoformat()
    if valid_until < today:
        raise OwnerQuoteError("客户报价有效期须为今天或以后。")
    if len(selected_replies) != len(quantities):
        raise OwnerQuoteError("请为每个数量档选择一份供应商回复。")
    replies = []
    for qty in quantities:
        raw_id = selected_replies.get(qty)
        try:
            reply = OwnerSupplierReply.objects.get(pk=UUID(str(raw_id)), owner=owner, sourcing=sourcing)
        except (OwnerSupplierReply.DoesNotExist, TypeError, ValueError):
            raise OwnerQuoteError("所选供应商回复不存在或不属于此询价。", status=404) from None
        terms = reply.terms
        if terms["valid_until"] < today or terms["valid_until"] < valid_until:
            raise OwnerQuoteError("供应商回复已过期或不能覆盖客户报价有效期，请补充有效的新回复。", status=409)
        if qty not in terms["applies_to"] or terms["mode"] != req["mode"] or terms["specification"] != req["specification"]:
            raise OwnerQuoteError("供应商回复不适用于此规格、方案或数量档。")
        if terms["currency"] != data.get("quote_currency"):
            raise OwnerQuoteError("供应商回复币种须与报价币种一致；此流程不猜测汇率。")
        if terms["unit"] not in _UNITS:
            raise OwnerQuoteError("供应商计价单位无法核实。")
        amount = Decimal(qty)
        with localcontext() as context:
            context.prec = 60
            context.rounding = ROUND_CEILING
            factor = _unit_factor(req["quote_unit"], terms["unit"])
            supplier_quantity = amount * factor
        if req["quote_unit"] == "pc":
            common_amount = amount
            minimum = max(Decimal(terms["min_quantity"]), Decimal(terms["moq_per_color"]))
        else:
            meter_factor = {"m": Decimal(1), "yd": Decimal("0.9144")}
            common_amount = amount * meter_factor[req["quote_unit"]]
            minimum = max(Decimal(terms["min_quantity"]), Decimal(terms["moq_per_color"])) * meter_factor[terms["unit"]]
        if common_amount < minimum:
            raise OwnerQuoteError("该数量档低于供应商最低数量或单色起订量。")
        with localcontext() as context:
            context.prec = 60
            goods = Decimal(terms["unit_price"]) * supplier_quantity
            if terms["tax_basis"] == "excluded":
                if not terms["tax_rate"]:
                    raise OwnerQuoteError("供应商未含税单价缺少税率，不能计算。")
                goods *= Decimal(1) + Decimal(terms["tax_rate"])
            sample_fee = Decimal(terms["sample_fee"])
            if sample_fee and not terms["sample_fee_included_in_quote"]:
                raise OwnerQuoteError("此版本不能安全地把单列样费写入现有 ERP 报价行；请取得样费已含的回复，或先补齐支持独立样费行的报价路径。", status=409)
            exact_cost = (goods + Decimal(terms["freight"]) + (sample_fee if terms["sample_fee_included_in_quote"] else Decimal(0))) / amount
            # Existing quote storage is Decimal-based. Round only upward at 28 places to avoid understating cost.
            cost = exact_cost.quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
        replies.append((qty, reply, cost))
    precision = data.get("price_precision", "")
    if not isinstance(precision, str) or len(precision) != 1 or precision not in "0123456":
        raise OwnerQuoteError("请明确填写 0 至 6 位报价小数精度。")
    payload = {
        "type": "supplier_quote_basis.v1", "sourcing_id": str(sourcing.pk),
        "sourcing_digest": sourcing.payload_digest,
        "origin": origin,
        "tiers": [{"quantity": qty, "reply_id": str(reply.pk), "reply_digest": reply.payload_digest,
                   "terms": reply.terms, "unit_cost": format(cost, "f")} for qty, reply, cost in replies],
        "sample_fee_policy": "explicitly_allocated_to_customer_quote_cost; separate nonzero fee unsupported",
        "cost_rounding": "ROUND_CEILING unit conversion at 60 digits then unit cost at 28 decimal places",
        "request_digest": request_digest,
        "currency": data["quote_currency"], "unit": req["quote_unit"],
    }
    raw = {
        "customer_label": req["customer_label"], "item_label": req["item_label"],
        "quote_unit": req["quote_unit"], "quote_currency": data["quote_currency"],
        "quote_date": today, "valid_until": valid_until,
        "basis_evidence": f"供应商询价 {sourcing.pk}；回复凭据 " + "、".join(x[1].terms["reference"] for x in replies),
        "basis_date": min(x[1].terms["source_date"] for x in replies),
        "basis_valid_until": min(x[1].terms["valid_until"] for x in replies),
        "basis_currency": data["quote_currency"], "price_precision": precision,
    }
    for i, (qty, _reply, cost) in enumerate(replies, 1):
        raw[f"quantity_{i}"] = qty
        raw[f"cost_{i}"] = format(cost, "f")
        raw[f"margin_{i}"] = data.get(f"margin_{i}", "")
    for i in range(len(replies) + 1, 6):
        raw[f"quantity_{i}"] = raw[f"cost_{i}"] = raw[f"margin_{i}"] = ""
    # The ordinary quote revision remains the canonical immutable customer quote and ERP source.
    return create_quote(owner, raw, data.get("request_key", ""), origin={
        "type": "owner_supplier_sourcing.v1", "sourcing_id": str(sourcing.pk), "source": origin,
    }, supplier_basis=payload)
