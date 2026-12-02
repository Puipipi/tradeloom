from django import forms
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workbench.business_urls import public_url
from workbench.models import ProspectSearch
from . import pages, service


class SearchForm(forms.Form):
    mode = forms.ChoiceField(
        label="目标", choices=[("retailer", "下游零售商"), ("intermediary", "销售或采购中间人")]
    )
    product = forms.CharField(label="产品", max_length=100, initial="小包装彩带、礼品蝴蝶结")
    market = forms.CharField(label="目标市场", max_length=80, initial="美国")

    usage = forms.ChoiceField(
        label="网站用途",
        required=False,
        choices=[
            ("", "按产品和市场查找"),
            ("direct", "核实这家公司"),
            ("reference", "以该网站的产品寻找其他公司"),
        ],
    )
    url = forms.CharField(label="公开网站或域名", required=False, max_length=1500)
    notes = forms.CharField(
        label="补充公开产品说明（可选）",
        required=False,
        max_length=1500,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def clean(self):
        data = super().clean()
        raw = data.get("url", "")
        if data.get("usage"):
            url = pages.safe_url(raw if "://" in raw else "https://" + raw)
            if not url:
                self.add_error("url", "请输入有效的公开网站或域名")
            data["url"] = url
        elif raw:
            self.add_error("usage", "请选择核实公司或以产品寻找其他公司")
        return data


@never_cache
@require_http_methods(["GET", "POST"])
def discovery(request):
    key = request.GET.get("search", "")
    selected = get_object_or_404(ProspectSearch, criteria=key) if key else None
    trial_id = selected.site.get("market_trial_id") if selected else None
    if trial_id:
        from workbench.commercial_access import commercial_actor
        from workbench.market_assistant.models import MarketTrial

        get_object_or_404(MarketTrial, pk=trial_id, owner=commercial_actor(request))
        if request.method == "POST":
            if request.POST.get("action") == "retry":
                service.retry(selected.pk)
            service.advance(selected.pk)
            return redirect(public_url("/customers/discover") + "?search=" + selected.criteria)
    form = SearchForm(
        request.POST if request.method == "POST" else None,
        initial=(
            dict(
                mode=selected.mode,
                product=selected.product,
                market=selected.market,
                usage=selected.site.get("usage", ""),
                url=selected.site.get("url", ""),
            )
            if selected
            else None
        ),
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
        "history": Paginator(ProspectSearch.objects.exclude(site__has_key="market_trial_id").order_by("-updated", "-pk"), 20).get_page(
            request.GET.get("history_page")
        ),
    }
    if selected:
        ctx["companies"] = Paginator(selected.companies.order_by("name", "pk"), 40).get_page(
            request.GET.get("companies_page")
        )
        ctx["runs"] = Paginator(selected.passes.order_by("-pk"), 15).get_page(request.GET.get("runs_page"))
    return render(request, "workbench/prospect_discovery.html", ctx)
