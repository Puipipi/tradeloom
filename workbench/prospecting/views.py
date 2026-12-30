import ipaddress

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workbench.business_urls import public_url
from workbench.models import ProspectSearch
from . import pages, service, sites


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
        label="粘贴浏览器中看到的公开文字（可选）",
        strip=False,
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


def has_available_continuation(search):
    return bool(search and search.frontier and len(search.visited) < service.MAX_VISITS)


@never_cache
@require_http_methods(["GET", "POST"])
def discovery(request):
    try:
        local_peer = ipaddress.ip_address(request.META.get("REMOTE_ADDR", "")).is_loopback
    except ValueError:
        local_peer = False
    if settings.ROOT_URLCONF != "config.urls" or not local_peer:
        return HttpResponseForbidden("此旧工作台入口仅供本机回环连接使用")
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return HttpResponseForbidden("拒绝跨站请求")
    key = request.GET.get("search", "")
    selected = get_object_or_404(ProspectSearch, criteria=key, owner_key__isnull=True) if key else None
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
    if request.method == "POST" and request.POST.get("action") == "recheck_site" and selected:
        service.advance(selected.pk, recheck_pass=request.POST.get("pass_id", ""))
        return redirect(public_url("/customers/discover") + "?search=" + selected.criteria)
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
        "can_continue": not form.is_bound and has_available_continuation(selected),
        "history": Paginator(ProspectSearch.objects.filter(owner_key__isnull=True).order_by("-updated", "-pk"), 20).get_page(
            request.GET.get("history_page")
        ),
    }
    if selected:
        if "网站要求浏览器验证" in selected.site.get("status", ""):
            ctx["recheck_pass"] = selected.passes.order_by("-pk").values_list("pk", flat=True).first()
        ctx["operator_facts"] = sites.operator_facts(selected.site)
        from .keywords import suggestions
        ctx["suggestions"] = suggestions(selected.product,selected.market,selected.mode)
        ctx["companies"] = Paginator(selected.companies.order_by("name", "pk"), 40).get_page(
            request.GET.get("companies_page")
        )
        ctx["runs"] = Paginator(selected.passes.order_by("-pk"), 15).get_page(request.GET.get("runs_page"))
    return render(request, "workbench/prospect_discovery.html", ctx)
