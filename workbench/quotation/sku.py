"""Optional PR27 cost floor. SKU monthly sales are never a unit conversion."""
from decimal import Decimal
import re

from .pricing import QuoteError, decimal, unit


def cost_floor(state, policy):
    if policy is None:
        return None
    if not isinstance(policy, dict) or any(policy.get(k) != state[k] for k in ("product","specification","unit")):
        raise QuoteError("SKU 成本规则与当前品名、规格或单位不一致。")
    unit(policy["unit"])
    per_sku = decimal(policy.get("quote_units_per_sku"),"每 SKU 所含报价单位数",positive=True)
    try:
        from workbench.sku.store import snapshot
    except ModuleNotFoundError as exc:
        if exc.name not in {"workbench.sku","workbench.sku.store"}:
            raise
        raise QuoteError("SKU 成本模块未安装。") from None
    data = snapshot()
    row = next((r for r in data["rows"] if r["sku"] == policy.get("sku") and r.get("active")), None)
    if not row or row.get("status") != "可算" or row.get("market") != policy.get("market") or row.get("landed_cost") is None:
        raise QuoteError("当前市场缺少可核实的 SKU 到岸成本。")
    def widths(value):
        scales = {"mm":1,"毫米":1,"cm":10,"厘米":10}
        return {Decimal(num)*scales[u.lower()] for num,u in re.findall(
            r"(\d+(?:\.\d+)?)\s*(毫米|厘米|mm|cm)",str(value or ""),re.I)}
    requested, catalog = widths(state["specification"]), widths(row.get("size"))
    if requested and catalog and requested.isdisjoint(catalog):
        raise QuoteError("目录 SKU 尺寸与已核实的报价规格不符。")
    evidence = {k:row.get(k) for k in ("sku","market","landed_cost","cost_cny","freight_cny","duty_cny","duty_source","hs_code","duty_hs","duty_hs_from_suggest","size","name")}
    if state.get("market_sku") and state["market_sku"] != row["sku"]:
        raise QuoteError("试销 SKU 与已批准的成本 SKU 不符。")
    if row.get("duty_hs_from_suggest") and policy.get("reviewed_duty_hs") != row.get("duty_hs"):
        raise QuoteError("SKU 关税使用了建议编码，需要核实后在规则中登记对应编码。")
    evidence["duty_hs_reviewed"] = policy.get("reviewed_duty_hs","")
    evidence["quote_units_per_sku"] = str(per_sku)
    floor = decimal(str(row["landed_cost"]),"SKU 到岸成本",positive=True) / per_sku
    return floor, evidence
