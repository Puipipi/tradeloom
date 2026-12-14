"""Read-only market projections and explicit owner-scoped rate inputs."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import re

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuMarketRate, OwnerSkuPeriodEstimate
from workbench.sku.fx_reference import FxReferenceError, fetch_reference_rate
from workbench.sku.unit_cost import calculate_unit_cost

from .email_login import is_verified_enterprise_session
from .policy import ui_policy_snapshot
from .owner_sku_catalog import OwnerSkuCatalogError
from .owner_sku_period import _amount

MARKETS = {
    "US": ("美国", "USD"), "EU": ("欧盟", "EUR"), "GB": ("英国", "GBP"),
    "JP": ("日本", "JPY"), "AU": ("澳大利亚", "AUD"), "HK": ("中国香港", "HKD"),
    "CN": ("中国内地", "CNY"),
}


def hs_key(value):
    code = re.sub(r"[.\s-]", "", value or "")
    return code if re.fullmatch(r"[0-9]{6,12}", code) else ""


def _stamp(rate):
    if not rate:
        return "new"
    return sha256(f"{rate.pk}:{rate.updated_at.isoformat()}".encode()).hexdigest()


@transaction.atomic
def save_rate(owner, market, data):
    code = hs_key(data["hs_code"])
    if data["kind"] == "duty":
        if not code:
            raise OwnerSkuCatalogError("请填写 6 至 12 位的 HS 编码。")
        value = _amount(data["rate"], "关税率", required=True, percent=True)
        if value > 1:
            raise OwnerSkuCatalogError("关税率须在 0% 到 100% 之间。")
    elif data["kind"] == "fx" and not data["hs_code"] and market != "CN":
        value = _amount(data["rate"], "汇率", required=True, positive=True)
    else:
        raise OwnerSkuCatalogError("请选择可修改的税率或汇率。")
    get_user_model().objects.select_for_update().get(pk=owner.pk)
    existing = OwnerSkuMarketRate.objects.select_for_update().filter(owner=owner, market=market, hs_code=code).first()
    if _stamp(existing) != data["rate_revision"]:
        raise OwnerSkuCatalogError("当前费率已变更，请重新打开市场核对。")
    OwnerSkuMarketRate.objects.update_or_create(
        owner=owner, market=market, hs_code=code,
        defaults={"rate": value, "observed": timezone.localdate(), "source": "手工录入"})


def refresh_rates(request, revision):
    owner = request.user
    # Only public currency pairs leave this server. Keep manual inputs and concurrent changes.
    before = {item.market: item for item in owner.sku_market_rates.filter(hs_code="")}
    requested = [key for key in MARKETS if key != "CN" and
                 (key not in before or before[key].source != "手工录入")]

    def read(key):
        try:
            return fetch_reference_rate(MARKETS[key][1], "CNY")
        except FxReferenceError:
            return None

    done = 0
    with ThreadPoolExecutor(max_workers=3) as executor:
        quotes = list(executor.map(read, requested))
    with transaction.atomic():
        actor = get_user_model().objects.select_for_update().filter(pk=owner.pk, is_active=True).first()
        if not actor:
            raise PermissionDenied
        request.user = actor
        if not is_verified_enterprise_session(request) or ui_policy_snapshot(actor)["ui_revision"] != revision:
            raise PermissionDenied
        for key, quote in zip(requested, quotes):
            if not quote or quote["rate"] >= Decimal("1e12"):
                continue
            current = owner.sku_market_rates.select_for_update().filter(market=key, hs_code="").first()
            day = date.fromisoformat(quote["date"])
            if _stamp(current) != _stamp(before.get(key)) or (current and current.observed > day):
                continue
            OwnerSkuMarketRate.objects.update_or_create(owner=owner, market=key, hs_code="", defaults={
                "rate": quote["rate"], "source": quote["source"], "observed": day})
            done += 1
    return f"已刷新 {done}/{len(requested)} 个参考汇率。手工汇率、失败项和较新记录均保留。"


def _display(value):
    return f"{value:,.2f}" if value is not None else "—"


def market_dashboard(owner, market, month, visible=()):
    """Aggregate the complete owner ledger, independent of the current page of inputs."""
    market = market if market in MARKETS else "US"
    rates = {(item.market, item.hs_code): item for item in owner.sku_market_rates.all()}
    products = list(OwnerSku.objects.filter(owner=owner).values_list("id", "updated_at", "active"))
    latest = OwnerSkuCostEntry.objects.filter(sku__owner=owner).annotate(
        pos=Window(expression=RowNumber(), partition_by=[F("sku_id")],
                   order_by=[F("created_at").desc(), F("id").desc()])).filter(pos=1).order_by()
    entries = {item.sku_id: item for item in latest}
    estimates = {item.sku_id: item for item in OwnerSkuPeriodEstimate.objects.filter(
        period__owner=owner, period__market=market, period__month=month,
        sku__owner=owner, cost_entry__sku_id=F("sku_id"))}
    counters, labels = Counter(), {}
    for pk, _, active in products:
        entry = entries.get(pk)
        if active:
            code = hs_key(entry.hs_code) if entry else ""
            counters[code] += 1
            if code:
                labels[code] = entry.hs_code
    tiles = []
    for key, (label, currency) in MARKETS.items():
        quote = rates.get((key, ""))
        fx = Decimal(1) if key == "CN" else quote.rate if quote else None
        scale = 100 if key == "JP" else 1
        tiles.append({"code": key, "label": label, "currency": currency, "selected": key == market,
                      "shown": f"{fx * scale:.4f}" if fx is not None else "—", "scale": scale,
                      "source": f"{quote.source} · {quote.observed}" if quote else ("本币" if key == "CN" else "待刷新"),
                      "ready": bool(counters) and all(code and (key, code) in rates for code in counters)})
    duty_rows, missing = [], []
    for code, count in sorted(counters.items()):
        tariff = rates.get((market, code)) if code else None
        if tariff is None:
            missing.append(f"{labels.get(code, '未登记有效编码')}（{count} 个 SKU）")
        if code:
            duty_rows.append({"code": code, "label": labels[code], "count": count, "revision": _stamp(tariff),
                              "value": f"{tariff.rate * 100:f}%" if tariff else "",
                              "source": f"{tariff.source} · {tariff.observed}" if tariff else ""})
    ok = loss = 0
    margins, gross, results = [], [], {}
    quote = rates.get((market, ""))
    with localcontext() as context:
        context.prec = 80
        for pk, _, active in products:
            entry = entries.get(pk)
            if not active or not entry:
                continue
            code = hs_key(entry.hs_code)
            tariff = rates.get((market, code)) if code else None
            estimate = estimates.get(pk)
            if estimate and estimate.cost_entry_id != entry.pk:
                estimate = None
            if entry.price_currency != MARKETS[market][1]:
                continue
            fx = Decimal(1) if market == "CN" else quote.rate if quote else None
            duty = tariff.rate if tariff else None
            if (not code or duty is None or not fx or not entry.price_currency or
                    any(v is None for v in (entry.price, entry.cost_cny, entry.freight_cny, entry.commission))
                    or entry.commission > 1):
                continue
            values = calculate_unit_cost(price=entry.price, cost_cny=entry.cost_cny, freight_cny=entry.freight_cny,
                                         commission=entry.commission, duty_rate=duty, fx_rate=fx,
                                         export_rebate_basis_cny=entry.export_rebate_basis_cny,
                                         export_rebate_rate=entry.export_rebate_rate)
            ok += 1
            loss += int(values["profit"] < 0)
            margin = values["margin"]
            if margin is not None:
                margins.append(margin * 100)
            units = estimate.units if estimate else entry.units
            if units is not None:
                gross.append(values["profit"] * units)
            if pk in visible:
                results[pk] = {"landed": _display(values["landed_cost"]), "profit": _display(values["profit"]),
                               "commission_cny": _display(values["commission_cny"]), "loss": values["profit"] < 0,
                               "margin": _display(margin * 100) + "%" if margin is not None else "—"}
        average = _display(sum(margins) / len(margins)) + "%" if margins else "—"
        monthly = _display(sum(gross)) + " 元" if gross else "—"
    total = sum(counters.values())
    return {"market": market, "month": month, "label": MARKETS[market][0], "tiles": tiles,
            "total": total, "all": len(products), "updated": max((p[1] for p in products), default=None),
            "ok": ok, "loss": loss, "pending": total - ok, "average": average, "monthly": monthly,
            "missing": "、".join(missing), "duties": duty_rows, "fx_revision": _stamp(quote),
            "fx": str(quote.rate) if quote else "", "currency": MARKETS[market][1], "results": results}
