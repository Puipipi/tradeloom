"""Owner-scoped CSV operations for the desktop product dashboard."""
import csv
from collections import deque

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.utils import timezone

from workbench.models import OwnerSku
from .owner_sku_period import normalize_period
from .owner_sku_rates import market_dashboard

from workbench.sku.catalog import CATALOG_COLS, LEDGER_ESCAPES
from .owner_sku_catalog import (
    CSV_MAX_BYTES, OwnerSkuCatalogError, check_owner_sku_return_filters, import_owner_skus,
    owner_sku_export_batches, owner_sku_filters,
)


def import_ledger_csv(request):
    fields = {"csrfmiddlewaretoken", "owner_sku_action", "sku_import_key", "csv_text",
              "owner_sku_q", "owner_sku_active", "owner_sku_page"}
    files = request.FILES.getlist("sku_csv")
    # Browsers submit filename="" for an unselected picker. Django parses it
    # as a text field. Accept only that single empty placeholder, never data.
    if not files and request.POST.getlist("sku_csv") == [""]:
        fields.add("sku_csv")
    if (request.content_type != "multipart/form-data" or request.GET or not set(request.POST) <= fields
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST)
            or not set(request.FILES) <= {"sku_csv"} or len(files) > 1):
        raise PermissionDenied
    check_owner_sku_return_filters(request.POST)
    text = request.POST.get("csv_text", "")
    if bool(text.strip()) == bool(files):
        raise OwnerSkuCatalogError("请粘贴 CSV 或选择一个文件，两种方式只选一种。")
    content = files[0].read(CSV_MAX_BYTES + 1) if files else text.encode("utf-8")
    mode = request.POST.get("owner_sku_action")
    if mode not in {"ledger_catalog", "ledger_costs"}:
        raise PermissionDenied
    result = import_owner_skus(request.user, content, request.POST.get("sku_import_key"), mode=mode)
    if result["replayed"]:
        return "该导入请求已处理，本次未重复写入。"
    return (f"新增 {result['added']} 个商品，更新 {result['updated']} 个商品，"
            f"登记 {result['cost_entries']} 条成本，跳过 {result['skipped']} 行。")


def _cell(value, *, commission=False):
    # Bare numbers above one are parsed as percentage points on import.
    if commission and value is not None and value > 1:
        return format(value, "%")
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class _EncodedRow:
    """Let csv.writer return one UTF-8 record without retaining its source fields."""

    @staticmethod
    def write(text):
        return text.encode("utf-8")


def export_ledger_csv(request):
    params = request.GET.copy()
    if request.method != "GET" or params.pop("ledger_export", []) != ["csv"]:
        raise PermissionDenied
    if any(len(params.getlist(key)) != 1 for key in params):
        raise PermissionDenied
    keyword = params.pop("ledger_q", [""])[0].strip().lower()
    series = params.pop("ledger_series", [""])[0]
    state = params.pop("ledger_state", [""])[0]
    if len(keyword) > 256 or len(series) > 256 or state not in ("", "ok", "pend", "loss"):
        raise PermissionDenied
    try:
        market, month = normalize_period(params.pop("period_market", ["US"])[0],
                                         params.pop("period_month", [timezone.localdate().strftime("%Y-%m")])[0])
        filters, _ = owner_sku_filters(params)
    except (ValueError, OwnerSkuCatalogError) as exc:
        raise PermissionDenied from exc
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="sku-ledger.csv"'
    response["Cache-Control"] = "private, no-store"
    response.write("\ufeff")
    writer = csv.writer(response)
    columns = ([name for _, name in CATALOG_COLS] +
                    ["售价", "币种", "采购价CNY", "头程CNY", "预估月销", "佣金%", "HS编码",
                     "退税基数CNY", "退税估算率"])
    # Keep ordinary exports byte-compatible. Only an escaped cell needs the extra column.
    # Hold only the serialized records until the optional header is known.
    encode_row = csv.writer(_EncodedRow(), lineterminator="\r\n").writerow
    pending = deque()
    marked = False
    results = {}
    if state:
        ids = set(OwnerSku.objects.filter(owner=request.user).values_list("pk", flat=True))
        results = market_dashboard(request.user, market, month, visible=ids)["results"]
    for rows in owner_sku_export_batches(request.user, query=filters["q"], active=filters["active"]):
        for sku, latest in rows:
            result = results.get(sku.pk)
            if keyword not in f"{sku.sku} {sku.name}".lower() or (series and series != (sku.sub_category or sku.series)):
                continue
            if ((state == "loss" and not (result and result["loss"])) or
                    (state == "ok" and not result) or (state == "pend" and result)):
                continue
            values = [_cell(getattr(sku, field)) if field != "active" else ("是" if sku.active else "否")
                      for field, _ in CATALOG_COLS]
            costs = [_cell(getattr(latest, key, None), commission=key == "commission") for key in
                     ("price", "price_currency", "cost_cny", "freight_cny", "units", "commission", "hs_code",
                      "export_rebate_basis_cny", "export_rebate_rate")]
            escaped = [key for (key, _), value in zip(CATALOG_COLS, values)
                       if key != "active" and value != getattr(sku, key)]
            if latest and _cell(latest.hs_code) != latest.hs_code:
                escaped.append("hs_code")
            if escaped and not marked:
                writer.writerow(columns + [LEDGER_ESCAPES])
                while pending:
                    # Append an empty marker before the writer's final CRLF only.
                    response.write(pending.popleft().removesuffix(b"\r\n") + b",\r\n")
                marked = True
            if marked:
                writer.writerow(values + costs + ["|".join(escaped)])
            else:
                pending.append(encode_row(values + costs))
    if not marked:
        writer.writerow(columns)
        response.writelines(pending)
    return response
