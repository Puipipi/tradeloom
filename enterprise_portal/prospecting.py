"""Owner-scoped Enterprise entry to evidence-backed public prospecting."""
from django.core.paginator import Paginator
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workbench.models import ProspectSearch
from workbench.prospecting.views import SearchForm, has_available_continuation
from workbench.prospecting import service, sites

from .email_login import is_verified_enterprise_session
from .policy import capability_policy


def _denial(request):
    if not is_verified_enterprise_session(request):
        response = JsonResponse({"ok": False, "error_code": "enterprise_session_required"}, status=401)
    elif not capability_policy(request.user)["customer_insights"]:
        response = JsonResponse({"ok": False, "error_code": "permission_denied"}, status=403)
    elif request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        response = JsonResponse({"ok": False, "error_code": "cross_site_request"}, status=403)
    else:
        return None
    response["Cache-Control"] = "no-store"
    return response


def _page(values, name):
    raw = values.get(name, "1")
    if not raw.isascii() or not raw.isdecimal() or int(raw) < 1 or int(raw) > 1_000_000:
        raise ValueError
    return int(raw)


@never_cache
@require_http_methods(["GET", "POST"])
def discovery(request):
    denied = _denial(request)
    if denied:
        return denied
    allowed = {"search", "history_page", "companies_page", "runs_page"}
    if set(request.GET) - allowed or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        return HttpResponseBadRequest("查询参数无效")
    try:
        history_page = _page(request.GET, "history_page")
        companies_page = _page(request.GET, "companies_page")
        runs_page = _page(request.GET, "runs_page")
    except ValueError:
        return HttpResponseBadRequest("页码无效")

    key = request.GET.get("search", "")
    selected = None
    if key:
        if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
            return HttpResponseBadRequest("搜索标识无效")
        selected = ProspectSearch.objects.filter(criteria=key, owner_key=str(request.user.pk)).first()
        if selected is None:
            return JsonResponse({"ok": False, "error_code": "not_found"}, status=404)

    form = SearchForm(request.POST if request.method == "POST" else None, initial=(
        dict(
            mode=selected.mode, product=selected.product, market=selected.market,
            usage=selected.site.get("usage", ""), url=selected.site.get("url", ""),
        ) if selected else None
    ))
    if request.method == "POST" and request.POST.get("action") == "recheck_site" and selected:
        service.advance(selected.pk, owner=request.user, recheck_pass=request.POST.get("pass_id", ""))
        return _private_redirect(request, selected.criteria)
    if request.method == "POST" and request.POST.get("action") == "retry" and selected:
        service.retry(selected.pk, owner=request.user)
        service.advance(selected.pk, owner=request.user)
        return _private_redirect(request, selected.criteria)
    if request.method == "POST" and form.is_valid():
        selected = service.start(**form.cleaned_data, owner=request.user)
        service.advance(selected.pk, owner=request.user)
        return _private_redirect(request, selected.criteria)

    history = Paginator(
        ProspectSearch.objects.filter(owner_key=str(request.user.pk)).order_by("-updated", "-pk"), 20,
    ).get_page(history_page)
    context = {
        "form": form, "selected": selected, "history": history,
        "can_continue": not form.is_bound and has_available_continuation(selected),
        "business_embed": True, "enterprise_business_pane": True,
    }
    if selected:
        if "网站要求浏览器验证" in selected.site.get("status", ""):
            context["recheck_pass"] = selected.passes.order_by("-pk").values_list("pk", flat=True).first()
        context["operator_facts"] = sites.operator_facts(selected.site)
        context["companies"] = Paginator(selected.companies.order_by("name", "pk"), 40).get_page(companies_page)
        context["runs"] = Paginator(selected.passes.order_by("-pk"), 15).get_page(runs_page)
    response = render(request, "workbench/prospect_discovery.html", context)
    response["Cache-Control"] = "no-store"
    return response


def _private_redirect(request, criteria):
    from django.http import HttpResponseRedirect
    from django.utils.http import urlencode

    response = HttpResponseRedirect(reverse("enterprise-prospect-discovery") + "?" + urlencode({"search": criteria}))
    response["Cache-Control"] = "no-store"
    return response
