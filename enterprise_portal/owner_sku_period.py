"""Owner-private monthly actual expenses and snapshot-pinned SKU forecasts."""
from datetime import date
from hashlib import sha256
from decimal import Decimal, localcontext
import re

from django.db import transaction
from django.db.models import F

from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuPeriod, OwnerSkuPeriodEstimate
from workbench.sku.catalog import CatalogError, parse_decimal
from workbench.sku.unit_cost import calculate_unit_cost
from .owner_sku_catalog import OwnerSkuCatalogError
from .trade.client import normalize_hs6
from .trade.metrics import DEMAND_FLOOR_USD, money_text
from .trade.service import saved_market_matrix

PERIOD_MARKETS = (("US", "美国"), ("EU", "欧盟五国"), ("GB", "英国"), ("JP", "日本"),
                  ("AU", "澳大利亚"), ("HK", "中国香港"), ("CN", "中国内地"))
PERIOD_FIELDS = ("ad_spend_cny", "returns_cny", "shop_fee_cny", "other_cny")
PERIOD_REQUIRED = ("ad_spend_cny", "returns_cny", "shop_fee_cny")
PERIOD_LABELS = {"ad_spend_cny": "广告花费", "returns_cny": "退货损失",
                 "shop_fee_cny": "店铺月费", "other_cny": "其他费用"}
_MONTH = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
_MARKETS = dict(PERIOD_MARKETS)
_MAX_AMOUNT = Decimal("999999999999.999999")


def _unit_cost(**kwargs):
    with localcontext() as context:
        context.prec = 80
        return calculate_unit_cost(**kwargs)


def normalize_period(market, month):
    market = str(market or "").strip().upper()
    month = str(month or "").strip()
    if market not in _MARKETS:
        raise OwnerSkuCatalogError("请选择有效的目的市场。")
    if not _MONTH.fullmatch(month):
        raise OwnerSkuCatalogError("月份须使用 YYYY-MM 格式。")
    try:
        date.fromisoformat(month + "-01")
    except ValueError as exc:
        raise OwnerSkuCatalogError("月份须使用 YYYY-MM 格式。") from exc
    return market, month


def _amount(raw, label, *, required=False, positive=False, percent=False):
    if raw is not None and len(str(raw)) > 64:
        raise OwnerSkuCatalogError(f"{label}不能超过 64 个字符。")
    try:
        value = parse_decimal(raw, label, percent=percent)
    except CatalogError as exc:
        raise OwnerSkuCatalogError(str(exc)) from exc
    if required and value is None:
        raise OwnerSkuCatalogError(f"请输入{label}。")
    if value is not None and (value > _MAX_AMOUNT or value.as_tuple().exponent < -6
                               or len(value.as_tuple().digits) > 18):
        raise OwnerSkuCatalogError(f"{label}超出可保存范围。")
    if positive and (value is None or value <= 0):
        raise OwnerSkuCatalogError(f"{label}必须大于零。")
    return value


def expense_revision(period):
    if not period:
        return "new"
    return sha256(f"{period.pk}:{period.updated_at.isoformat()}".encode()).hexdigest()


def save_period_expenses(owner, payload, *, expected=None):
    market, month = normalize_period(payload.get("period_market"), payload.get("period_month"))
    patch = {field: _amount(payload.get(field), PERIOD_LABELS[field]) for field in PERIOD_FIELDS}
    with transaction.atomic():
        period, created = OwnerSkuPeriod.objects.select_for_update().get_or_create(
            owner=owner, market=market, month=month)
        if expected is not None and expense_revision(None if created else period) != expected:
            raise OwnerSkuCatalogError("期间费用已在其他窗口更新。请先保留当前输入，刷新后核对。")
        for field, value in patch.items():
            setattr(period, field, value)
        period.save(update_fields=[*PERIOD_FIELDS, "updated_at"])
    return period


def save_period_estimate(owner, payload):
    market, month = normalize_period(payload.get("period_market"), payload.get("period_month"))
    sku_id = str(payload.get("period_sku_id") or "")
    units = _amount(payload.get("period_units"), "预估月销量", required=True)
    duty = _amount(payload.get("period_duty_rate"), "关税率", required=True, percent=True)
    with transaction.atomic():
        # save_owner_sku locks this SKU row while appending a new immutable cost snapshot.
        # The same lock makes the hidden expected snapshot compare atomic with this save.
        sku = OwnerSku.objects.select_for_update().filter(owner=owner, pk=sku_id).first()
        if sku is None:
            raise OwnerSkuCatalogError("所选 SKU 不属于当前账号或已不存在。")
        snapshot = OwnerSkuCostEntry.objects.filter(sku=sku).order_by("-created_at", "-id").first()
        if snapshot is None:
            raise OwnerSkuCatalogError("该 SKU 尚无成本快照，无法保存期间估算。")
        if not payload.get("period_cost_entry_id") or str(payload["period_cost_entry_id"]) != snapshot.pk:
            raise OwnerSkuCatalogError("该 SKU 成本资料已更新，请刷新后核对售价与币种，再填写期间估算。")
        missing = [label for field, label in (("price", "售价"), ("cost_cny", "采购价 CNY"),
                                               ("freight_cny", "头程 CNY"), ("commission", "佣金率"))
                   if getattr(snapshot, field) is None]
        if missing:
            raise OwnerSkuCatalogError("成本快照缺少：" + "、".join(missing) + "。")
        if not snapshot.price_currency:
            raise OwnerSkuCatalogError("成本快照缺少售价币种。")
        fx = Decimal("1") if snapshot.price_currency == "CNY" else _amount(
            payload.get("period_fx_rate"), "汇率（每外币兑 CNY）", required=True, positive=True)
        if snapshot.commission < 0 or snapshot.commission > 1:
            raise OwnerSkuCatalogError("佣金率须在 0% 到 100% 之间。")
        # Validate calculation at write time; its inputs are then pinned to this immutable cost entry.
        _unit_cost(price=snapshot.price, cost_cny=snapshot.cost_cny,
                   freight_cny=snapshot.freight_cny, commission=snapshot.commission,
                   duty_rate=duty, fx_rate=fx)
        period, _ = OwnerSkuPeriod.objects.get_or_create(owner=owner, market=market, month=month)
        estimate, _ = OwnerSkuPeriodEstimate.objects.update_or_create(
            period=period, sku=sku,
            defaults={"cost_entry": snapshot, "units": units, "duty_rate": duty, "fx_rate": fx})
    return estimate


def list_period_months(owner, market):
    if market not in _MARKETS:
        return []
    return list(OwnerSkuPeriod.objects.filter(owner=owner, market=market)
                .values_list("month", flat=True).order_by("-month"))


def period_context(owner, market, month):
    market, month = normalize_period(market, month)
    period = OwnerSkuPeriod.objects.filter(owner=owner, market=market, month=month).first()
    estimates = []
    for estimate in (OwnerSkuPeriodEstimate.objects.filter(period=period, period__owner=owner,
                         sku__owner=owner, cost_entry__sku_id=F("sku_id"))
                     .select_related("sku", "cost_entry").order_by("sku__sku", "sku_id") if period else []):
        entry = estimate.cost_entry
        with localcontext() as context:
            context.prec = 80
            values = calculate_unit_cost(price=entry.price, cost_cny=entry.cost_cny,
                                         freight_cny=entry.freight_cny, commission=entry.commission,
                                         duty_rate=estimate.duty_rate, fx_rate=estimate.fx_rate,
                                         export_rebate_basis_cny=entry.export_rebate_basis_cny,
                                         export_rebate_rate=entry.export_rebate_rate)
            revenue = values["price_cny"] * estimate.units
            gross = values["profit"] * estimate.units
            rebate_total = values["estimated_export_rebate_cny"] * estimate.units
        estimates.append({"sku": estimate.sku, "cost_entry_id": entry.pk, "snapshot_at": entry.created_at,
                          "currency": entry.price_currency, "units": estimate.units,
                          "fx_rate": estimate.fx_rate, "duty_rate": estimate.duty_rate,
                          "unit_revenue_cny": values["price_cny"], "unit_gross_cny": values["profit"],
                          "unit_export_rebate_cny": values["estimated_export_rebate_cny"],
                          "revenue_cny": revenue, "gross_profit_cny": gross,
                          "export_rebate_cny": rebate_total})
    expense = {field: getattr(period, field) if period else None for field in PERIOD_FIELDS}
    with localcontext() as context:
        context.prec = 80
        known_expense_total = sum((value for value in expense.values() if value is not None), Decimal("0"))
        revenue_total = sum((row["revenue_cny"] for row in estimates), Decimal("0")) if estimates else None
        gross_total = sum((row["gross_profit_cny"] for row in estimates), Decimal("0")) if estimates else None
        rebate_total = sum((row["export_rebate_cny"] for row in estimates), Decimal("0")) if estimates else None
        units_total = sum((row["units"] for row in estimates), Decimal("0")) if estimates else None
    has_expense = any(value is not None for value in expense.values())
    missing = [PERIOD_LABELS[field] for field in PERIOD_REQUIRED if expense[field] is None]
    with localcontext() as context:
        context.prec = 80
        upper_bound = (gross_total - known_expense_total) if estimates else None
    net = upper_bound if estimates and not missing else None
    return {"market": market, "month": month, "period": period, "expenses": expense,
            "expense_revision": expense_revision(period),
            "expense_labels": PERIOD_LABELS, "units": units_total,
            "estimates": estimates, "revenue_cny": revenue_total, "gross_profit_cny": gross_total,
            "export_rebate_cny": rebate_total,
            "known_expense_total": known_expense_total if has_expense else None,
            "net_upper_bound_cny": upper_bound if missing and estimates else None,
            "net_estimate_cny": net, "missing_expenses": missing,
            "has_estimates": bool(estimates), "has_expense": has_expense,
            "markets": PERIOD_MARKETS, "months": list_period_months(owner, market)}


def _include_saved_demand(owner, comparisons):
    codes = sorted({item["best"]["hs6"] for item in comparisons if item["best"] and item["best"]["hs6"]})
    by_code = {row["hs6"]: row["markets"] for row in saved_market_matrix(owner, codes)} if codes else {}
    for item in comparisons:
        best = item["best"]
        evidence = by_code.get(best["hs6"], {}).get(best["market"]) if best else None
        item["best_demand"] = evidence
        item["demand_below_floor"] = bool(
            evidence and evidence["coverage_complete"] and evidence["import_value"] is not None
            and evidence["import_value"] < DEMAND_FLOOR_USD
        )
        if item["demand_below_floor"]:
            item["recommend_switch"] = False


def cross_market_sku_advice(owner, market, month):
    """Compare saved, calculable monthly SKU scenarios without writing or fetching data."""
    market, month = normalize_period(market, month)
    estimates = (OwnerSkuPeriodEstimate.objects.filter(
        period__owner=owner, period__month=month, sku__owner=owner, sku__active=True,
        period__market__in=tuple(_MARKETS), cost_entry__sku_id=F("sku_id"),
    ).select_related("period", "sku", "cost_entry")
        .order_by("sku__sku", "sku_id", "period__market"))

    by_sku = {}
    for estimate in estimates:
        entry = estimate.cost_entry
        key = estimate.sku_id
        item = by_sku.setdefault(key, {"sku": estimate.sku, "scenarios": {}})
        labels = {"price": "售价", "cost_cny": "采购价 CNY", "freight_cny": "头程 CNY",
                  "commission": "佣金率"}
        missing = [labels[name] for name in labels if getattr(entry, name) is None]
        if not entry.price_currency:
            missing.append("售价币种")
        if estimate.duty_rate is None or estimate.fx_rate is None:
            missing.append("关税率或汇率")
        scenario = {"market": estimate.period.market, "units": estimate.units,
                    "hs6": normalize_hs6(entry.hs_code), "calculable": False}
        if not missing:
            try:
                values = _unit_cost(price=entry.price, cost_cny=entry.cost_cny,
                    freight_cny=entry.freight_cny, commission=entry.commission,
                    duty_rate=estimate.duty_rate, fx_rate=estimate.fx_rate,
                    export_rebate_basis_cny=entry.export_rebate_basis_cny,
                    export_rebate_rate=entry.export_rebate_rate)
            except (CatalogError, ArithmeticError, TypeError, ValueError):
                missing.append("成本快照无法计算")
            else:
                with localcontext() as context:
                    context.prec = 80
                    scenario.update({"revenue_cny": values["price_cny"] * estimate.units,
                                     "gross_profit_cny": values["profit"] * estimate.units,
                                     "calculable": True})
        if missing:
            scenario["missing"] = "、".join(missing)
        item["scenarios"][estimate.period.market] = scenario

    market_order = {code: index for index, (code, _label) in enumerate(PERIOD_MARKETS)}
    comparisons = []
    for item in by_sku.values():
        scenarios = item["scenarios"]
        baseline = scenarios.get(market)
        missing_markets = [code for code, _label in PERIOD_MARKETS if code != market and
                           (code not in scenarios or not scenarios[code]["calculable"])]
        comparable = [scenario for code, scenario in scenarios.items()
                      if code != market and scenario["calculable"]]
        current = baseline if baseline and baseline["calculable"] else None
        margin = None
        if current and current["revenue_cny"] > 0:
            with localcontext() as context:
                context.prec = 80
                margin = current["gross_profit_cny"] / current["revenue_cny"]
        best = None
        if comparable:
            best = sorted(comparable, key=lambda scenario: (
                -scenario["gross_profit_cny"], market_order[scenario["market"]]))[0]
        delta = (best["gross_profit_cny"] - current["gross_profit_cny"]
                 if best and current else None)
        comparisons.append({
            "sku": item["sku"], "baseline": current,
            "baseline_unavailable_reason": (baseline.get("missing") if baseline and not baseline["calculable"]
                                             else "当前选定市场没有已保存估算" if not baseline else ""),
            "best": best, "delta_cny": delta,
            "recommend_switch": bool(delta is not None and delta >= Decimal("30")),
            "thin_current_margin": bool(margin is not None and margin < Decimal("0.15")),
            "current_margin_percent": margin * Decimal("100") if margin is not None else None,
            "loss_scenarios": sorted((scenario for scenario in scenarios.values()
                                       if scenario["calculable"] and scenario["gross_profit_cny"] < 0),
                                      key=lambda scenario: market_order[scenario["market"]]),
            "missing_markets": missing_markets,
        })
    comparisons.sort(key=lambda row: (
        not row["recommend_switch"],
        -(row["delta_cny"] if row["delta_cny"] is not None else Decimal("0")),
        row["sku"].sku.casefold(), row["sku"].pk))
    comparisons = comparisons[:8]
    _include_saved_demand(owner, comparisons)
    return {"market": market, "month": month, "comparisons": comparisons,
            "demand_floor_text": money_text(DEMAND_FLOOR_USD)}
