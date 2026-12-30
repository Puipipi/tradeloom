"""Owner-only table editing. No catalog replacement or global SKU state."""
from decimal import Decimal, localcontext
from hashlib import sha256

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuPeriodEstimate
from workbench.sku.catalog import TEXT_FIELDS
from workbench.sku.unit_cost import calculate_unit_cost

from .owner_sku_catalog import (
    OwnerSkuCatalogError, _digest, _snapshot, new_request_key, owner_sku_filters, owner_sku_rows, save_owner_sku,
)
from .owner_sku_period import PERIOD_FIELDS, cross_market_sku_advice, normalize_period, period_context, save_period_expenses
from .owner_sku_rates import hs_key, market_dashboard, refresh_rates, save_rate
from .policy import ui_policy_snapshot

COLUMNS = (("hs_code", "HS编码"), ("price", "售价"), ("price_currency", "币种"),
           ("cost_cny", "采购价 CNY"), ("freight_cny", "头程 CNY"),
           ("units", "月销"), ("commission", "佣金率"))


def _text(value):
    if value is None:
        return ""
    return format(value.normalize(), "f") if isinstance(value, Decimal) else str(value)


def prepare_row(row, market="", month=""):
    sku = row["sku"]
    entry = row["cost_history"][0] if row["cost_history"] else None
    revision = f"{sku.pk}:{sku.updated_at.isoformat()}:{entry.pk if entry else ''}"
    row["revision"] = sha256(revision.encode()).hexdigest()
    row["cells"] = [{"field": key, "label": label, "value": _text(getattr(entry, key, None))}
                    for key, label in COLUMNS]
    row["suggest_hs"] = sku.sub_category in {"Velvet Ribbon", "Knitting Ribbon", "Bling-Bling Ribbon"}
    estimate = row.get("period_estimate")
    # Estimate changes refresh presentation but never invalidate the independent cost write stamp.
    inputs = [market, month]
    if estimate:
        inputs.extend(_text(estimate[key]) for key in ("cost_entry_id", "units", "duty_rate", "fx_rate"))
    row["estimate_stamp"] = sha256(":".join(inputs).encode()).hexdigest()
    if not estimate or not row.get("period_estimate_matches_current"):
        return
    with localcontext() as context:
        context.prec = 80
        values = calculate_unit_cost(
            price=entry.price, cost_cny=entry.cost_cny, freight_cny=entry.freight_cny,
            commission=entry.commission, duty_rate=estimate["duty_rate"], fx_rate=estimate["fx_rate"],
            export_rebate_basis_cny=entry.export_rebate_basis_cny, export_rebate_rate=entry.export_rebate_rate,
        )
        row["calculated"] = values
        if values["margin"] is not None:
            row["margin_percent"] = values["margin"] * 100


def _fragment(request, name, context):
    return render_to_string(f"workbench/owner_sku_{name}.html", context, request=request)


def ledger_action(request, action):
    """Called only after products_pane verifies CSRF, session and batch access."""
    data = request.POST
    revision = getattr(request, "enterprise_policy_revision", None) or ui_policy_snapshot(request.user)["ui_revision"]
    if data.get("policy_revision") != revision:
        raise PermissionDenied
    common = {"csrfmiddlewaretoken", "owner_sku_action", "period_month", "period_market", "policy_revision"}
    filters = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
    required = common if action == "ledger_advice" else common | filters | {
        "owner_sku_id", "revision", "request_key", "field", "value",
    }
    if action == "ledger_groups":
        required = common
    if action == "ledger_hs":
        required = common | {"series", "sub", "stamp", "hs_code", "mode"}
    if action in {"ledger_period", "ledger_expenses"}:
        required = common | filters
        if action == "ledger_expenses":
            required |= set(PERIOD_FIELDS) | {"expense_revision"}
    if action == "ledger_refresh":
        required = common | filters | {"revisions"}
    if action in {"ledger_market", "ledger_rate", "ledger_fx"}:
        required = common | {"visible"}
        if action == "ledger_market" and "trial_hs" in data:
            required |= {"trial_hs", "trial_points"}
        if action == "ledger_rate":
            required |= {"kind", "hs_code", "rate", "rate_revision"}
    if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
            or set(data) != required or any(len(values) != 1 for _, values in data.lists())):
        raise PermissionDenied
    try:
        market, month = data["period_market"], data["period_month"]
        if action in {"ledger_market", "ledger_rate", "ledger_fx"}:
            market, month = normalize_period(market, month)
            if len(data["visible"]) > 900:
                raise PermissionDenied
            visible = set(data["visible"].split(","))
            note = ""
            if action == "ledger_rate":
                save_rate(request.user, market, data)
                note = "已保存当前市场的测算设置，历史快照和已登记估算不变。"
            elif action == "ledger_fx":
                note = refresh_rates(request, revision)
            trial = (data["trial_hs"], data["trial_points"]) if "trial_hs" in data else None
            dashboard = market_dashboard(request.user, market, month, visible, trial=trial)
            return JsonResponse({"html": _fragment(request, "dashboard", {"dashboard": dashboard}),
                                 "results": dashboard["results"], "note": note})
        if action == "ledger_groups":
            return _hs_menu(request.user)
        if action == "ledger_hs":
            return _set_hs(request.user, data)
        if action == "ledger_advice":
            market, month = normalize_period(market, month)
            context = {"owner_sku_advice": cross_market_sku_advice(request.user, market, month)}
            return JsonResponse({"html": _fragment(request, "advice", context)})
        normalize_period(market or "US", month)
        params = data.copy()
        for key in required - filters:
            params.pop(key)
        try:
            selection, page = owner_sku_filters(params)
        except ValueError as exc:
            raise OwnerSkuCatalogError(str(exc)) from exc
        if action in {"ledger_period", "ledger_expenses"}:
            return _expense_fragment(request, action, selection, page)
        if action == "ledger_refresh":
            return _refresh(request, selection, page, market, month)
        return _save_cell(request, selection, page, market, month)
    except OwnerSkuCatalogError as exc:
        return JsonResponse({"error": str(exc)}, status=400)


def _hs_choices(owner, *, series=None, sub=None):
    items = OwnerSku.objects.filter(owner=owner, active=True).exclude(sub_category="")
    if series is not None:
        items = items.select_for_update().filter(series=series, sub_category=sub)
    items = list(items.order_by("pk"))
    latest = OwnerSkuCostEntry.objects.filter(sku__in=items).annotate(
        position=Window(expression=RowNumber(), partition_by=[F("sku_id")],
                        order_by=[F("created_at").desc(), F("id").desc()])).filter(position=1)
    costs = {entry.sku_id: entry for entry in latest}
    groups = {}
    for sku in items:
        key = (sku.series, sku.sub_category)
        groups.setdefault(key, []).append((sku, costs.get(sku.pk)))
    return groups


def _group_stamp(items):
    return _digest([(sku.pk, sku.updated_at, cost.pk if cost else "") for sku, cost in items])


def _hs_menu(owner):
    choices = [{"series": series, "sub": sub, "count": len(items), "stamp": _group_stamp(items),
                "blank": sum(not cost or not cost.hs_code for _, cost in items)}
               for (series, sub), items in sorted(_hs_choices(owner).items())]
    return JsonResponse({"groups": choices})


@transaction.atomic
def _set_hs(owner, data):
    code = data["hs_code"].strip()
    series, sub = data["series"], data["sub"]
    if (not hs_key(code) or len(code) > 40 or len(series) > 200 or not sub or len(sub) > 200
            or data["mode"] not in {"blank", "all"}):
        raise OwnerSkuCatalogError("请选择子系列和写入范围，填写有效 HS 编码。")
    items = _hs_choices(owner, series=series, sub=sub).get((series, sub))
    if not items or _group_stamp(items) != data["stamp"]:
        return JsonResponse({"error": "该子系列的清单或成本记录已变化，请重新选择后核对。"}, status=409)
    changed = []
    batch = new_request_key()
    for index, (sku, cost) in enumerate(items):
        if cost and cost.hs_code and (data["mode"] == "blank" or hs_key(cost.hs_code) == hs_key(code)):
            continue
        _snapshot(sku, {"hs_code": code}, request_key=f"{batch}:{index}", source="manual",
                  payload_digest=_digest({"sku": sku.pk, "hs_code": code}))
        changed.append(sku.pk)
    if changed:
        OwnerSku.objects.filter(owner=owner, pk__in=changed).update(updated_at=timezone.now())
    return JsonResponse({"changed": len(changed)})


@transaction.atomic
def _expense_fragment(request, action, selection, page):
    data = request.POST
    market, month = normalize_period(data["period_market"], data["period_month"])
    if action == "ledger_expenses":
        save_period_expenses(request.user, data, expected=data["expense_revision"])
    summary = period_context(request.user, market, month)
    summary["expense_rows"] = [{"field": field, "label": summary["expense_labels"][field],
                                "value": summary["expenses"][field], "form_value": summary["expenses"][field]}
                               for field in PERIOD_FIELDS]
    context = {"owner_sku_period": summary, "owner_sku_filters": selection,
               "owner_sku_page": {"number": page}, "product_pane_url": reverse("enterprise-workbench-products")}
    return JsonResponse({"html": _fragment(request, "expenses", context),
                         "revision": summary["expense_revision"]})


def _attach_estimate(row, estimate):
    row["period_estimate"] = {"units": estimate.units, "snapshot_at": estimate.cost_entry.created_at,
                              "cost_entry_id": estimate.cost_entry_id, "duty_rate": estimate.duty_rate,
                              "fx_rate": estimate.fx_rate}
    row["period_estimate_matches_current"] = bool(
        row["cost_history"] and row["cost_history"][0].pk == estimate.cost_entry_id)


def _refresh(request, selection, page, market, month):
    # Recompute this exact filtered owner page, never read supplied IDs as lookup keys.
    stamps = request.POST["revisions"]
    if len(stamps) > 4500:
        raise PermissionDenied
    rows, current_page = owner_sku_rows(request.user, query=selection["q"], active=selection["active"], page=page)
    seen = stamps.split(",") if stamps else []
    if [item.split(":")[0] for item in seen] != [row["sku"].pk for row in rows]:
        return JsonResponse({"reload": True, "changes": []})
    changes = []
    estimates = {}
    if market:
        estimates = {item.sku_id: item for item in OwnerSkuPeriodEstimate.objects.filter(
            period__owner=request.user, period__market=market, period__month=month,
            sku__in=[row["sku"] for row in rows], cost_entry__sku_id=F("sku_id")).select_related("cost_entry")}
    for row, stamp in zip(rows, seen):
        sku = row["sku"]
        estimate = estimates.get(sku.pk)
        if estimate:
            _attach_estimate(row, estimate)
        prepare_row(row, market, month)
        if stamp == f'{sku.pk}:{row["revision"]}:{row["estimate_stamp"]}':
            continue
        context = _row_context(row, selection, current_page.number, market, month)
        changes.append({"id": sku.pk, "row": _fragment(request, "row", context),
                        "details": _fragment(request, "details", context)})
    return JsonResponse({"reload": False, "changes": changes})


def _row_context(row, selection, page, market, month):
    return {"row": row, "product_pane_url": reverse("enterprise-workbench-products"),
            # Unit preview always has a displayed market, even before expense selection.
            "dashboard": {"market": market or "US"},
            "owner_sku_period": {"market": market, "month": month}, "owner_sku_filters": selection,
            "owner_sku_page": {"number": page}}


@transaction.atomic
def _save_cell(request, selection, page, market, month):
    data = request.POST
    field, value = data["field"], data["value"].strip()
    if field not in dict(COLUMNS) or not value or len(value) > 64:
        raise OwnerSkuCatalogError("请输入有效数值或编码。留空不会清除已有的成本记录。")
    sku = OwnerSku.objects.select_for_update().filter(owner=request.user, pk=data["owner_sku_id"]).first()
    if not sku:
        raise PermissionDenied
    history = list(sku.cost_entries.all()[:5])
    row = {"sku": sku, "cost_history": history}
    prepare_row(row)
    if (field == "price_currency" and history and history[0].price is not None
            and history[0].price_currency and history[0].price_currency != value.upper()):
        raise OwnerSkuCatalogError("请从明细同时提交新币种及对应售价，不会沿用原币种价格。")
    if row["revision"] != data["revision"]:
        return JsonResponse({"error": "该行已更新，请刷新后核对最新成本记录。"}, status=409)
    patch = {name: getattr(sku, name) for name in TEXT_FIELDS}
    patch.update({"owner_sku_id": sku.pk, "sku": sku.sku, "active": "yes" if sku.active else "no",
                  "request_key": data["request_key"], field: value})
    save_owner_sku(request.user, patch)
    sku.refresh_from_db()
    row.update(cost_history=list(sku.cost_entries.all()[:5]), request_key=new_request_key())
    if market:
        estimate = sku.period_estimates.filter(period__owner=request.user, period__market=market,
                                              period__month=month, cost_entry__sku=sku).select_related("cost_entry").first()
        if estimate:
            _attach_estimate(row, estimate)
    prepare_row(row, market, month)
    context = _row_context(row, selection, page, market, month)
    return JsonResponse({"revision": row["revision"], "request_key": new_request_key(),
                         "estimate_stamp": row["estimate_stamp"],
                         "value": _text(getattr(row["cost_history"][0], field)),
                         "details": _fragment(request, "details", context)})
