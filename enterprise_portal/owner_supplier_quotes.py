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
from .supplier_checks import offer_block
from .supplier_conversion import YIELD_FIELDS, scales, yield_proof


_CURRENCY = re.compile(r"^[A-Z]{3}$")
_UNITS = {"yd", "m", "pc", "kg"}
_METRES_PER_YARD = Decimal("0.9144")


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
    if not isinstance(value, str) or len(value) > 40 or "_" in value:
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
        raise OwnerQuoteError("供应商核价仅支持 m、yd、kg 或 pc 单位；不猜测其他单位换算。")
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


def freight_scope(basis, freight):
    if basis not in ("", "exworks", "pingshan"):
        raise OwnerQuoteError("请核对运费口径。")
    if basis == "pingshan" and Decimal(freight) != 0:
        raise OwnerQuoteError("已含运费到坪山，另计运费应填 0，不能重复加收。")
    return "pingshan" if basis else "unspecified"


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
        raise OwnerQuoteError("供应商单位仅支持 m、yd、kg 或 pc。")
    if (unit == "pc") != (req["quote_unit"] == "pc"):
        raise OwnerQuoteError("件与长度之间没有获准的换算依据。")
    if not applies_to:
        raise OwnerQuoteError("请在「适用数量档」中至少勾选一档，再追加回复。")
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
    basis = data.get("freight_basis", "")
    if basis:
        freight_scope(basis, terms["freight"])
        terms["freight_basis"] = basis
    for field, values in (("sample_status", ("passed", "failed")), ("delivery_status", ("possible", "impossible"))):
        if data.get(field):
            if data[field] not in values:
                raise OwnerQuoteError("请核对样品和交货结论。")
            terms[field] = data[field]
    if terms["mode"] != req["mode"] or terms["specification"] != req["specification"]:
        raise OwnerQuoteError("回复规格或现货/染色方案与当前询价不匹配。")
    if "kg" in (unit, req["quote_unit"]) and unit != req["quote_unit"]:
        terms.update(yield_proof(req, data))
    elif any(data.get(key) for key in YIELD_FIELDS):
        raise OwnerQuoteError("仅公斤与长度互转时填写实测码数及其依据。")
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


def _yard_budget(raw):
    value = _text(raw, "预算系数", 10, required=False)
    if not value:
        return None
    if not re.fullmatch(r"1\.[0-9]{1,8}", value) or Decimal(value) * _METRES_PER_YARD < 1:
        raise OwnerQuoteError("预算系数请填 1.09361330 至 1.99999999 之间的数，最多 8 位小数。留空按实际长度换算。")
    return Decimal(value).normalize()


def supplier_tier_cost(req, terms, qty):
    """Eligibility and supplier comparisons always use the physical unit ratio."""
    return _tier_costs(req, terms, qty, None)[0]


def _tier_costs(req, terms, qty, yard_budget):
    """Return the physical unit cost and optional budgeted unit cost in the requested unit."""
    # Stored replies may predate the current form. Recheck their cost inputs before
    # showing an eligible tier or saving a customer quote.
    if any(not isinstance(unit, str) or unit not in _UNITS
           for unit in (terms.get("unit"), req.get("quote_unit"))):
        raise OwnerQuoteError("供应商计价单位无法核实。")
    if terms.get("tax_basis") not in ("included", "excluded"):
        raise OwnerQuoteError("供应商税费口径待核实，请确认含税或未含税。")

    def value(key, label, *, positive=False):
        raw = str(terms.get(key, ""))
        # Exact unit round trips can carry 28 decimal places of zero padding.
        if re.fullmatch(r"[0-9]+[.][0-9]+", raw):
            raw = raw.rstrip("0").rstrip(".")
        return _decimal(raw, label, positive=positive)

    amount = _decimal(str(qty), "数量", positive=True)
    price = value("unit_price", "供应商单价", positive=True)
    minimum_qty = max(value("min_quantity", "最低数量", positive=True),
                      value("moq_per_color", "单色起订量", positive=True))
    freight = value("freight", "本档总运费")
    freight_scope(terms.get("freight_basis", ""), freight)
    sample_fee = value("sample_fee", "样品费用")
    with localcontext() as context:
        context.prec = 100
        context.rounding = ROUND_CEILING
        # Keep the conversion ratio intact. Rounding 1 / 0.9144 first can
        # push an exact price over a cent boundary in the customer quote.
        requested_scale, supplier_scale = scales(req["quote_unit"], terms["unit"], req, terms)
        common_amount = amount * requested_scale
        minimum = minimum_qty * supplier_scale
        if common_amount < minimum:
            raise OwnerQuoteError("该数量档低于供应商最低数量或单色起订量。")
        scaled_goods = price * common_amount
        if terms["tax_basis"] == "excluded":
            rate = value("tax_rate", "税率")
            if rate > 1:
                raise OwnerQuoteError("税率按 0 至 1 的小数填写。")
            scaled_goods *= Decimal(1) + rate
        if sample_fee and terms.get("sample_fee_included_in_quote") is not True:
            raise OwnerQuoteError("此版本不能安全地把单列样费写入现有 ERP 报价行；请取得样费已含的回复，或先补齐支持独立样费行的报价路径。", status=409)
        fees = freight + sample_fee
        exact_cost = (scaled_goods + fees * supplier_scale) / (amount * supplier_scale)
        # Existing quote storage is Decimal-based. Round only upward at 28 places to avoid understating cost.
        cost = exact_cost.quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
        if yard_budget is not None and req["quote_unit"] == "m" and terms["unit"] == "yd":
            # Replace the physical ratio for taxed yard goods only. Fixed fees stay per batch.
            budget = (scaled_goods * yard_budget + fees) / amount
            return cost, budget.quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
    return cost, None


@transaction.atomic
def create_customer_quote(owner, sourcing_id, data, *, selected_replies):
    request_key = data.get("request_key", "")
    if not isinstance(request_key, str) or not re.fullmatch(r"[a-f0-9]{32}", request_key):
        raise OwnerQuoteError("表单已失效，请刷新后重试。")
    try:
        sourcing_uuid = UUID(str(sourcing_id))
    except (TypeError, ValueError):
        raise OwnerQuoteError("找不到此用户的询价记录。", status=404) from None
    yard_budget = _yard_budget(data.get("budget_yards_per_metre", ""))
    worksheet = data.get("worksheet_yards_per_metre", "")
    if worksheet:
        if worksheet != "1.0936" or yard_budget is not None:
            raise OwnerQuoteError("表内近似系数与安全预算只能选一种。")
        yard_budget = Decimal(worksheet)
    factor_key = "worksheet_yards_per_metre" if worksheet else "budget_yards_per_metre"
    request_data = {
        "sourcing_id": str(sourcing_uuid), "currency": data.get("quote_currency"),
        "valid_until": data.get("valid_until"), "price_precision": data.get("price_precision"),
        "quantities": [data.get(f"quantity_{i}", "") for i in range(1, 6)],
        "margins": [data.get(f"margin_{i}", "") for i in range(1, 6)],
        "replies": selected_replies,
    }
    # Missing and blank input must still replay quotes created before this option existed.
    if yard_budget is not None:
        request_data[factor_key] = format(yard_budget, "f")
    request_digest = _digest(request_data)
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
    # Replies are keyed by quantity, but margins are positional. Never sort only half a tier.
    submitted = [value.strip() for value in request_data["quantities"]]
    quantities = _quantities([value for value in submitted if value])
    if quantities != req["quantities"] or submitted[:len(quantities)] != quantities:
        raise OwnerQuoteError("报价数量档必须与此询价需求完全一致。")
    valid_until = _day(data.get("valid_until"), "客户报价有效")
    today = timezone.localdate().isoformat()
    if valid_until < today:
        raise OwnerQuoteError("客户报价有效期须为今天或以后。")
    if len(selected_replies) != len(quantities):
        raise OwnerQuoteError("请为每个数量档选择一份供应商回复。")
    replies = []
    budgets = {}
    for qty in quantities:
        raw_id = selected_replies.get(qty)
        try:
            reply = OwnerSupplierReply.objects.get(pk=UUID(str(raw_id)), owner=owner, sourcing=sourcing)
        except (OwnerSupplierReply.DoesNotExist, TypeError, ValueError):
            raise OwnerQuoteError("所选供应商回复不存在或不属于此询价。", status=404) from None
        terms = reply.terms
        if terms["valid_until"] < today or terms["valid_until"] < valid_until:
            raise OwnerQuoteError("供应商回复已过期或不能覆盖客户报价有效期，请补充有效的新回复。", status=409)
        exclusion = offer_block(terms)
        if exclusion:
            raise OwnerQuoteError(exclusion)
        if qty not in terms["applies_to"] or terms["mode"] != req["mode"] or terms["specification"] != req["specification"]:
            raise OwnerQuoteError("供应商回复不适用于此规格、方案或数量档。")
        if terms["currency"] != data.get("quote_currency"):
            raise OwnerQuoteError("供应商回复币种须与报价币种一致；此流程不猜测汇率。")
        cost, budgeted = _tier_costs(req, terms, qty, yard_budget)
        if budgeted is not None:
            budgets[qty] = {factor_key: format(yard_budget, "f"),
                            "physical_unit_cost": format(cost, "f")}
            cost = budgeted
        replies.append((qty, reply, cost))
    if yard_budget is not None and not budgets:
        raise OwnerQuoteError("预算系数仅适用于按米报价且供应商按码计价的数量档，请核对所选回复或清空系数。")
    precision = data.get("price_precision", "")
    if not isinstance(precision, str) or len(precision) != 1 or precision not in "0123456":
        raise OwnerQuoteError("请明确填写 0 至 6 位报价小数精度。")
    payload = {
        "type": "supplier_quote_basis.v1", "sourcing_id": str(sourcing.pk),
        "sourcing_digest": sourcing.payload_digest,
        "origin": origin,
        "tiers": [{"quantity": qty, "reply_id": str(reply.pk), "reply_digest": reply.payload_digest,
                   "terms": reply.terms, "unit_cost": format(cost, "f"), **budgets.get(qty, {})}
                  for qty, reply, cost in replies],
        "sample_fee_policy": "explicitly_allocated_to_customer_quote_cost; separate nonzero fee unsupported",
        "cost_rounding": ("按码计价的材料采用表内近似系数 1.0936，单位成本向上保留 28 位小数" if worksheet else
                          "按码计价的材料采用预算系数，单位成本向上保留 28 位小数" if budgets else
                          "Exact unit ratio, ROUND_CEILING unit cost at 28 decimal places"),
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
