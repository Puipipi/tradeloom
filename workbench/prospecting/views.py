from django import forms
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workbench.business_urls import public_url
from workbench.models import ProspectSearch
from . import service


class SearchForm(forms.Form):
    mode = forms.ChoiceField(
        label="目标", choices=[("retailer", "下游零售商"), ("intermediary", "销售或采购中间人")]
    )
    product = forms.CharField(label="产品", max_length=100, initial="小包装彩带、礼品蝴蝶结")
    market = forms.CharField(label="目标市场", max_length=80, initial="美国")


@never_cache
@require_http_methods(["GET", "POST"])
def discovery(request):
    key = request.GET.get("search", "")
    selected = get_object_or_404(ProspectSearch, criteria=key) if key else None
    form = SearchForm(
        request.POST if request.method == "POST" else None,
        initial={k: getattr(selected, k) for k in ("mode", "product", "market")} if selected else None,
    )
    if request.method == "POST" and request.POST.get("action") == "retry" and selected:
        service.retry(selected.pk)
        service.advance(selected.pk)
        return redirect(public_url("/customers/discover") + "?search=" + selected.criteria)
    if form.is_valid():
        selected = service.start(**form.cleaned_data)
        service.advance(selected.pk)
        return redirect(public_url("/customers/discover") + "?search=" + selected.criteria)
    ctx = {
        "form": form,
        "selected": selected,
        "history": Paginator(ProspectSearch.objects.order_by("-updated", "-pk"), 20).get_page(
            request.GET.get("history_page")
        ),
    }
    if selected:
        ctx["companies"] = Paginator(selected.companies.order_by("name", "pk"), 40).get_page(
            request.GET.get("companies_page")
        )
        ctx["runs"] = Paginator(selected.passes.order_by("-pk"), 15).get_page(request.GET.get("runs_page"))
    return render(request, "workbench/prospect_discovery.html", ctx)
