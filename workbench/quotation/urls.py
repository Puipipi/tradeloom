import json
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import path
from django.views.decorators.http import require_http_methods, require_GET

from workbench.business_urls import public_url
from workbench.customers.service import CustomerError
from workbench.models import Customer
from . import service
from .models import Quotation
from .pricing import MODES, UNITS, QuoteError, rules


def actor(request):
    from workbench.commercial_access import commercial_actor
    return commercial_actor(request)


def body(request):
    try:
        if request.content_type == "application/json":
            value = json.loads(request.body)
            if isinstance(value, dict):
                return value
            raise ValueError
        value = request.POST.dict()
        if "expected_revision" in value:
            value["expected_revision"] = int(value["expected_revision"])
        if "quantities" in value:
            value["quantities"] = value["quantities"].replace("，", ",").split(",") if value["quantities"].strip() else []
        if value.get("action") == "reply":
            value["reply"] = {k[6:]:v for k,v in value.items() if k.startswith("reply_")}
            if value["reply"].get("applies_to"):
                value["reply"]["applies_to"] = value["reply"]["applies_to"].replace("，",",").split(",")
        if value.get("action") == "price":
            value["reply_by_quantity"] = {k[5:]:v for k,v in value.items() if k.startswith("tier_") and v}
        return value
    except (ValueError, UnicodeError):
        raise QuoteError("请求格式不正确。",400) from None


def listing(owner):
    rows = Quotation.objects.filter(owner=owner).select_related("customer").prefetch_related("revisions").order_by("-created_at")[:100]
    return [{"quote_id":q.pk,"revision":r.number,"customer_id":q.customer_id,"customer":q.customer.display_name,
             "product":r.snapshot["product"],"action":r.action,"url":public_url(f"/quotes/{q.pk}/")}
            for q in rows if (r:=list(q.revisions.all())[-1])]


@require_http_methods(["GET","POST"])
def console(request, quote_id=None, api=False):
    owner = actor(request)
    try:
        if request.method == "POST":
            rev = service.change(owner,quote_id,body(request)) if quote_id else service.create(owner,body(request))
            if api:
                return JsonResponse(service.public_data(rev),status=201)
            return redirect(public_url(f"/quotes/{rev.quote_id}/"))
        if not quote_id:
            rows = listing(owner)
            if api:
                payload = {"quotes":rows}
                name = request.GET.get("customer", "").strip()
                if name:
                    customers = Customer.objects.filter(merged_into__isnull=True, display_name__icontains=name[:120])
                    payload["customers"] = list(customers.order_by("display_name","pk").values("id","display_name")[:30])
                return JsonResponse(payload)
            prefill = {k:request.GET.get(k,"") for k in ("market_trial_id","market_sku","market_candidate_id","customer_id")}
            context = {"quotes":rows,"prefill":prefill,"customers":Customer.objects.filter(merged_into__isnull=True).order_by("display_name")}
        else:
            rev = service.latest(owner,quote_id)
            if api:
                return JsonResponse(dict(service.public_data(rev), approved_rule_ids=[key for key, value in rules().items() if isinstance(value, dict) and value.get("approved") is True]))
            context = {"q":service.public_data(rev),"history":rev.quote.revisions.order_by("-number"),
                       "rule_ids":list(rules()),"customer":rev.quote.customer}
        return render(request,"workbench/quotation.html",{**context,"page":"quotes","modes":MODES,"units":UNITS,
                      "business_embed":getattr(settings,"TRADELOOM_DSH_EMBED",False)})
    except (QuoteError,CustomerError) as exc:
        return JsonResponse({"error":str(exc)},status=exc.status,json_dumps_params={"ensure_ascii":False})


@require_GET
def external(request, quote_id, erp=False):
    owner = actor(request)
    try:
        rev = service.latest(owner,quote_id)
        if erp:
            from .erp import handoff
            return JsonResponse(handoff(rev, request.GET))
        return JsonResponse(service.customer_draft(rev))
    except QuoteError as exc:
        return JsonResponse({"error":str(exc)},status=exc.status)


urlpatterns = [
    path("",console),path("api/",console,{"api":True}),
    path("api/<str:quote_id>/customer/",external),path("api/<str:quote_id>/erp-draft/",external,{"erp":True}),
    path("api/<str:quote_id>/",console,{"api":True}),path("<str:quote_id>/",console),
]
