"""Conservative demand-side market guidance; never substitutes for profit data."""
from __future__ import annotations

from .metrics import DEMAND_FLOOR_USD

def build_advice(skus: list[dict], matrix_rows: list[dict]) -> list[dict]:
    by_hs6 = {row["hs6"]: row["markets"] for row in matrix_rows}
    results = []
    for sku in skus:
        hs6 = sku.get("hs6")
        if not hs6:
            results.append({
                "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
                "kind": "unclassified", "markets": [],
                "text": "尚无可用 HS6 编码，需求侧数据未判断。",
            })
            continue
        cells = by_hs6.get(hs6, {})
        known = list(cells.values())
        if not known or all(cell.get("import_value") is None for cell in known):
            results.append({
                "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
                "hs6": hs6, "kind": "demand_unknown", "markets": known,
                "text": "所选市场尚无完整金额数据；未返回或金额缺失不等于没有需求。",
            })
            continue
        complete = [cell for cell in known if cell.get("coverage_complete") and cell.get("import_value") is not None]
        partial = [cell for cell in known if cell.get("import_value") is not None and not cell.get("coverage_complete")]
        if not complete:
            results.append({
                "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
                "hs6": hs6, "kind": "partial_demand", "markets": partial,
                "text": "目前只有部分报告国金额，不能把部分合计当成完整市场容量或据此排序。",
            })
            continue
        year = max(cell["source_year"] for cell in complete)
        ranked = sorted((cell for cell in complete if cell["source_year"] == year),
                        key=lambda cell: -cell["import_value"])
        older = [cell for cell in complete if cell["source_year"] != year]
        first = ranked[0]
        leaders = [cell for cell in ranked if cell["import_value"] == first["import_value"]]
        if len(ranked) == 1:
            text = f"{year} 年仅{first['market_name']}有完整进口额（{first['import_value_text']}），不能比较高低。"
        elif first["import_value"] == 0:
            text = f"{year} 年有完整记录的 {len(ranked)} 个市场进口额均为零，不做排名。"
        else:
            label = "、".join(cell["market_name"] for cell in leaders)
            order = "并列最高" if len(leaders) > 1 else "最高"
            text = f"{year} 年有完整记录的 {len(ranked)} 个市场中，{label}进口额{order}（{first['import_value_text']}）。"
        if older:
            text += "未比较其他年份的记录（" + "、".join(f"{c['market_name']} {c['source_year']} 年" for c in older) + "）。"
        if partial:
            text += "报告不全，未参与比较的市场有" + "、".join(c["market_name"] for c in partial) + "。"
        result = {
            "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
            "hs6": hs6, "kind": "demand_fact", "markets": ranked + older + partial,
            "comparison_year": year, "older_markets": [cell["market"] for cell in older],
            "below_floor": [cell["market"] for cell in ranked if cell["import_value"] < DEMAND_FLOOR_USD],
            "partial_markets": [cell["market"] for cell in partial],
            "text": text + "这是该类商品的进口额，不能推算客户订单或本款利润。",
        }
        if len(ranked) > 1 and len(leaders) == 1 and first["import_value"] > 0:
            result["top_market"] = first["market"]
        results.append(result)
    return results
