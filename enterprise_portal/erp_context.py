"""Order-scoped ERP navigation. Native order handlers own all writes and approvals."""
import re
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse

from .trade_forms import SECTIONS

# A source is an existing row in this order. Never take a destination URL, actor,
# amount or default value from the navigation query.
_TARGETS = {
    "material": ("design", "item"),
    "plan": ("design", "item"),
    "pack": ("design", "item"),
    "stock": ("material", "material"),
    "report": ("plan", "plan"),
    "payment": ("contract", None),
}
_SOURCE_KINDS = {kind for kind, _ in _TARGETS.values()}


def check_query(request):
    query = request.GET
    if "erp_return" not in query and "erp_ref" not in query:
        return
    if (any(len(query.getlist(key)) != 1 for key in ("order", "tab"))
            or any(len(query.getlist(key)) > 1 for key in ("erp_return", "erp_ref", "list_q", "list_page"))
            or not query["order"] or not query["tab"]
            or query.getlist("erp_return") not in ([], ["1"])
            or "workspace" in query or "directory" in query or "report" in query):
        raise PermissionDenied
    if "erp_ref" in query:
        if (query["tab"] not in _TARGETS or not re.fullmatch(r"[1-9][0-9]{0,18}", query["erp_ref"])
                or set(query) - {"order", "tab", "erp_ref", "erp_return", "list_q", "list_page",
                                 "saved", "erp_recorded", "receipt", "sheet_return", "erp_line", "erp_pmc"}):
            raise PermissionDenied


def queue_params(request):
    if request.GET.get("erp_return") != "1":
        return {}
    params = {"erp_return": "1"}
    q = request.GET.get("list_q", "").strip()
    page = request.GET.get("list_page", "")
    if q and len(q) <= 100 and q.isprintable():
        params["list_q"] = q
    if re.fullmatch(r"[1-9][0-9]{0,8}", page) and int(page) > 1:
        params["list_page"] = page
    return params


def _route(limited, tab):
    from .trade_views import PARTS
    part = "tasks" if limited else "shipping" if tab in PARTS["shipping"][1].split() else "operations"
    return reverse("enterprise-trade-" + part)


def _url(order, limited, tab, params):
    return _route(limited, tab) + "?" + urlencode({"order": order.pk, "tab": tab, **params})


def _current(snapshot, row):
    if row.kind == "design":
        return snapshot["items"].get(row.details["item"]) == row
    if row.kind == "material":
        return snapshot["materials"].get(row.details["material"]) == row
    if row.kind == "plan":
        return snapshot["plans"].get(str(row.pk)) == row
    return row.kind == "contract" and snapshot["groups"]["contract"][-1] == row


def _resolve(request, order, tab, limited, snapshot):
    kind, field = _TARGETS[tab]
    from .trade_domains import for_owner
    if not for_owner(order.owner_id).allows(kind):
        raise PermissionDenied
    ref = int(request.GET["erp_ref"])
    row = next((r for r in snapshot["groups"][kind] if r.pk == ref), None)
    if not row or not _current(snapshot, row):
        raise Http404
    if limited and (row.actor_id != request.user.pk or not order.assignments.filter(
            member=request.user, duty=kind).exists()):
        raise PermissionDenied
    if "erp_line" in request.GET or "erp_pmc" in request.GET:
        from .trade_erp import accepted, bill
        decision = accepted(snapshot)
        bom = bill(snapshot).get(row.details.get("item"))
        if (tab != "material" or not decision or not bom
                or request.GET.getlist("erp_pmc") != [str(decision.pk)]
                or not any(request.GET.getlist("erp_line") == [c["material"]] for c in bom.details["components"])):
            raise Http404
    value = str(row.pk) if field == "plan" else row.details[field] if field else None
    return row, field, value


def bind_write(request, current, tab, limited, snapshot, data):
    """Called within save_step's order lock, after checking role and revision."""
    if "erp_ref" not in request.GET or tab != request.GET["tab"]:
        return None
    row, field, value = _resolve(request, current, tab, limited, snapshot)
    if field and (request.POST.getlist(field) != [value] or str(data.get(field)) != value):
        raise ValidationError("关联记录与所选内容不一致。请回到原记录核对，或退出关联后重新填写。")
    if "erp_line" in request.GET and request.POST.getlist("material") != request.GET.getlist("erp_line"):
        raise ValidationError("物料与带入的审核配置不一致，请重新选择。")
    return row.pk


def _back(order, limited, row, params):
    return _url(order, limited, row.kind, params) + f"#order-entry-{row.pk}"


def queue_navigation(request, ctx):
    """Build an internal return path for an already authorized order."""
    limited = ctx["limited"]
    params = queue_params(request)
    if params:
        queue = {"workspace": "erp"}
        queue.update({k.removeprefix("list_"): v for k, v in params.items() if k.startswith("list_")})
        landing = "enterprise-trade-tasks" if limited else "enterprise-trade-operations"
        ctx["erp_queue"] = reverse(landing) + "?" + urlencode(queue)
        ctx["erp_suffix"] = "&" + urlencode(params)
        ctx.pop("order_list_return", None)
        ctx.pop("list_suffix", None)
    return params


def prepare(request, ctx, snapshot):
    """Call only after trade_page has resolved the actual order and permitted tab."""
    order, tab, limited = ctx["order"], ctx["tab"], ctx["limited"]
    params = queue_navigation(request, ctx)
    if "erp_ref" in request.GET:
        row, field, value = _resolve(request, order, tab, limited, snapshot)
        ctx["erp_origin"] = dict(url=_back(order, limited, row, params), pk=row.pk,
                                 name=SECTIONS[row.kind][0], field=field, value=value)
        ctx["erp_unlink"] = _url(order, limited, tab, params)
        params["erp_ref"] = str(row.pk)
        if "erp_line" in request.GET:
            params.update(erp_line=request.GET["erp_line"], erp_pmc=request.GET["erp_pmc"])
    if params:
        ctx["erp_refresh"] = _url(order, limited, tab, params)


def related(request, ctx, snapshot):
    """Project links from visible history only. Restricted users need both duties."""
    order, tab, limited = ctx["order"], ctx["tab"], ctx["limited"]
    origin = ctx.get("erp_origin")
    form = ctx.get("form")
    if origin and origin["field"] and form is not None and not form.is_bound:
        form.initial[origin["field"]] = origin["value"]
    if tab not in _SOURCE_KINDS and tab not in _TARGETS:
        return
    params = queue_params(request)
    allowed = {key for key, _ in ctx["tabs"]}
    domains = ctx["domains"]
    targets = [key for key, (kind, _) in _TARGETS.items()
               if kind == tab and domains.allows(key) and (not limited or key in allowed)]
    sources = {}
    if tab in _TARGETS:
        kind = _TARGETS[tab][0]
        if domains.allows(kind) and (not limited or kind in allowed):
            sources = {r.pk: r for r in snapshot["groups"][kind] if not limited or r.actor_id == request.user.pk}
    for row in ctx["history"]:
        if targets and _current(snapshot, row) and not snapshot["released"]:
            row.erp_actions = [(_url(order, limited, key, {**params, "erp_ref": row.pk}), SECTIONS[key][0])
                               for key in targets]
        if row.kind in _SOURCE_KINDS:
            row.erp_anchor = True
        source_id = row.details.get("erp_source_step")
        source = sources.get(source_id) if type(source_id) is int else None
        if source:
            row.erp_origin = dict(url=_back(order, limited, source, params),
                                  name=SECTIONS[source.kind][0], pk=source.pk)
