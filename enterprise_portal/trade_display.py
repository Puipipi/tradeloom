"""Read-only presentation pages. Do not pass raw records or the request to a template."""
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse

from .models import TradeStep


SECTIONS = (
    ("询价与核价", (("design","款式与规格"), ("offer","供应商报价"), ("labor","工时登记"),
                   ("cost","成本核算"), ("draft","报价草稿"), ("contract","合同登记"))),
    ("备料与生产", (("material","备料"), ("review","指令核对"), ("stock","出入库"),
                   ("plan","排产"), ("report","生产日报"))),
    ("出货与收支", (("quality","验货"), ("pack","装箱"), ("ship","订舱与出运"),
                   ("payment","收支登记"), ("release","放单"))),
)


def _present(template, kinds, back):
    rows = [(title, [(label, code in kinds) for code, label in items]) for title, items in SECTIONS]
    body = render_to_string(template, {"rows": rows, "back": reverse(back)})
    return HttpResponse(body, headers={
        "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, noarchive",
        "Cache-Control": "private, no-store",
    })


def masked_overview(request):
    if (request.method != "GET" or set(request.GET) != {"report", "scope"}
            or request.GET.getlist("report") != ["display"] or request.GET.getlist("scope") != ["overview"]
            or "X-TradeLoom-Panel" in request.headers):
        raise PermissionDenied
    # Do not hydrate home cards, amounts, attachments or a single user-entered string.
    allowed = [code for _, items in SECTIONS for code, _ in items]
    kinds = set(TradeStep.objects.filter(order__owner=request.user, kind__in=allowed)
                .order_by().values_list("kind", flat=True).distinct())
    return _present("enterprise_portal/overview_display.html", kinds, "enterprise-workbench-overview")


def masked_order(request, orders, part):
    if (request.method != "POST" or request.FILES or set(request.GET)!={"report"}
            or request.GET.getlist("report") != ["display"]
            or set(request.POST)-{"csrfmiddlewaretoken","selected_order"}
            or len(request.POST.getlist("selected_order")) != 1):
        raise PermissionDenied
    try:
        pk = UUID(request.POST["selected_order"])
    except ValueError:
        raise Http404 from None
    selected = orders.filter(pk=pk)
    if not selected.exists():
        raise Http404
    kinds = set(TradeStep.objects.filter(order__in=selected).order_by().values_list("kind",flat=True).distinct())
    return _present("enterprise_portal/trade_display.html", kinds, f"enterprise-trade-{part}")
