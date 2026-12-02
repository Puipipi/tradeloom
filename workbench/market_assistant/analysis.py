"""Local, read-only adapters. Only exact SKU and market evidence enters a comparison."""
from datetime import timedelta
from importlib.util import find_spec
import re

from django.utils import timezone
from workbench.customers.service import resolve_customer
from workbench.models import ProductRevision


def catalog_rows():
    if find_spec("workbench.sku") is None:
        return []
    from workbench.sku.store import snapshot
    return snapshot().get("rows", [])


def imports(country, hs_code):
    if not re.fullmatch(r"[0-9]{6,10}", hs_code) or find_spec("workbench.trade") is None:
        return []
    from workbench.trade.client import market_reporters
    from workbench.models import SkuTradeSnapshot
    reporters = market_reporters(country) or {"DE": (276,), "FR": (251,), "IT": (380,), "ES": (724,), "NL": (528,), "CA": (124,)}.get(country, ())
    if len(reporters) != 1:
        return []
    rows = SkuTradeSnapshot.objects.filter(
        hs6=hs_code[:6], reporter_code=reporters[0], partner_code=0, flow="M",
        period__lt=timezone.localdate().year, primary_value__isnull=False,
    ).order_by("period")
    return [dict(year=int(row.period), usd=float(row.primary_value), fetched=row.fetched_at.isoformat(),
                 hs6=row.hs6, source="UN Comtrade · 世界合计年度进口额（美元）") for row in rows]


def approved(sku):
    revisions = ProductRevision.objects.filter(product__sku=sku).select_related("product").order_by("-version")
    products = {}
    for rev in revisions:
        products.setdefault(rev.product_id, rev)
    if len(products) == 1:
        rev = next(iter(products.values()))
        if rev.status in ("confirmed", "approved"):
            return rev
    return None


def inquiry_refs(country, sku, owner, start, end):
    # A reviewed association supplies the SKU and market missing in intake events.
    from .models import MarketOutcome
    previous = MarketOutcome.objects.filter(trial__owner=owner, trial__country=country, sku=sku,
        stage="inquiry", occurred_on__range=(start,end)).select_related("customer")
    refs = [dict(event=f"{r.source_type}: {r.evidence}", buyer=resolve_customer(r.customer).pk,
                 date=r.occurred_on.isoformat()) for r in previous]
    if find_spec("workbench.quotation") is not None:
        from workbench.quotation.models import QuoteRevision
        rows = QuoteRevision.objects.filter(quote__owner=owner,action="inquiry",snapshot__market_sku=sku,
            snapshot__market_country=country, snapshot__has_key="market_trial_id",
            created_at__date__range=(start,end)).select_related("quote__customer")
        refs.extend(dict(event=f"报价 {r.quote_id} v{r.number}",buyer=resolve_customer(r.quote.customer).pk,
                         date=timezone.localdate(r.created_at).isoformat()) for r in rows if r.snapshot.get("market_trial_id"))
    return refs


def supplier_terms(owner, sku):
    """Expose scoped confirmed terms, retaining SKU, specification, tier and units."""
    if find_spec("workbench.quotation") is None:
        return []
    from workbench.quotation.models import QuoteRevision
    from django.db.models import OuterRef, Subquery
    latest = QuoteRevision.objects.filter(quote_id=OuterRef("quote_id")).order_by("-number")
    rows = QuoteRevision.objects.filter(quote__owner=owner, snapshot__product=sku,
        pk=Subquery(latest.values("pk")[:1]), snapshot__confirmed=True)
    offers = []
    for revision in rows:
        state = revision.snapshot
        pricing = state.get("pricing") or {}
        if pricing.get("valid_until", "") < timezone.localdate().isoformat():
            continue
        used = {tier["reply_id"] for tier in pricing.get("tiers", [])}
        for reply in state.get("replies", []):
            if reply["id"] in used:
                offers.append(dict(quote=revision.quote_id, revision=revision.number,
                    supplier=reply["supplier"], source=reply["source"], specification=state["specification"],
                    mode=state["mode"], min_quantity=reply["min_quantity"], moq_per_color=reply["moq_per_color"],
                    unit=reply["unit"], cost=reply["unit_price"], currency=reply["currency"],
                    valid_until=pricing["valid_until"]))
    return offers


def compare(country, skus, cohort, mode, owner, evidence_start=None, evidence_end=None, followup_days=90):
    evidence_end = evidence_end or timezone.localdate()
    evidence_start = evidence_start or evidence_end - timedelta(days=364)
    ledger = {r["sku"]: r for r in catalog_rows() if r.get("active", True)}
    rows = []
    for sku in skus:
        rev = approved(sku)
        spec = rev.snapshot if rev else {}
        ledger_row = ledger.get(sku, {})
        market_match = ledger_row.get("market") == country
        cost = ledger_row.get("cost_cny")
        margin = ledger_row.get("margin") if market_match and ledger_row.get("status") == "可算" else None
        hs = str(ledger_row.get("hs_code") or spec.get("hs_code") or "").strip()
        series = imports(country, hs)
        refs = inquiry_refs(country, sku, owner, evidence_start, evidence_end)
        moq = spec.get("moq") or spec.get("minimum_order_quantity")
        offers = supplier_terms(owner, sku)
        gaps = []
        for known, label in ((rev, "已确认商品版本"), (cost is not None, "台账采购成本"),
                             (margin is not None, "目标市场毛利率"), (moq and spec.get("moq_unit"), "已确认起订量与单位"),
                             (series, "同一 HS6 年度进口额"), (refs, "明确关联国家和 SKU 的询盘")):
            if not known:
                gaps.append(label)
        years = [r["year"] for r in series]
        stale = bool(years and max(years) < timezone.localdate().year - 2)
        gapped = any(right-left > 1 for left, right in zip(years, years[1:]))
        if stale:
            gaps.append("最近年度数据滞后")
        if gapped:
            gaps.append("历史年份缺失")
        trend = None
        if len(series) >= 2 and series[-1]["year"] == series[-2]["year"] + 1 and series[-2]["usd"] > 0:
            trend = round(100 * (series[-1]["usd"] / series[-2]["usd"] - 1), 2)
        viable = bool(rev and moq and spec.get("moq_unit") and cost is not None and margin is not None and margin > 0
                      and not ledger_row.get("duty_hs_from_suggest"))
        ready = bool(viable and refs)
        rows.append(dict(sku=sku, name=(rev.product.name if rev else ledger_row.get("name")) or sku,
                         specification={k:spec[k] for k in ("size","color","material","packaging") if spec.get(k)},
                         supplier_offers=offers, revision=rev.pk if rev else None, cost_cny=cost, margin=margin,
                         margin_pct=None if margin is None else round(margin * 100, 2),
                         moq=moq, moq_unit=spec.get("moq_unit", ""), hs=hs, imports=series, trade_stale=stale, trade_gapped=gapped, trend_pct=trend,
                         inquiries=refs, buyers=len({r["buyer"] for r in refs}), gaps=gaps, ready=ready, viable=viable,
                         ledger_source=f"SKU 台账 / {sku} / {ledger_row.get('market', '—')}" if ledger_row else "",
                         suggested_duty=bool(ledger_row.get("duty_hs_from_suggest"))))
    candidates = [r for r in rows if r["viable"]]
    selection = None
    if len(candidates) == 1:
        selection = candidates[0]
    elif candidates:
        # Prefer a single Pareto-dominant option without inventing channel weights.
        # HS imports are contextual, never per-SKU demand or another popularity vote.
        for item in candidates:
            others = [r for r in candidates if r is not item]
            if all(item["margin"] >= r["margin"] and item["buyers"] >= r["buyers"]
                   and (item["margin"] > r["margin"] or item["buyers"] > r["buyers"]) for r in others):
                selection = item
                break
    if selection:
        reason = (f"{selection['sku']} 有已确认的起订量和单位、台账成本及正毛利。"
                  if len(candidates) == 1 else
                  f"{selection['sku']} 在可核算款中，目标市场毛利率及已见询盘买家数均不低于其他款，且至少一项更高。")
        reason += ("已有询盘支持小范围验证起订量与规格。" if selection["buyers"] else
                   "尚无当地询盘，先向目标买家验证需求与起订量，再决定是否备货。")
    elif candidates:
        reason = "可行款在毛利与询盘证据上相同或各有优势，分别验证买家需求和可接受起订量。"
    else:
        reason = "现有证据不足以选定优先试单款，先核实缺项。"
    return dict(country=country, cohort=cohort, mode=mode, products=rows, reason=reason,
                evidence_start=evidence_start.isoformat(), evidence_end=evidence_end.isoformat(), followup_days=followup_days,
                selected=selection["sku"] if selection else None, as_of=timezone.now().isoformat(),
                caveat="HS6 包含多种商品，年度进口变化不能代表该 SKU 的销量或买家意向。")
