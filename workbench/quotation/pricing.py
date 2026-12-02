"""Deterministic, single-colour quotation arithmetic. All FX rates are CNY per currency unit."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
import os
import re
from pathlib import Path

from django.conf import settings
from django.utils import timezone


class QuoteError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


UNITS = {"yd": "码", "m": "米", "pc": "件"}
MODES = {"stock": "现货", "dye": "按色号染色", "undecided": "现货或染色待确认"}


def word(value, label, limit=250, required=True):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value.strip()) > limit or required and not value.strip():
        raise QuoteError(f"请核对{label}。")
    return value.strip()


def decimal(value, label, *, positive=False):
    if not isinstance(value, (int, str, Decimal)) or isinstance(value, bool):
        raise QuoteError(f"请核对{label}。")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise QuoteError(f"请核对{label}。") from None
    if (not result.is_finite() or result < 0 or positive and result == 0
            or result > 10**12 or result.as_tuple().exponent < -8):
        raise QuoteError(f"请核对{label}。")
    return result


def unit(value):
    if not isinstance(value, str) or value not in UNITS:
        raise QuoteError("请选择米、码或件。")
    return value


def factor(source, target):
    if source == target:
        return Decimal(1)
    meters = {"yd": Decimal("0.9144"), "m": Decimal(1)}
    if source not in meters or target not in meters:
        raise QuoteError("件数与长度之间缺少换算依据。")
    return meters[source] / meters[target]


def quantities(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 20:
        raise QuoteError("请填写 1 至 20 个报价数量档位。")
    parsed = sorted({decimal(value, "数量", positive=True) for value in values})
    if len(parsed) != len(values):
        raise QuoteError("报价数量档位重复。")
    return [format(v, "f") for v in parsed]


def currency(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z]{3}", value):
        raise QuoteError("请填写三位大写货币代码。")
    return value


def basis_date(value):
    if value in (None,""):
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError,ValueError):
        raise QuoteError("请填写有效的成本依据日期。") from None


def check_basis_validity(tier, quote_valid_until):
    cutoff = tier.get("basis_valid_until")
    if cutoff and (cutoff < timezone.localdate().isoformat() or cutoff < quote_valid_until):
        raise QuoteError("成本依据已过期或早于报价有效期，请补充更新的依据。",409)


def normalized_reply(data, quote_unit):
    if not isinstance(data, dict):
        raise QuoteError("供应商回复格式不正确。")
    result = {key: word(data.get(key), label, limit) for key, label, limit in
              [("supplier", "供应商", 120), ("source", "供应商原始回复或凭据", 4000)]}
    result["source_date"] = basis_date(data.get("source_date"))
    result["valid_until"] = basis_date(data.get("valid_until"))
    result["extension_until"] = basis_date(data.get("extension_until"))
    result["extension_reference"] = word(data.get("extension_reference"),"供应商或获批延期依据",500,False)
    if result["extension_until"] and not result["extension_reference"]:
        raise QuoteError("延长成本有效期需要新凭据。")
    if result["source_date"] and result["source_date"] > timezone.localdate().isoformat():
        raise QuoteError("成本依据日期不能晚于今天。")
    result["unit"] = unit(data.get("unit"))
    result["currency"] = currency(data.get("currency"))
    result["mode"] = data.get("mode")
    if result["mode"] not in ("stock", "dye"):
        raise QuoteError("请确认供应商回复适用现货或染色。")
    for key in ["unit_price", "min_quantity", "moq_per_color", "sample_fee", "freight", "tax_rate"]:
        raw = data.get(key)
        result[key] = None if raw in ("", None) else format(decimal(raw, key, positive=key=="unit_price"), "f")
    if result["tax_rate"] is not None and Decimal(result["tax_rate"]) > 1:
        raise QuoteError("税率按 0 至 1 的小数填写。")
    result["tax_basis"] = data.get("tax_basis", "unknown")
    if result["tax_basis"] not in ("included", "excluded", "unknown"):
        raise QuoteError("请核对含税口径。")
    result["lead_time"] = word(data.get("lead_time"), "交期", 120, False)
    result["public_sample_terms"] = word(data.get("public_sample_terms"),"可对外打样说明",300,False)
    result["sample_terms"] = word(data.get("sample_terms"), "打样条件", 300, False)
    result["applies_to"] = quantities(data["applies_to"]) if data.get("applies_to") else []
    conversion = factor(quote_unit, result["unit"])
    result["price_per_quote_unit"] = (format(Decimal(result["unit_price"]) * conversion, ".8f")
                                       if result["unit_price"] else None)
    return result


def rules():
    policies = getattr(settings, "TRADELOOM_QUOTE_RULES", {})
    path = os.environ.get("TRADELOOM_QUOTE_RULES_FILE")
    if path:
        try:
            policies = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise QuoteError("报价规则文件无法读取。") from None
    if not isinstance(policies, dict):
        raise QuoteError("报价规则配置无效。")
    return policies


def pricing(state, data):
    rule_id = word(data.get("rule_id"), "已批准的规则编号")
    rule = rules().get(rule_id)
    if not isinstance(rule, dict) or rule.get("approved") is not True:
        raise QuoteError("缺少已批准的报价规则。")
    margin = decimal(rule.get("margin"), "批准毛利率")
    if margin >= 1:
        raise QuoteError("批准毛利率必须小于 1。")
    out = currency(rule.get("currency"))
    fx = rule.get("cny_per_currency")
    if not isinstance(fx, dict) or ("CNY" in fx and decimal(fx["CNY"], "人民币汇率") != 1):
        raise QuoteError("缺少有效的批准汇率。")
    def rate(ccy):
        return Decimal(1) if ccy == "CNY" else decimal(fx.get(ccy), "批准汇率", positive=True)
    precision = rule.get("unit_precision")
    if type(precision) is not int or not 0 <= precision <= 6:
        raise QuoteError("请配置单价小数位数。")
    try:
        valid = date.fromisoformat(str(data.get("valid_until")))
        if valid < timezone.localdate():
            raise ValueError
    except ValueError:
        raise QuoteError("有效期必须是今天或以后的日期。") from None
    selected = data.get("reply_by_quantity", {})
    if not isinstance(selected, dict) or set(selected) - set(state["quantities"]):
        raise QuoteError("请为每个数量档选择供应商回复。")
    if not state.get("specification_reviewed") or not state["specification"] or state["mode"] == "undecided":
        raise QuoteError("请先确认规格及现货或染色方案。")
    if state["mode"] == "dye" and not state["color_code"]:
        raise QuoteError("染色报价需要已确认的色号。")
    from .sku import cost_floor
    sku = cost_floor(state,rule.get("sku_floor"))
    tiers = []
    for qty in state["quantities"]:
        prior = state.get("pricing") or {}
        previous = next((t for t in prior.get("tiers",[]) if t["quantity"] == qty),None)
        choice = selected.get(qty, "retain" if previous else "pending")
        if choice in ("pending",""):
            continue
        if choice == "retain":
            if not previous or prior.get("approved_rule") != rule or prior.get("sku_evidence") != (sku[1] if sku else None) or prior["valid_until"] != valid.isoformat():
                raise QuoteError("规则、有效期或成本依据已变化，请重新核算该档。")
            check_basis_validity(previous,valid.isoformat())
            tiers.append(previous)
            continue
        if choice == "stock_sku":
            stock = rule.get("stock_terms")
            if state["mode"] != "stock" or not sku or not isinstance(stock,dict):
                raise QuoteError("现货缺少已批准的 SKU 成本或供货条件，请向供应商询价。")
            available = decimal(stock.get("available"),"现货可供数量")
            if Decimal(qty) > available:
                raise QuoteError("该档数量超过已批准的现货可供数量。")
            reply = normalized_reply({**stock,"mode":"stock","supplier":"SKU 库存","source":sku[1]["sku"],
                        "unit":state["unit"],"unit_price":"1","currency":"CNY"},state["unit"])
            reply["id"] = "stock_sku"
            reply["unit_price"] = str(sku[0])
        else:
            reply = next((r for r in state["replies"] if r["id"] == choice), None)
        if not reply or reply["mode"] != state["mode"] or (reply["applies_to"] and qty not in reply["applies_to"]):
            raise QuoteError("所选供应商回复不适用于该档数量或方案。")
        basis = {"basis_source_date":reply.get("source_date",""),
                 "basis_valid_until":reply.get("extension_until") or reply.get("valid_until",""),
                 "basis_review":word(data.get("reason"),"本档核价依据",800),
                 "basis_source":reply["source"],"basis_extension_reference":reply.get("extension_reference","")}
        check_basis_validity(basis,valid.isoformat())
        needed = ["unit_price", "min_quantity", "moq_per_color", "sample_fee", "freight", "lead_time","sample_terms"]
        if reply["tax_basis"] == "unknown" or reply["tax_basis"] == "excluded" and reply["tax_rate"] is None or any(reply[k] in (None, "") for k in needed):
            raise QuoteError("供应商单价、数量门槛、单色起订量、打样、税费、运费或交期尚未核实。")
        amount = Decimal(qty)
        supplier_qty = amount * factor(state["unit"], reply["unit"])
        if supplier_qty < max(Decimal(reply["moq_per_color"]), Decimal(reply["min_quantity"])):
            raise QuoteError("该档数量低于供应商起订量。")
        cost = Decimal(reply["unit_price"]) * supplier_qty
        if reply["tax_basis"] == "excluded":
            cost *= 1 + Decimal(reply["tax_rate"])
        sample = Decimal(reply["sample_fee"])
        if rule.get("sample_policy") not in ("included", "separate"):
            raise QuoteError("请配置打样费用分摊方式。")
        combined = cost + Decimal(reply["freight"]) + (sample if rule["sample_policy"] == "included" else 0)
        exchange = rate(reply["currency"]) / rate(out)
        unit_cost = combined * exchange / amount
        if sku:
            unit_cost = max(unit_cost, sku[0] / rate(out))
        price = (unit_cost / (1-margin)).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_CEILING)
        tiers.append({**basis,"quantity":qty, "unit_price":format(price, "f"), "total":format(price*amount,"f"),
                      "sample_extra": format((sample * exchange if rule["sample_policy"]=="separate" else Decimal(0)).quantize(Decimal(".01"), rounding=ROUND_CEILING),"f"),
                      "sample_terms":reply["public_sample_terms"] or ("样费已含" if rule["sample_policy"]=="included" else "样费另列"),
                      "tax_terms":"货价已计入已核实的供应端税费","freight_terms":"已含本档核实的运费",
                      "margin_percent":format(((price-unit_cost)/price*100).quantize(Decimal(".0001")),"f"),
                      "lead_time":reply["lead_time"], "reply_id":reply["id"], "cost":format(unit_cost*amount,"f")})
    if not tiers:
        raise QuoteError("请明确选择至少一个已可核算的档位。")
    return {"rule_id":rule_id, "approved_rule":rule, "sku_evidence":sku[1] if sku else None, "currency":out, "valid_until":valid.isoformat(), "tiers":tiers}
