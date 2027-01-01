"""Owner-scoped selection, refresh and readback for Comtrade demand data."""
from __future__ import annotations

import logging
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerTradeRun, OwnerTradeSnapshot

from . import client, metrics, advice

logger = logging.getLogger(__name__)
MAX_SKUS = 20
MAX_LOOKBACK_YEARS = 5
SYNC_BATCH = 1
_SKU_ID = re.compile(r"^[a-f0-9]{32}$")


class TradeRequestError(ValueError):
    """A bounded owner request could not be applied."""


def _validate_selection(owner, sku_ids: object, *, max_count: int = MAX_SKUS) -> tuple[list[dict], list[dict], list[str]]:
    if (not isinstance(sku_ids, list) or not 1 <= len(sku_ids) <= max_count
            or any(not isinstance(value, str) or not _SKU_ID.fullmatch(value) for value in sku_ids)
            or len(set(sku_ids)) != len(sku_ids)):
        raise TradeRequestError("invalid_sku_selection")
    skus = list(OwnerSku.objects.filter(owner=owner, active=True, pk__in=sku_ids).order_by("sku", "id"))
    if len(skus) != len(sku_ids):
        # Does not distinguish another owner's identifier from a missing/inactive one.
        raise TradeRequestError("invalid_sku_selection")
    ids = [sku.pk for sku in skus]
    latest_costs = OwnerSkuCostEntry.objects.filter(sku__owner=owner, sku_id__in=ids).annotate(
        position=Window(
            expression=RowNumber(), partition_by=[F("sku_id")],
            order_by=[F("created_at").desc(), F("id").desc()],
        ),
    ).filter(position=1).values("sku_id", "hs_code")
    cost_by_sku = {row["sku_id"]: row["hs_code"] for row in latest_costs}
    codes: set[str] = set()
    rows, invalid = [], []
    for sku in skus:
        raw = str(cost_by_sku.get(sku.pk) or "").strip()
        hs6 = client.normalize_hs6(raw)
        row = {"id": sku.pk, "sku": sku.sku, "name": sku.name, "hs6": hs6, "raw_hs_code": raw}
        rows.append(row)
        if not raw:
            invalid.append({"id": sku.pk, "sku": sku.sku, "name": sku.name, "reason": "hs6_missing"})
        elif hs6 is None:
            reason = "hs6_too_short" if sum(c.isdecimal() for c in raw) < 6 else "hs6_invalid"
            invalid.append({"id": sku.pk, "sku": sku.sku, "name": sku.name, "reason": reason})
        else:
            codes.add(hs6)
    return rows, invalid, sorted(codes)


def _latest_records(owner, hs6_list: list[str]) -> list[dict]:
    if not hs6_list:
        return []
    rows = OwnerTradeSnapshot.objects.filter(owner=owner, hs6__in=hs6_list, flow="M").order_by().annotate(
        position=Window(
            expression=RowNumber(),
            partition_by=[F("hs6"), F("reporter_code"), F("partner_code"), F("flow"), F("period")],
            order_by=[F("fetched_at").desc(), F("id").desc()],
        ),
    ).filter(position=1)
    return list(rows.values(
        "hs6", "reporter_code", "reporter_name", "partner_code", "partner_name", "flow", "period",
        "primary_value", "net_wgt", "qty", "qty_unit", "source", "fetched_at",
    ))


def _recent_runs(owner) -> list[dict]:
    return [{
        "id": run.pk, "markets": run.markets, "years": run.years, "requested": run.requested,
        "fetched": run.fetched, "observations": run.observations, "failed": run.failed or [],
        "empty": run.empty or [], "status": run.status,
        "created_at": run.created_at.isoformat() if run.created_at else "",
    } for run in OwnerTradeRun.objects.filter(owner=owner)[:5]]


def saved_market_matrix(owner, hs6_codes: list[str]) -> list[dict]:
    """Summarize the owner's saved import snapshots without a provider request."""
    return metrics.matrix(_latest_records(owner, hs6_codes), hs6_codes)


def _latest_attempts(owner, hs6_list: list[str]) -> dict[tuple[str, str], dict]:
    """Keep the most recent status per HS6/market without hiding retained data."""
    if not hs6_list:
        return {}
    result = {}
    runs = OwnerTradeRun.objects.filter(owner=owner).order_by("-updated_at", "-id")[:20]
    for run in runs:
        plan = [(hs6, year) for hs6 in run.hs6_list for year in run.years]
        failures = {(row.get("hs6"), row.get("year")): row.get("code", "trade_unavailable")
                    for row in run.failed or []}
        empties = {(row.get("hs6"), row.get("year")) for row in run.empty or []}
        for hs6, year in plan[:min(run.cursor, len(plan))]:
            if hs6 not in hs6_list:
                continue
            identity = (hs6, year)
            status = "failed" if identity in failures else "empty" if identity in empties else "response"
            for market in run.markets:
                key = (hs6, market)
                if key not in result:
                    result[key] = {"year": year, "status": status, "code": failures.get(identity)}
    return result


def state(owner, sku_ids: list[str] | None = None) -> dict:
    if sku_ids is None:
        sku_ids = list(OwnerSku.objects.filter(owner=owner, active=True).order_by("sku", "id")
                       .values_list("pk", flat=True)[:200])
        if not sku_ids:
            skus, invalid, codes = [], [], []
        else:
            skus, invalid, codes = _validate_selection(owner, sku_ids, max_count=200)
    else:
        skus, invalid, codes = _validate_selection(owner, sku_ids)
    matrix_rows = saved_market_matrix(owner, codes)
    attempts = _latest_attempts(owner, codes)
    advice_rows = advice.build_advice(skus, matrix_rows)
    coverage = metrics.coverage([{"hs6": code} for code in codes], matrix_rows)
    by_code = dict(_hs_entries(skus))
    for row in matrix_rows:
        row.update(by_code.get(row["hs6"], {}))
        row["attempts"] = {
            market: attempts[(row["hs6"], market)]
            for market in client.MARKET_ORDER if (row["hs6"], market) in attempts
        }
    owner_snapshot_count = OwnerTradeSnapshot.objects.filter(owner=owner).count()
    latest_at = OwnerTradeSnapshot.objects.filter(owner=owner).order_by("-fetched_at").values_list("fetched_at", flat=True).first()
    return {
        "markets": [{"code": code, "name": code if code == "EU" else client.market_label(code),
                     "full_name": client.market_label(code), "reporters": len(client.MARKET_REPORTERS[code])}
                    for code in client.MARKET_ORDER],
        "skus": skus, "hs6": matrix_rows, "invalid": invalid, "coverage": coverage,
        "advice": advice_rows, "runs": _recent_runs(owner),
        "snapshot_count": owner_snapshot_count,
        "synced_at": latest_at.isoformat() if latest_at else None,
    }


def _hs_entries(skus: list[dict]) -> list[tuple[str, dict]]:
    grouped: dict[str, dict] = {}
    for sku in skus:
        if hs6 := sku["hs6"]:
            entry = grouped.setdefault(hs6, {"skus": [], "normalized": False})
            entry["skus"].append({"id": sku["id"], "sku": sku["sku"], "name": sku["name"]})
            entry["normalized"] |= sku["raw_hs_code"] != hs6
    return [(hs6, {**entry, "sku_count": len(entry["skus"])}) for hs6, entry in grouped.items()]


def _validate_markets(value: object) -> list[str]:
    if (not isinstance(value, list) or not 1 <= len(value) <= len(client.MARKET_ORDER)
            or any(not isinstance(code, str) or code not in client.MARKET_ORDER for code in value)
            or len(set(value)) != len(value)):
        raise TradeRequestError("invalid_markets")
    return value


def start_or_continue_sync(owner, body: dict) -> dict:
    allowed = {"sku_ids", "markets", "lookback_years", "run_id", "cursor"}
    if set(body) - allowed or not {"sku_ids", "markets", "lookback_years"} <= set(body):
        raise TradeRequestError("invalid_arguments")
    markets = _validate_markets(body["markets"])
    lookback = body["lookback_years"]
    if isinstance(lookback, bool) or not isinstance(lookback, int) or not 1 <= lookback <= MAX_LOOKBACK_YEARS:
        raise TradeRequestError("invalid_lookback")
    skus, invalid, hs6_list = _validate_selection(owner, body["sku_ids"])
    if not hs6_list:
        raise TradeRequestError("no_valid_hs6")
    run_id = body.get("run_id")
    expected_cursor = body.get("cursor", 0)
    if isinstance(expected_cursor, bool) or not isinstance(expected_cursor, int) or expected_cursor < 0:
        raise TradeRequestError("invalid_cursor")
    if run_id is None:
        years = client.default_years(lookback)
        if expected_cursor != 0:
            raise TradeRequestError("invalid_cursor")
        run = OwnerTradeRun.objects.create(
            owner=owner, markets=markets, sku_ids=list(body["sku_ids"]), hs6_list=hs6_list,
            years=years, requested=len(hs6_list) * len(years),
        )
    else:
        if not isinstance(run_id, str) or not re.fullmatch(r"^[a-f0-9]{32}$", run_id):
            raise TradeRequestError("invalid_run")
        try:
            run = OwnerTradeRun.objects.get(owner=owner, pk=run_id)
        except OwnerTradeRun.DoesNotExist as exc:
            raise TradeRequestError("invalid_run") from exc
        if (run.markets != markets or run.sku_ids != list(body["sku_ids"]) or run.hs6_list != hs6_list
                or len(run.years) != lookback or expected_cursor != run.cursor):
            raise TradeRequestError("stale_run")
        years = run.years
    if run.status != "running":
        return {"run_id": run.pk, "cursor": run.cursor, "total": run.requested, "done": True,
                "fetched": 0, "observations": 0, "failed": [], "empty": [],
                "state": state(owner, list(body["sku_ids"]))}

    plan = [(hs6, year) for hs6 in run.hs6_list for year in run.years]
    start_cursor = run.cursor
    chunk = plan[start_cursor:start_cursor + SYNC_BATCH]
    allowed_reporters = {reporter for market in run.markets for reporter in client.MARKET_REPORTERS[market]}
    reporters = tuple(sorted(allowed_reporters))
    successful = 0
    observations = []
    failed, empty = [], []
    for hs6, year in chunk:
        try:
            rows = client.fetch(hs6, year, reporters)
        except client.TradeError as exc:
            logger.warning("Comtrade public preview failed for HS6/year: %s", exc.code)
            failed.append({"hs6": hs6, "year": year, "code": exc.code})
            continue
        valid = [row for row in rows if row["reporter_code"] in allowed_reporters
                 and row["partner_code"] in {client.PARTNER_WORLD, client.PARTNER_CHINA}]
        successful += 1
        if not valid:
            empty.append({"hs6": hs6, "year": year})
        observations.extend(valid)

    unique = {}
    for row in observations:
        key = (row["hs6"], row["reporter_code"], row["partner_code"], row["flow"], row["period"])
        unique[key] = row
    now = timezone.now()
    objects = [OwnerTradeSnapshot(
        owner=owner, run=run, hs6=row["hs6"], reporter_code=row["reporter_code"],
        reporter_name=row["reporter_name"], partner_code=row["partner_code"],
        partner_name=row["partner_name"], flow=row["flow"], period=row["period"],
        primary_value=None if row["primary_value"] is None else Decimal(str(row["primary_value"])),
        net_wgt=None if row["net_wgt"] is None else Decimal(str(row["net_wgt"])),
        qty=None if row["qty"] is None else Decimal(str(row["qty"])),
        qty_unit=row["qty_unit"], source=row["source"], fetched_at=now,
    ) for row in unique.values()]
    with transaction.atomic():
        locked = OwnerTradeRun.objects.select_for_update().get(owner=owner, pk=run.pk)
        if locked.cursor != start_cursor or locked.status != "running":
            raise TradeRequestError("stale_run")
        if objects:
            OwnerTradeSnapshot.objects.bulk_create(objects)
        locked.cursor = start_cursor + len(chunk)
        locked.fetched += successful
        locked.observations += len(objects)
        locked.failed = (locked.failed or []) + failed
        locked.empty = (locked.empty or []) + empty
        if locked.cursor >= locked.requested:
            locked.status = "complete"
        locked.save(update_fields=("cursor", "fetched", "observations", "failed", "empty", "status", "updated_at"))
        run = locked
    return {
        "run_id": run.pk, "cursor": run.cursor, "total": run.requested,
        "done": run.status == "complete", "fetched": successful,
        "observations": len(objects), "failed": failed, "empty": empty,
        "state": state(owner, list(body["sku_ids"])),
    }
