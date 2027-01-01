"""Owner-scoped workflow phases. These only narrow existing order permissions."""
from dataclasses import dataclass
from functools import wraps
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import connection, transaction
from django.db.models import Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare

from .models import TradeAssignment, TradeEnablement, TradeOrder

SALES = frozenset(("lead", "offer", "cost", "draft", "contract"))
PRODUCTION = frozenset(("material", "review", "stock", "plan", "report", "quality", "pack"))


@dataclass(frozen=True)
class Domains:
    mode: str = "both"
    revision: int = 0

    @property
    def sales(self):
        return self.mode in ("sales", "both")

    @property
    def production(self):
        return self.mode in ("production", "both")

    @property
    def label(self):
        return dict(TradeEnablement.MODES)[self.mode]

    def allows(self, tab):
        return (self.sales or tab not in SALES) and (self.production or tab not in PRODUCTION)

    def accepts(self, request, part):
        query = request.GET
        if self.mode == "both":
            return True
        if any(not self.allows(k) for k in query.getlist("tab") + query.getlist("step")):
            return False
        reports = set(query.getlist("report"))
        if not self.production:
            if reports & {"equipment", "readiness"} or "staff" in query or "balance" in query:
                return False
            if "erp_template" in query or "erp_sheet" in query:
                return False
            if set(request.POST.getlist("action")) & {"erp_bom", "erp_cancel", "erp_producer"}:
                return False
        if not self.sales and (reports & {"channels", "styles", "retail"} or "quote" in query
                               or ("vendor" in query and query.get("tab") != "material")
                               or "buyer" in query or "buyers" in query.getlist("directory")):
            return False
        # A link may default to a different first tab. Never reinterpret a stale POST that way.
        if request.method == "POST" and query.get("order") and "tab" not in query:
            if (part == "operations" and not self.sales) or (part == "shipping" and not self.production):
                return False
        return True


def for_owner(owner_id):
    values = TradeEnablement.objects.filter(owner_id=owner_id).values("mode", "revision").first()
    return Domains(**(values or {}))


def active_assignments(user):
    # Filter each assignment, even for a member working with several owners.
    return TradeAssignment.objects.filter(member=user).exclude(
        Q(order__owner__trade_phase__mode="sales", duty__in=PRODUCTION) |
        Q(order__owner__trade_phase__mode="production", duty__in=SALES))


def phase_writes(view):
    """Serialize phase switches with order writes, including the first switch with no row yet."""
    @wraps(view)
    def dispatch(request, *args, **kwargs):
        if request.method != "POST":
            return view(request, *args, **kwargs)
        # Retain the existing independent finance and release transaction boundaries.
        # Export is a read-only POST. It creates its own repeatable-read snapshot.
        if (kwargs.get("part") == "shipping" and not request.GET
                and request.POST.getlist("action") == ["month_accountant"]):
            return view(request, *args, **kwargs)
        if (kwargs.get("part") in ("shipping", "tasks")
                and request.GET.get("tab") in ("payment", "payable", "release", "ship")):
            return view(request, *args, **kwargs)
        from .email_login import is_verified_enterprise_session
        from .policy import can_view_business_workflows, trade_member
        if not is_verified_enterprise_session(request):
            return view(request, *args, **kwargs)
        if kwargs.get("part") == "tasks":
            if not trade_member(request.user):
                return view(request, *args, **kwargs)
            try:
                key = UUID(request.GET.get("order", ""))
            except ValueError:
                return view(request, *args, **kwargs)
            owner = TradeAssignment.objects.filter(member=request.user, order_id=key).values_list(
                "order__owner_id", flat=True).first()
        else:
            owner = request.user.pk if can_view_business_workflows(request.user) else None
        if owner is None:
            return view(request, *args, **kwargs)
        with transaction.atomic():
            users = get_user_model()
            if connection.vendor == "postgresql" and "domains" not in request.GET.getlist("report"):
                # Shared reads let unrelated orders progress together. A settings
                # change waits for them, including when no preference exists yet.
                quote = connection.ops.quote_name
                table, pk = quote(users._meta.db_table), quote(users._meta.pk.column)
                with connection.cursor() as cursor:
                    cursor.execute(f"SELECT 1 FROM {table} WHERE {pk} = %s FOR SHARE", [owner])
                    if cursor.fetchone() is None:
                        raise Http404
            else:
                users.objects.select_for_update().only("pk").get(pk=owner)
            return view(request, *args, **kwargs)
    return dispatch


def unavailable(request, *, member=False):
    return render(request, "enterprise_portal/trade_domains.html", {
        "disabled": True, "member": member, "title": "当前环节尚未启用",
    }, status=403)


def settings_page(request, domains):
    """Called after verified workflow-owner and CSRF checks in the operations pane."""
    query = request.GET
    if (set(query) - {"report", "order"} or query.getlist("report") != ["domains"]
            or len(query.getlist("order")) > 1):
        return HttpResponseBadRequest("请从业务启用入口重新进入。")
    order = None
    target = reverse("enterprise-trade-operations")
    if "order" in query:
        try:
            key = UUID(query["order"])
        except ValueError:
            raise Http404
        order = get_object_or_404(TradeOrder, owner=request.user, pk=key)
        target += f"?order={order.pk}&tab=design"
    signer = signing.Signer(salt="trade-domains")
    stamp = signer.signature(f"{request.user.pk}/{target}/{domains.revision}")
    conflict = False
    if request.method == "POST":
        post = request.POST
        if (request.FILES or set(post) - {"csrfmiddlewaretoken", "mode", "scope_version", "confirm_phase"}
                or any(len(values) != 1 for _, values in post.lists())
                or post.get("confirm_phase") != "on" or post.get("mode") not in dict(TradeEnablement.MODES)):
            return HttpResponseBadRequest("请选择一个业务范围并确认。")
        if not constant_time_compare(post.get("scope_version", ""), stamp):
            conflict = True
        else:
            if post["mode"] != domains.mode:
                TradeEnablement.objects.update_or_create(owner=request.user, defaults={
                    "mode": post["mode"], "revision": domains.revision + 1,
                })
            return redirect(target)
    return render(request, "enterprise_portal/trade_domains.html", dict(
        domains=domains, title="业务启用", choices=TradeEnablement.MODES, target=target,
        order=order, scope_version=stamp, conflict=conflict,
    ), status=409 if conflict else 200)
