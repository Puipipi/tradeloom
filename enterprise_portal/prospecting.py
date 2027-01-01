"""Owner-scoped Enterprise entry to evidence-backed public prospecting."""
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from workbench.models import ProspectSearch
from workbench.prospecting.views import SearchForm, has_available_continuation
from workbench.prospecting import service, sites

from . import prospect_batch, prospect_budget, prospect_channels, prospect_costs, prospect_provider
from .email_login import is_verified_enterprise_session
from .models import OwnerMarketTrial
from .policy import capability_policy, is_enterprise_owner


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
@require_POST
@csrf_protect
def market_trial_search(request, trial_id):
    denied = _denial(request)
    if denied:
        return denied
    if not is_enterprise_owner(request.user):
        return HttpResponseForbidden("只有老板可以为自己的市场试验创建潜客搜索。")
    if request.GET or set(request.POST) - {"csrfmiddlewaretoken", "mode"} or len(request.POST.getlist("mode")) != 1:
        return HttpResponseBadRequest("搜索条件无效。")
    trial = get_object_or_404(OwnerMarketTrial.objects.select_related("sku"),
                              pk=trial_id, owner=request.user, sku__owner=request.user)
    sku_snapshot = (trial.basis or {}).get("sku") or {}
    product = sku_snapshot.get("name") or trial.sku.name or trial.sku.sku
    form = SearchForm({"mode": request.POST["mode"], "product": product[:100], "market": trial.country})
    if not form.is_valid():
        return HttpResponseBadRequest("搜索条件无效。")
    search = service.start(**form.cleaned_data, owner=request.user, market_trial=trial)
    return _private_redirect(request, search.criteria)


@never_cache
@require_http_methods(["GET", "POST"])
def discovery(request):
    denied = _denial(request)
    if denied:
        return denied
    allowed = {"search", "history_page", "companies_page", "runs_page", "reuse", "word", "channel_page", "costs"}
    if set(request.GET) - allowed or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        return HttpResponseBadRequest("查询参数无效")
    try:
        history_page = _page(request.GET, "history_page")
        companies_page = _page(request.GET, "companies_page")
        runs_page = _page(request.GET, "runs_page")
        channel_page = _page(request.GET, "channel_page")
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

    if "costs" in request.GET:
        if request.GET["costs"] != "1" or set(request.GET) - {"costs", "search"}:
            return HttpResponseBadRequest("成本页参数无效。")
        return prospect_costs.worksheet(request, selected)

    provider_run = None
    if any(k.startswith("provider-") for k in request.POST):
        provider_run = prospect_provider.execute(request)
        if isinstance(provider_run, HttpResponse):
            return provider_run

    batch = any(k.startswith("batch-") for k in request.POST)
    if batch:
        invalid = prospect_batch.invalid_submission(request)
        if invalid is not None:
            return invalid

    if request.method == "POST" and ("recheck_email" in request.POST.getlist("action") or "email_version" in request.POST):
        if (not selected or set(request.GET) != {"search"} or request.POST.getlist("action") != ["recheck_email"]
                or len(request.POST.getlist("email_version")) != 1 or request.FILES
                or set(request.POST) - {"csrfmiddlewaretoken", "action", "email_version"}):
            return HttpResponseBadRequest("请从原记录单独核对邮箱。")
        if not service.recheck_email(selected.pk, owner=request.user, version=request.POST["email_version"]):
            return HttpResponse("本次核对已过期或已提交，请重新打开原记录。", status=409)
        return _private_redirect(request, selected.criteria)

    channel_form = None
    if any(k.startswith("manual-") for k in request.POST):
        channel_form = prospect_channels.submit(request)
        if not isinstance(channel_form, prospect_channels.ChannelForm):
            return channel_form
    if ("reuse" in request.GET and set(request.GET) != {"reuse"}) or (
            "word" in request.GET and (not selected or selected.market_trial_id or set(request.GET) != {"search", "word"})):
        return HttpResponseBadRequest("请选择一个检索词或已存渠道。")

    form = SearchForm(request.POST if request.method == "POST" and channel_form is None and not batch and provider_run is None else None, initial=(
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
    if selected and selected.market_trial_id and request.method == "POST":
        if (set(request.POST) - {"csrfmiddlewaretoken", "action"}
                or request.POST.getlist("action") != ["continue_trial"]):
            return HttpResponseBadRequest("试验搜索条件无效。")
        service.advance(selected.pk, owner=request.user)
        return _private_redirect(request, selected.criteria)
    if request.method == "POST" and form.is_valid():
        selected = service.start(**form.cleaned_data, owner=request.user)
        service.advance(selected.pk, owner=request.user)
        return _private_redirect(request, selected.criteria)

    history = Paginator(
        ProspectSearch.objects.filter(owner_key=str(request.user.pk)).exclude(
            criteria__startswith=prospect_channels.PREFIX).order_by("-updated", "-pk"), 20,
    ).get_page(history_page)
    context = {
        "form": form, "selected": selected, "history": history,
        "prospect_strategy": prospect_budget.summary(request.user),
        "can_continue": not form.is_bound and has_available_continuation(selected),
        "business_embed": True, "enterprise_business_pane": True,
    }
    if selected:
        context["can_quote_market_prospect"] = (selected.market_trial_id is not None
                                                and capability_policy(request.user)["quotation_data"])
        if "网站要求浏览器验证" in selected.site.get("status", ""):
            context["recheck_pass"] = selected.passes.order_by("-pk").values_list("pk", flat=True).first()
        target = service.email_recheck_target(selected)
        if target:
            context["email_version"] = target[0]
        context["operator_facts"] = sites.operator_facts(selected.site)
        from workbench.prospecting.keywords import suggestions
        context["suggestions"] = suggestions(selected.product,selected.market,selected.mode)
        context["companies"] = Paginator(selected.companies.order_by("name", "pk"), 40).get_page(companies_page)
        context["runs"] = Paginator(selected.passes.order_by("-pk"), 15).get_page(runs_page)
    if not (selected and selected.market_trial_id):
        context.update(prospect_channels.controls(
            request, selected, context.get("suggestions", []), channel_page, channel_form))
        context.update(prospect_batch.controls(request, context["channel_form"]))
        if batch:
            context["provider_review"] = prospect_provider.review(request, context.get("plan"))
        if provider_run is not None:
            context.update(provider_run=provider_run, batch_open=True)
    response = render(request, "workbench/prospect_discovery.html", context)
    response["Cache-Control"] = "no-store"
    return response


def _private_redirect(request, criteria):
    from django.http import HttpResponseRedirect
    from django.utils.http import urlencode

    response = HttpResponseRedirect(reverse("enterprise-prospect-discovery") + "?" + urlencode({"search": criteria}))
    response["Cache-Control"] = "no-store"
    return response
