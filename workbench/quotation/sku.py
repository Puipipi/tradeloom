"""Optional PR27 cost floor. SKU monthly sales are never a unit conversion."""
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
    evidence = {k:row.get(k) for k in ("sku","market","landed_cost","cost_cny","freight_cny","duty_cny","duty_source","hs_code")}
    evidence["quote_units_per_sku"] = str(per_sku)
    floor = decimal(str(row["landed_cost"]),"SKU 到岸成本",positive=True) / per_sku
    return floor, evidence
