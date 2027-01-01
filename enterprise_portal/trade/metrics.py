"""Demand metrics derived from immutable, owner-scoped raw observations."""
from __future__ import annotations

from . import client

DEMAND_SMALL_USD = 20_000_000
DEMAND_BIG_USD = 300_000_000
DEMAND_FLOOR_USD = 5_000_000


def money_text(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 100_000_000:
        return f"{value / 100_000_000:.2f} 亿美元"
    if value >= 10_000:
        return f"{value / 10_000:.0f} 万美元"
    return f"{value:.0f} 美元"


def demand_level(value: float | None) -> tuple[str, str]:
    if value is None:
        return "unknown", "需求未知"
    if value <= 0:
        return "none", "已查询，无进口额"
    if value < DEMAND_SMALL_USD:
        return "small", "小"
    if value < DEMAND_BIG_USD:
        return "mid", "中"
    return "big", "大"


def _year_values(records: list[dict], reporters: set[int], partner: int) -> dict[int, dict]:
    values: dict[int, dict] = {}
    for record in records:
        if record["reporter_code"] not in reporters or record["partner_code"] != partner:
            continue
        year = int(record["period"])
        bucket = values.setdefault(year, {
            "value": 0.0, "observed": set(), "valued": set(), "weight": 0.0,
            "weight_reported": set(), "sources": set(), "observed_sources": set(),
        })
        bucket["observed"].add(record["reporter_code"])
        source = str(record.get("source") or "").strip() or "未登记"
        bucket["observed_sources"].add(source)
        if record["primary_value"] is None:
            continue
        bucket["sources"].add(source)
        bucket["valued"].add(record["reporter_code"])
        bucket["value"] += float(record["primary_value"])
        weight = record.get("net_wgt")
        if weight is not None:
            bucket["weight"] += float(weight)
            bucket["weight_reported"].add(record["reporter_code"])
    return values


def market_metrics(records: list[dict], market: str) -> dict | None:
    reporters = set(client.MARKET_REPORTERS.get(market, ()))
    if not reporters:
        return None
    world = _year_values(records, reporters, client.PARTNER_WORLD)
    china = _year_values(records, reporters, client.PARTNER_CHINA)
    if not world:
        return None
    years = sorted(year for year, item in world.items() if item["valued"])
    def report_coverage(year, data, other):
        world_data = data.get(year, {})
        partner_data = other.get(year, {})
        return {
            "year": year,
            "world_observed": len(world_data.get("observed", set())),
            "world_valued": len(world_data.get("valued", set())),
            "world_expected": len(reporters),
            "china_observed": len(partner_data.get("observed", set())),
            "china_valued": len(partner_data.get("valued", set())),
            "china_expected": len(reporters),
            "world_complete": len(world_data.get("valued", set())) == len(reporters),
            "china_complete": len(partner_data.get("valued", set())) == len(reporters),
        }
    annual_coverage = [report_coverage(year, world, china) for year in sorted(world, reverse=True)]
    if not years:
        year = max(world)
        coverage = report_coverage(year, world, china)
        return {
            "market": market, "market_name": client.market_label(market),
            "import_value": None, "import_value_text": "—",
            "growth": None, "growth_text": "—", "cn_share": None,
            "cn_share_text": "—", "unit_price": None, "unit_price_text": "—",
            "level": "unknown", "level_text": "金额缺失",
            "sources": sorted(world[year]["observed_sources"]),
            "source_year": year, "years": [year], "observations": len(world[year]["observed"]),
            "reporter_count": coverage["world_observed"], "reporter_expected": len(reporters),
            "valued_count": coverage["world_valued"], "china_valued_count": coverage["china_valued"],
            "china_reporter_count": coverage["china_observed"], "china_reporter_expected": len(reporters),
            "coverage_complete": False, "annual_coverage": annual_coverage,
        }
    latest = years[-1]
    value = world[latest]["value"]
    previous = latest - 1 if latest - 1 in world else None
    growth = None
    if (previous is not None and world[latest]["valued"] == reporters
            and world[previous]["valued"] == reporters and world[previous]["value"] > 0):
        growth = round((value - world[previous]["value"]) / world[previous]["value"], 4)
    latest_coverage = report_coverage(latest, world, china)
    china_year = china.get(latest)
    china_value = (china_year["value"] if china_year is not None
                   and china_year["valued"] == reporters else None)
    china_share = (round(china_value / value, 4) if latest_coverage["world_complete"]
                   and value > 0 and china_value is not None and china_value <= value else None)
    weight = world[latest]["weight"] if world[latest]["valued"] == reporters and world[latest]["weight_reported"] == reporters else 0
    unit_price = round(value / weight, 4) if weight > 0 else None
    level, level_text = demand_level(value if latest_coverage["world_complete"] else None)
    return {
        "market": market, "market_name": client.market_label(market),
        "reporter_count": latest_coverage["world_observed"], "reporter_expected": len(reporters),
        "valued_count": latest_coverage["world_valued"], "china_valued_count": latest_coverage["china_valued"],
        "china_reporter_count": latest_coverage["china_observed"],
        "china_reporter_expected": len(reporters),
        "coverage_complete": latest_coverage["world_complete"],
        "annual_coverage": annual_coverage,
        "sources": sorted(world[latest]["sources"]),
        "import_value": round(value, 2),
        "import_value_text": money_text(value), "growth": growth,
        "growth_text": "—" if growth is None else f"{growth * 100:+.1f}%",
        "cn_value": None if china_value is None else round(china_value, 2),
        "cn_share": china_share,
        "cn_share_text": "—" if china_share is None else f"{china_share * 100:.1f}%",
        "unit_price": unit_price,
        "unit_price_text": "—" if unit_price is None else f"{unit_price:.2f} USD/kg",
        "level": level, "level_text": level_text, "source_year": latest,
        "years": years, "observations": len(world),
    }


def matrix(records: list[dict], hs6_list: list[str], markets: list[str] | None = None) -> list[dict]:
    requested_markets = list(client.MARKET_ORDER) if markets is None else markets
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(record["hs6"], []).append(record)
    rows = []
    for hs6 in hs6_list:
        bucket = grouped.get(hs6, [])
        cells = {}
        for market in requested_markets:
            metric = market_metrics(bucket, market)
            if metric is not None:
                cells[market] = metric
        years = sorted({int(record["period"]) for record in bucket}, reverse=True)
        rows.append({"hs6": hs6, "markets": cells, "years": years,
                     "has_data": any(cell.get("import_value") is not None for cell in cells.values())})
    return rows


def coverage(hs6_entries: list[dict], matrix_rows: list[dict]) -> dict:
    total = len(hs6_entries)
    filled = sum(bool(row["has_data"]) for row in matrix_rows)
    years = [year for row in matrix_rows for year in row["years"]]
    partial_cells = [cell for row in matrix_rows for cell in row["markets"].values()
                     if cell.get("import_value") is not None and not cell.get("coverage_complete")]
    return {
        "hs6_total": total, "hs6_with_data": filled,
        "hs6_missing": sorted(row["hs6"] for row in matrix_rows if not row["has_data"]),
        "latest_year": max(years) if years else None,
        "earliest_year": min(years) if years else None,
        "partial_market_cells": len(partial_cells),
    }


def demand_for(hs6: str | None, market: str, matrix_rows: list[dict]) -> dict | None:
    for row in matrix_rows:
        if hs6 and row["hs6"] == hs6:
            return row["markets"].get(market)
    return None
