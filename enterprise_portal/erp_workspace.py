"""A read-only queue over the order set authorized by trade_page."""
import re
from decimal import InvalidOperation
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Prefetch, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.urls import reverse

from . import trade_domains, trade_erp
from .trade_forms import DUTIES, SECTIONS
from .trade_logic import state


def _order_link(order, route, tab, filters, fragment=""):
    query = urlencode({"order": order.pk, "tab": tab, "erp_return": 1, **filters})
    return f"{reverse('enterprise-trade-' + route)}?{query}{fragment}"


def _handoff(snapshot):
    """Use the same BOM and versioned PMC decision as the existing order panel."""
    boms = trade_erp.bill(snapshot)
    if not boms:
        return "未启用标准物料"
    if trade_erp.cancelled(snapshot):
        return "协作已撤销"
    if trade_erp.accepted(snapshot):
        return "PMC 已通过"
    decision = trade_erp.current(snapshot)
    if decision and decision.details["decision"] == "退回修改":
        return "PMC 已退回修改"
    items = snapshot["items"]
    if set(items) != set(boms) or any(items[k].details.get("erp_bom") != v.pk for k, v in boms.items()):
        return "待提交生产单"
    return "待 PMC 核对"


def _owner_row(order, filters, parts, domains):
    waiting = 0
    try:
        snapshot = state(order)
        phase, handoff = snapshot["phase"], _handoff(snapshot)
        if domains.production:
            waiting = snapshot.get("open_signals", 0)
    except InvalidOperation:
        phase, handoff = "金额待核对", "暂时无法核对协作进度"
    actions = []
    for route in ("operations", "shipping"):
        for tab in parts[route][1].split():
            if tab == "reconcile":
                actions.append(("应收应付核销", _order_link(order, route, tab, filters)))
            elif tab != "assign" and tab in SECTIONS and domains.allows(tab):
                actions.append((SECTIONS[tab][0], _order_link(order, route, tab, filters)))
    return {"order": order, "phase": phase, "handoff": handoff,
            "waiting": waiting, "floor": _order_link(order, "operations", "report", filters, "#floor-signals"),
            "setup": _order_link(order, "operations", "assign", filters, "#erp" if domains.production else ""),
            "actions": actions}


def _member_row(order, filters, parts):
    # Only this user's live duties. Do not project the owner's state, customer or cash.
    order.work = "、".join(DUTIES[a.duty] for a in order.queue_duties if a.duty in DUTIES)
    duties = {a.duty for a in order.queue_duties}
    return {"order": order, "actions": [
        (DUTIES[duty], _order_link(order, "tasks", duty, filters))
        for duty in parts["tasks"][1].split() if duty in duties and duty in DUTIES
    ]}


def workspace(request, orders, part, parts, domains):
    limited = part == "tasks"
    query = request.GET
    if request.method != "GET" or part not in ("operations", "tasks"):
        raise PermissionDenied
    member_home = limited and not query
    if ((not member_home and query.getlist("workspace") != ["erp"])
            or set(query) - {"workspace", "q", "page"}
            or any(len(values) != 1 for _, values in query.lists())
            or not re.fullmatch(r"[1-9][0-9]{0,8}", query.get("page", "1"))
            or len(query.get("q", "")) > 100 or "\x00" in query.get("q", "")):
        return HttpResponseBadRequest("请从业务 ERP 重新打开工作台。")
    q = query.get("q", "").strip()
    if q:
        match = Q(number__icontains=q)
        if not limited:
            match |= Q(customer__icontains=q)
        orders = orders.filter(match)
    if limited:
        orders = orders.filter(pk__in=trade_domains.active_assignments(request.user).filter(duty__in=DUTIES).values("order_id"))
        own = trade_domains.active_assignments(request.user).only("order_id", "duty").order_by("pk")
        orders = orders.only("number", "due", "updated").prefetch_related(
            Prefetch("assignments", queryset=own, to_attr="queue_duties"))
    else:
        orders = orders.prefetch_related("steps")
    route = reverse("enterprise-trade-tasks" if limited else "enterprise-trade-operations")
    context = {"limited": limited, "domains": domains, "q": q, "landing": route+"?workspace=erp"}
    template = "enterprise_portal/erp_workspace.html"
    try:
        page = Paginator(orders.order_by("-updated", "number", "pk"), 20).get_page(query.get("page", "1"))
        filters = {}
        if q:
            filters["list_q"] = q
        if page.number > 1:
            filters["list_page"] = page.number
        rows = ([_member_row(order, filters, parts) for order in page] if limited else
                [_owner_row(order, filters, parts, domains) for order in page])
        if limited and any(not item["actions"] for item in rows):
            # Reassignment between the page query and its prefetch. Render no stale order.
            raise PermissionDenied
        context.update(page=page, rows=rows)
        if not limited:
            from .erp_metrics import owner_cards
            from .erp_sources import owner_sources
            context["erp_cards"] = owner_cards(request.user)
            context["erp_sources"] = owner_sources(request.user)
    except OperationalError:
        context["retry"] = route + "?" + urlencode(query.dict() or {"workspace": "erp"})
        return render(request, template, context, status=503)
    return render(request, template, context)
