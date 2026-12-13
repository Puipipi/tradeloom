"""Conservative demand-side market guidance; never substitutes for profit data."""
from __future__ import annotations

from .metrics import DEMAND_FLOOR_USD

# A known market ranks above unknown, while unknown ranks above a queried zero.
DEMAND_RANK = {"big": 3, "mid": 3, "small": 1, "none": 0}
DEMAND_UNKNOWN = 2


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
        complete = [cell for cell in known if cell.get("coverage_complete")]
        partial = [cell for cell in known if cell.get("import_value") is not None and not cell.get("coverage_complete")]
        ranked = sorted(
            complete,
            key=lambda cell: (DEMAND_RANK.get(cell["level"], DEMAND_UNKNOWN), cell.get("import_value") or 0),
            reverse=True,
        )
        below_floor = [cell for cell in complete if cell.get("import_value") is not None
                       and cell["import_value"] < DEMAND_FLOOR_USD]
        if not ranked:
            results.append({
                "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
                "hs6": hs6, "kind": "partial_demand", "markets": partial,
                "text": "目前只有部分报告国金额，不能把部分合计当成完整市场容量或据此排序。",
            })
            continue
        if partial:
            ranked.extend(sorted(partial, key=lambda cell: cell.get("market", "")))
        results.append({
            "sku_id": sku["id"], "sku": sku["sku"], "name": sku.get("name", ""),
            "hs6": hs6, "kind": "demand_fact", "markets": ranked,
            "top_market": ranked[0]["market"],
            "below_floor": [cell["market"] for cell in below_floor],
            "partial_markets": [cell["market"] for cell in partial],
            "text": (f"{ranked[0]['market_name']} 的完整报告国口径进口额最高："
                     f"{ranked[0]['import_value_text']}（{ranked[0]['source_year']} 年）。"
                     + (f"部分报告国数据另列：{', '.join(cell['market_name'] for cell in partial)}。" if partial else "")
                     + "仅比较完整的需求侧事实，不含成本、税费、售价或渠道，不能单独作为进入市场的决定。"),
        })
    return results
