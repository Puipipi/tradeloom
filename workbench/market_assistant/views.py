import json
from urllib.parse import urlencode
from importlib.util import find_spec

from django.db import transaction
from django.http import JsonResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from workbench.business_urls import public_url
from .analysis import compare
from .models import MarketHandoff, MarketTrial
from .service import OutcomeForm, TrialForm, briefs, performance, quote_context, record, trial_window


def actor(request):
    from workbench.commercial_access import commercial_actor
    return commercial_actor(request)


def detail(trial):
    candidates = []
    if find_spec("workbench.prospecting") is not None:
        from workbench.models import ProspectCompany
        for handoff in trial.handoffs.all():
            rows = ProspectCompany.objects.filter(search__criteria=handoff.search_key).order_by("name", "pk")
            for company in rows:
                if company.evidence:
                    query = urlencode(dict(sku=handoff.sku,candidate=company.pk))
                    candidates.append(dict(sku=handoff.sku,id=company.pk,name=company.name,
                        evidence=company.evidence,assessment=company.assessment,
                        quote_url=public_url(f"/market-assistant/{trial.pk}/handoff/quote/") + "?" + query))
    start,end = trial_window(trial)
    return dict(id=trial.pk,window=dict(start=start.isoformat(),end=end.isoformat()),candidates=candidates, analysis=trial.snapshot, performance=performance(trial), briefs=briefs(trial),
                handoffs=list(trial.handoffs.values("sku","search_key")))


def data(request):
    if request.content_type != "application/json":
        return request.POST
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


@require_http_methods(["GET","POST"])
def index(request, api=False):
    owner = actor(request)
    raw = data(request) if request.method == "POST" else None
    if raw is not None and isinstance(raw.get("skus"), list):
        values = raw["skus"]
        raw = dict(raw, skus="\n".join(values) if all(isinstance(s,str) for s in values) else "")
    form = TrialForm(raw)
    if form.is_valid():
        value = form.cleaned_data
        trial = MarketTrial.objects.create(owner=owner, country=value["country"], cohort=value["cohort"],
                                          snapshot=compare(**value, owner=owner))
        if api:
            return JsonResponse(detail(trial), status=201)
        return redirect(public_url(f"/market-assistant/{trial.pk}/"))
    trials = MarketTrial.objects.filter(owner=owner).order_by("-created_at")
    if api:
        if raw is not None:
            return JsonResponse({"errors":form.errors},status=400)
        return JsonResponse({"trials":list(trials.values("id","country","cohort","created_at"))})
    return render(request,"workbench/market_index.html",{"form":form,"trials":trials},status=400 if raw is not None else 200)


@require_http_methods(["GET"])
def show(request, pk, api=False):
    trial = get_object_or_404(MarketTrial, owner=actor(request), pk=pk)
    payload = detail(trial)
    return JsonResponse(payload) if api else render(request,"workbench/market_trial.html",
        dict(payload, trial=trial, outcome_form=OutcomeForm()))


@require_POST
def outcome(request, pk, api=False):
    trial = get_object_or_404(MarketTrial, owner=actor(request), pk=pk)
    form = OutcomeForm(data(request))
    if form.is_valid():
        try:
            record(trial,form.cleaned_data)
        except ValueError as error:
            form.add_error(None,str(error))
        else:
            return JsonResponse(detail(trial)) if api else redirect(public_url(f"/market-assistant/{pk}/"))
    if api:
        return JsonResponse({"errors":form.errors},status=400)
    return render(request,"workbench/market_trial.html",dict(detail(trial),trial=trial,outcome_form=form),status=400)


@require_POST
@transaction.atomic
def handoff(request, pk, api=False):
    trial = get_object_or_404(MarketTrial, owner=actor(request), pk=pk)
    brief = next((b for b in briefs(trial) if b["sku"] == data(request).get("sku")),None)
    if brief is None:
        return HttpResponseBadRequest("SKU 不属于此批次")
    if not find_spec("workbench.prospecting"):
        return JsonResponse({"error":"本工作区尚未接入线索发现"},status=503)
    from workbench.prospecting.service import start
    search = start(mode=brief["mode"],product=brief["product"],market=brief["market"], market_trial_id=trial.pk, market_sku=brief["sku"], market_brief=brief)
    MarketHandoff.objects.get_or_create(trial=trial,sku=brief["sku"],defaults={"search_key":search.criteria})
    url = public_url("/customers/discover") + "?search=" + search.criteria
    return JsonResponse(dict(search_id=search.pk, search_key=search.criteria, url=url)) if api else redirect(url)


@require_http_methods(["GET"])
def quote_prefill(request, pk):
    try:
        context = quote_context(actor(request), pk, request.GET.get("sku"), request.GET.get("candidate"))
    except ValueError as error:
        return HttpResponseBadRequest(str(error))
    fields = {k:context[k] for k in ("market_trial_id","market_sku","market_candidate_id") if context[k]}
    return redirect(public_url("/quotes/") + "?" + urlencode(fields))
