"""Staff-facing SKU cost, exchange rate, duty and demand inputs."""
import logging
from functools import wraps

from django.shortcuts import render
from django.urls import path
from django.views.decorators.csrf import ensure_csrf_cookie

from .commercial_access import commercial_actor
from .views import _page_context
from .sku import api as sku_api, store as sku_store
from .trade import api as trade_api, service as trade_service, store as trade_store

logger = logging.getLogger(__name__)


def staff(view):
    @wraps(view)
    def check(request, *args, **kwargs):
        commercial_actor(request)
        return view(request, *args, **kwargs)
    return check


@ensure_csrf_cookie
def ledger(request):
    try:
        sku_ledger = sku_store.snapshot()
    except Exception:  # noqa: BLE001 — 见上：宁可空页面，不要白屏
        logger.exception("SKU 台账读取失败")
        sku_ledger = None
    try:
        entries, invalid = trade_service.ledger_hs6()
        trade_state = trade_store.state(entries, invalid)
    except Exception:  # noqa: BLE001 — 需求侧的库表还没迁移时不该拖垮整个页面
        logger.exception("UN Comtrade 状态读取失败")
        trade_state = None
    return render(
        request,
        "workbench/commercial_ledger.html",
        _page_context("products", sku_ledger=sku_ledger, trade_state=trade_state),
    )


urlpatterns = [
    path("", staff(ledger)),
    path("api/sku", staff(sku_api.library)),
    path("api/sku/rows", staff(sku_api.rows_update)),
    path("api/sku/import", staff(sku_api.import_csv)),
    path("api/sku/export.csv", staff(sku_api.export_csv)),
    path("api/sku/catalog/import", staff(sku_api.catalog_import)),
    path("api/sku/catalog/push", staff(sku_api.catalog_push)),
    path("api/sku/catalog/template.csv", staff(sku_api.catalog_template)),
    path("api/sku/settings", staff(sku_api.settings_update)),
    path("api/sku/fx", staff(sku_api.fx_rates)),
    path("api/sku/duty", staff(sku_api.duty_rates)),
    path("api/sku/duty/lookup", staff(sku_api.duty_lookup)),
    path("api/sku/hs-bulk", staff(sku_api.hs_bulk)),
    path("api/sku/period", staff(sku_api.period_cost)),
    path("api/trade", staff(trade_api.state)),
    path("api/trade/sync", staff(trade_api.sync)),
    path("api/trade/settings", staff(trade_api.settings_update)),
    path("api/trade/clear", staff(trade_api.clear)),
    path("api/advice", staff(trade_api.advice)),
    path("api/sku/advice", staff(trade_api.advice)),
]
