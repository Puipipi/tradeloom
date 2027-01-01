"""Directory and customer insight projections for the enterprise personal pane."""
import re
from datetime import timedelta
from heapq import nsmallest
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import InvalidPage, Paginator
from django.db import connection
from django.db.models import Case, Count, F, Max, OuterRef, Q, Subquery, When
from django.db.models.expressions import RawSQL
from django.db.models.functions import TruncMonth
from django.http import Http404, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from workbench.customers.service import (
    customer_activity_months,
    customer_event_chart_context, customer_monthly_activity,
)
from workbench.models import Customer, CustomerAlias, CustomerEvent, CustomerMerge, CustomerPrediction

from .email_login import is_verified_enterprise_session
from .policy import capability_policy
from .customer_profiles import GRADES, STATUSES, can_create, create_customer, profile_context
from .models import OwnerCustomerProfile, OwnerCustomerCommunication


PAGE_SIZE = 25
CUSTOMER_ID = re.compile(r"[a-f0-9]{32}")
EVENT_LABELS = {
    CustomerEvent.Kind.INQUIRY: "询盘",
    CustomerEvent.Kind.QUOTATION: "报价",
    CustomerEvent.Kind.ORDER: "订单",
    CustomerEvent.Kind.ISSUE: "问题",
    CustomerEvent.Kind.REPLY: "回复",
}
PREDICTION_LABELS = {
    CustomerPrediction.Result.RECOMMENDED: "建议跟进",
    CustomerPrediction.Result.NOT_RECOMMENDED: "暂不建议跟进",
    CustomerPrediction.Result.INSUFFICIENT_DATA: "数据不足",
}
OUTCOME_LABELS = {
    CustomerPrediction.Outcome.PENDING: "等待观察",
    CustomerPrediction.Outcome.ORDER_PLACED: "观察期内有订单",
    CustomerPrediction.Outcome.NO_ORDER: "观察期内无订单",
    "censored": "观察不足",
}


def _filters(params, *, timeline=False):
    options = {"grade": dict(GRADES), "status": [*dict(STATUSES), "archived"],
               "sort": ("name", "-last_follow", "-last_order", "-created")}
    options.update({"tab": ("overview", "profile", "analysis"), "edit": ("1",)} if timeline else {"new": ("1",)})
    if any(params.get(key) and params[key] not in values for key, values in options.items()):
        raise ValueError
    names = {"q", "page", *options}
    if timeline:
        names.update(("events", "inquiry_page"))
    elif "care_page" in params:
        if set(params) != {"care_page"}:
            raise ValueError
        names.add("care_page")
    if set(params) - names or any(len(params.getlist(name)) > 1 for name in params):
        raise ValueError
    query = params.get("q", "").strip()
    if len(query) > 200 or any(ord(char) < 32 for char in query):
        raise ValueError
    pages = {}
    for name in ("page", "events", "inquiry_page") if timeline else ("page", "care_page"):
        value = params.get(name, "1")
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) < 1:
            raise ValueError
        pages[name] = int(value)
    return query, pages


def _query_string(query, page=1, params=None):
    return urlencode({key: value for key, value in (
        ("q", query), ("page", page if page != 1 else ""),
        *((key, (params or {}).get(key)) for key in ("grade", "status", "sort")),
    ) if value})


def _projection_context(caps):
    return {
        "business_embed": True,
        "enterprise_business_pane": True,
        "caps": caps,
        "customer_title": "客户洞察" if caps["customer_insights"] else "客户名录",
    }


def _alias_matches(query, *, exact=False):
    # Start from matching confirmed aliases and walk upward to each current customer.
    pattern = None if exact else "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return RawSQL("""
        WITH RECURSIVE matching(id, merged_into_id) AS (
            SELECT customer.id, customer.merged_into_id
            FROM workbench_customer customer
            JOIN workbench_customeralias alias ON alias.customer_id = customer.id
            WHERE alias.decision = %s AND (alias.raw_text ILIKE %s OR alias.normalized_text = %s)
            UNION
            SELECT parent.id, parent.merged_into_id
            FROM workbench_customer parent
            JOIN matching child ON parent.id = child.merged_into_id
        )
        SELECT id FROM matching WHERE merged_into_id IS NULL
    """, (CustomerAlias.Decision.CONFIRMED, pattern, query if exact else None))


def _family_ids(customer_id):
    return RawSQL("""
        WITH RECURSIVE family(id) AS (
            SELECT %s::varchar
            UNION
            SELECT customer.id
            FROM workbench_customer customer
            JOIN family parent ON customer.merged_into_id = parent.id
        )
        SELECT id FROM family
    """, (customer_id,))


def _directory_summary(customer_ids):
    if not customer_ids:
        return {}
    today = timezone.localdate()
    with connection.cursor() as cursor:
        cursor.execute("""
            WITH RECURSIVE family(root_id, customer_id) AS (
                SELECT id, id FROM workbench_customer WHERE id = ANY(%s)
                UNION
                SELECT parent.root_id, customer.id
                FROM workbench_customer customer
                JOIN family parent ON customer.merged_into_id = parent.customer_id
            ),
            events AS (
                SELECT root_id, count(*) AS total,
                       max(occurred_on) FILTER (WHERE event_type = %s) AS last_order
                FROM family JOIN workbench_customerevent event ON event.customer_id = family.customer_id
                WHERE event_type = ANY(%s) AND occurred_on <= %s
                GROUP BY root_id
            )
            SELECT family.root_id, coalesce(events.total, 0), events.last_order, 0::bigint
            FROM family LEFT JOIN events USING (root_id)
            WHERE family.root_id = family.customer_id
        """, (
            customer_ids, CustomerEvent.Kind.ORDER, list(EVENT_LABELS), today,
        ))
        return {root: (count, last_order, actions) for root, count, last_order, actions in cursor.fetchall()}


def _contact_break_notices(profiles, blocked, detail_query):
    from .customer_breaks import upcoming_break

    now = timezone.now()
    current = profiles.filter(
        customer__merged_into__isnull=True, archived=False, details__has_key="contact_breaks",
    ).exclude(blocked).exclude(details__contact_breaks="").values_list(
        "customer_id", "customer__display_name", "details__display_name", "details__timezone", "details__contact_breaks",
    )

    def candidates():
        for pk, shared, name, zone, dates in current.iterator(chunk_size=128):
            if not CUSTOMER_ID.fullmatch(pk) or not isinstance(dates, str) or not dates.strip():
                continue
            if not isinstance(zone, str) or not zone.strip():
                continue
            period = upcoming_break({"timezone": zone, "contact_breaks": dates}, now)
            if period:
                yield (period["remaining"], period["end"], period["start"], pk, name or shared)

    suffix = "?tab=profile" + ("&" + detail_query if detail_query else "")
    return [
        dict(name=name, start=start, end=end, remaining=remaining,
             url=reverse("enterprise-workbench-customer-detail", args=[pk]) + suffix)
        for remaining, end, start, pk, name in nsmallest(3, candidates())
    ]


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def directory(request):
    if request.method == "POST" and request.POST.get("operation") != "create_customer":
        return HttpResponseNotAllowed(["GET"])
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["customer_data"]:
        raise PermissionDenied
    try:
        query, pages = _filters(request.GET)
    except ValueError:
        return JsonResponse({"detail": "客户筛选参数无效。"}, status=400)
    if request.GET.get("new") or request.method == "POST":
        return create_customer(request, _projection_context(caps))
    customers = Customer.objects.filter(merged_into__isnull=True).order_by("display_name", "id")
    private = caps["owner_tools"] and caps["customer_insights"]
    profiles = OwnerCustomerProfile.objects.filter(owner=request.user)
    logs = OwnerCustomerCommunication.objects.filter(profile__owner=request.user)
    filters = {key: request.GET.get(key, "") for key in ("grade", "status", "sort")}
    if private:
        filtered = profiles
        if filters["grade"]:
            filtered = filtered.filter(grade=filters["grade"])
        if filters["status"]:
            filtered = filtered.filter(archived=True) if filters["status"] == "archived" else filtered.filter(
                status=filters["status"], archived=False)
        if filters["grade"] or filters["status"]:
            customers = customers.filter(pk__in=filtered.values("customer_id"))
        if filters["sort"] == "-created":
            customers = customers.order_by("-created_at", "id")
        elif filters["sort"] == "-last_follow":
            latest = logs.filter(profile__customer=OuterRef("pk")).values("happened_on")[:1]
            customers = customers.annotate(last_follow=Subquery(latest)).order_by(F("last_follow").desc(nulls_last=True), "id")
        elif filters["sort"] == "-last_order":
            latest = RawSQL("""
                WITH RECURSIVE family(id) AS (
                    SELECT workbench_customer.id
                    UNION SELECT c.id FROM workbench_customer c JOIN family f ON c.merged_into_id=f.id
                )
                SELECT max(occurred_on) FROM workbench_customerevent
                WHERE customer_id IN (SELECT id FROM family) AND event_type=%s AND occurred_on<=%s
            """, (CustomerEvent.Kind.ORDER, timezone.localdate()))
            customers = customers.annotate(last=latest).order_by(F("last").desc(nulls_last=True), "id")
    if query:
        matching = Q(display_name__icontains=query)
        if caps["customer_alias_data"]:
            matching |= Q(pk__in=_alias_matches(query))
        if private:
            fields = Q(contacts__icontains=query)
            for key in ("display_name", "name_en", "short_name", "country", "region", "main_email", "main_phone", "owner", "tags"):
                fields |= Q(**{f"details__{key}__icontains": query})
            matching |= Q(pk__in=profiles.filter(fields).values("customer_id"))
        customers = customers.filter(matching)
    page = Paginator(customers.values("id", "display_name", "created_at", "updated_at"), PAGE_SIZE).get_page(pages["page"])
    customers = list(page.object_list)
    summaries = _directory_summary([customer["id"] for customer in customers]) if caps["customer_insights"] else {}
    owner_open_actions = {}
    break_notices = []
    care_due = []
    detail_query = _query_string(query, page.number, filters)
    if caps["owner_tools"]:
        from .customer_followups import owner_directory_followups
        owner_open_actions, blocked = owner_directory_followups(request.user, [row["id"] for row in customers])
        if private and page.number == 1 and not (query or filters["grade"] or filters["status"]):
            break_notices = _contact_break_notices(profiles, blocked, detail_query)
            if caps["batch_detail"] and caps["customer_alias_data"]:
                from .customer_loyalty import agenda
                care_due = agenda(profiles, blocked, pages["care_page"])
    if private:
        profile_map = {p.customer_id: p for p in profiles.filter(customer_id__in=[row["id"] for row in customers])
                       .annotate(last_follow=Max("communications__happened_on"))}
    for customer in customers:
        if private:
            customer["profile"] = profile_map.get(customer["id"])
        if caps["customer_insights"]:
            customer["event_count"], customer["last_order"], customer["open_actions"] = summaries.get(
                customer["id"], (0, None, 0),
            )
            if caps["owner_tools"]:
                customer["open_actions"] = owner_open_actions.get(customer["id"], 0)
        if caps["customer_alias_data"] and CUSTOMER_ID.fullmatch(customer["id"]):
            url = reverse("enterprise-workbench-customer-detail", args=[customer["id"]])
            customer["detail_url"] = url + ("?" + detail_query if detail_query else "")
    from .panel_snapshot import render_snapshot
    return render_snapshot(request, "workbench/enterprise_customer_directory.html", "workbench/customer_snapshot.html", {
        **_projection_context(caps),
        "customers": customers,
        "page": page,
        "query": query,
        "page_query": _query_string(query, params=filters),
        "private_crm": private, "can_create": can_create(caps), "filters": filters,
        "contact_break_notices": break_notices, "care_due": care_due,
        "grade_choices": GRADES, "status_choices": STATUSES,
        "sort_links": {key: "?" + _query_string(query, params={**filters, "sort": value}) for key, value in
                       (("name", "name"), ("last_follow", "-last_follow"), ("last_order", "-last_order"), ("created", "-created"))},
    })


@never_cache
@require_GET
def detail(request, customer_id):
    return render_detail(request, customer_id)


def _detail_filters(params):
    """Keep candidate navigation separate from directory filters and action URLs."""
    origin = None
    if "from_candidate" in params:
        if (set(params) - {"from_candidate", "tab", "events", "edit", "inquiry_page"}
                or len(params.getlist("from_candidate")) != 1 or not CUSTOMER_ID.fullmatch(params["from_candidate"])):
            raise ValueError
        params = params.copy()
        origin = params.pop("from_candidate")[0]
    query, pages = _filters(params, timeline=True)
    return query, pages, origin


def _inquiry_navigation(request, customer_id, caps, origin):
    """Only carry a validated customer detail query and a still accessible candidate."""
    params = request.GET.copy()
    candidate_url = ""
    if origin:
        from .customer_operations import workbook_candidate_url
        candidate_url = workbook_candidate_url(request.user.pk, caps, origin, customer_id=customer_id)
        if not candidate_url:
            params.pop("from_candidate")
    return params, candidate_url


def _history_rows(events, customer_id, context):
    # Limit identity to the same validated evidence already visible in this owner's detail.
    fields = {}
    reminders = {}
    visible = {item["id"] for item in context.get("owner_inquiries", ())}
    for row in context.get("owner_inquiry_followups", ()):
        review = row.review
        visible.add(review.event_id)
        status = "已失效" if row.is_stale else row.get_status_display()
        reminders.setdefault(review.event_id, []).append(f"复核 v{review.revision} 个人提醒{status}")
    if visible:
        # A candidate has at most one inquiry. A shared source does not prove what a reply answered.
        inquiry = events.filter(
            customer_id=customer_id, event_type=CustomerEvent.Kind.INQUIRY, pk__in=visible,
            source_candidate_id=OuterRef("source_candidate_id"),
        ).order_by().values("pk")
        fields["visible_inquiry"] = Case(
            When(customer_id=customer_id, event_type=CustomerEvent.Kind.INQUIRY, pk__in=visible, then=F("pk")),
            When(customer_id=customer_id, event_type=CustomerEvent.Kind.REPLY, then=Subquery(inquiry)),
        )
    rows = events.order_by("-occurred_on", "-created_at", "id").values("event_type", "occurred_on", **fields)
    return rows, reminders


def _history_label(event, reminders):
    kind = event["event_type"]
    inquiry = event.get("visible_inquiry")
    if kind == CustomerEvent.Kind.REPLY:
        return f"回复 · 同源询盘编号 {inquiry}" if inquiry else "回复 · 未核实同源询盘"
    if kind == CustomerEvent.Kind.INQUIRY:
        if not inquiry:
            return "询盘 · 当前无法核对编号"
        status = " · ".join(reminders.get(inquiry, ())) or "本页未列出对应个人提醒"
        return f"询盘编号 {inquiry} · {status}"
    return EVENT_LABELS[kind]


def render_detail(request, customer_id, *, backtest=None, backtest_fields=None, inquiry_assessment_preview=None, profile_ui=None):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["customer_alias_data"]:
        raise PermissionDenied
    if not CUSTOMER_ID.fullmatch(customer_id):
        raise Http404
    try:
        query, pages, origin = _detail_filters(request.GET)
    except ValueError:
        return JsonResponse({"detail": "客户筛选参数无效。"}, status=400)
    customer = get_object_or_404(
        Customer.objects.values("id", "display_name"), pk=customer_id, merged_into__isnull=True,
    )
    family = _family_ids(customer_id)
    confirmed_aliases = CustomerAlias.objects.filter(
        customer_id__in=family, decision=CustomerAlias.Decision.CONFIRMED,
    ).order_by("raw_text", "id")
    return_query = _query_string(query, pages["page"], request.GET)
    directory_url = reverse("enterprise-workbench-customers")
    context = {
        **_projection_context(caps),
        "customer": customer,
        "aliases": confirmed_aliases.values_list("raw_text", flat=True),
        "directory_url": directory_url + ("?" + return_query if return_query else ""),
        "return_query": return_query,
    }
    context["inquiry_params"], context["candidate_return_url"] = _inquiry_navigation(request, customer_id, caps, origin)
    if context["candidate_return_url"]:
        context["return_query"] = urlencode({"from_candidate": origin})
    if caps["owner_tools"] and "inquiry_page" in request.GET:
        context["return_query"] = "&".join(filter(None, (
            context["return_query"], urlencode({"inquiry_page": pages["inquiry_page"]}),
        )))
    if inquiry_assessment_preview:
        context["inquiry_assessment_preview"] = inquiry_assessment_preview
    if caps["customer_alias_reassign"] or caps["customer_merge"]:
        context["identity_customers"] = list(Customer.objects.filter(
            merged_into__isnull=True, pk__regex=CUSTOMER_ID.pattern,
        ).exclude(pk=customer_id).order_by("display_name", "id").values("id", "display_name"))
    if caps["customer_alias_reassign"]:
        context["identity_aliases"] = [{
            "id": row["id"], "name": row["raw_text"], "customer_id": row["customer_id"],
            "version": row["updated_at"].isoformat(),
        } for row in confirmed_aliases.values("id", "raw_text", "customer_id", "updated_at")]
    if caps["customer_merge"]:
        context["merge_history"] = CustomerMerge.objects.filter(target_customer_id=customer_id).order_by(
            "-created_at", "id",
        ).values("created_at", "source_customer__display_name", "note")[:30]
    if caps["owner_tools"]:
        from .customer_evidence import owner_customer_evidence_context
        try:
            context.update(owner_customer_evidence_context(request.user, customer_id, inquiry_page=pages["inquiry_page"]))
        except InvalidPage:
            raise Http404 from None
    if caps["customer_insights"]:
        today = timezone.localdate()
        # Attribution is the append-only event's customer, independent of later alias decisions.
        events = CustomerEvent.objects.filter(
            customer_id__in=family, event_type__in=EVENT_LABELS, occurred_on__lte=today,
        )
        breakdown = {
            row["event_type"]: row
            for row in events.values("event_type").annotate(total=Count("pk"), latest=Max("occurred_on"))
        }
        monthly = {
            row["month"]: {"event_count": row["total"], "order_count": row["orders"]}
            for row in events.filter(occurred_on__gte=customer_activity_months(today)[0])
            .annotate(month=TruncMonth("occurred_on")).values("month")
            .annotate(total=Count("pk"), orders=Count("pk", filter=Q(event_type=CustomerEvent.Kind.ORDER)))
        }
        history, reminders = _history_rows(events, customer_id, context)
        event_page = Paginator(history, PAGE_SIZE).get_page(pages["events"])
        for event in event_page.object_list:
            event["label"] = _history_label(event, reminders)
        last_order = breakdown.get(CustomerEvent.Kind.ORDER, {}).get("latest")
        tab_query = context["return_query"]
        if caps["owner_tools"]:
            # Overview shows the latest records regardless of the analysis cursor.
            recent = (event_page.object_list if event_page.number == 1
                      else event_page.paginator.object_list)[:5]
            context["recent_documents"] = [
                {**event, "label": _history_label(event, reminders)} for event in recent
            ]
            context["recent_analysis_url"] = "?" + (tab_query + "&" if tab_query else "") + "tab=analysis"
        if pages["events"] != 1:
            tab_query += ("&" if tab_query else "") + urlencode({"events": pages["events"]})
        context.update({
            "tab": "analysis" if backtest is not None else request.GET.get("tab") or "overview",
            "editing": request.GET.get("edit") == "1", "has_events": bool(breakdown),
            "last_event": max((row["latest"] for row in breakdown.values()), default=None),
            "silence_days": (today - last_order).days if last_order else None,
            "tab_urls": {name: "?" + (tab_query + "&" if tab_query else "") + "tab=" + name
                         for name in ("overview", "profile", "analysis")},
        })
        actions = []
        context["followup_query"] = "&".join(filter(None, [
            return_query, urlencode({"events": pages["events"]}) if pages["events"] != 1 else "",
            urlencode({"tab": request.GET["tab"]}) if request.GET.get("tab") else "",
        ]))
        context.update({
            "event_page": event_page,
            "events": event_page.object_list,
            "last_order": breakdown.get(CustomerEvent.Kind.ORDER, {}).get("latest"),
            **customer_event_chart_context(
                {kind: row["total"] for kind, row in breakdown.items()},
                customer_monthly_activity(monthly, today), EVENT_LABELS,
            ),
            "actions": actions,
            "evaluation_today": today.isoformat(),
            "predictions": [],
            "backtest": backtest,
            "backtest_fields": backtest_fields or {
                "start": (today - timedelta(days=180)).isoformat(), "end": today.isoformat(), "step_days": 30,
            },
        })
    if caps["owner_tools"]:
        from .customer_evidence import owner_customer_profile_context
        from .customer_followups import owner_customer_followup_context
        context.update(owner_customer_profile_context(request.user, customer_id))
        context.update(owner_customer_followup_context(request.user, customer_id))
        # Another customer may open first, before the redirect has returned.
        receipt = request.session.get("customer_followup_receipt")
        if request.method == "GET" and receipt and receipt[:2] == [str(request.user.pk), str(customer_id)]:
            del request.session["customer_followup_receipt"]
            messages.success(request, receipt[2])
        if caps["customer_insights"]:
            context.update(profile_context(request.user, customer_id, context, family))
            context.update(profile_ui or {})
            context["action_open_count"] = (0 if context["followup_paused"] else
                sum(a.status in ("suggested", "accepted") for a in context["actions"]))
            profile = context["crm_profile"]
            if profile and profile.details.get("display_name"):
                customer["shared_name"] = customer["display_name"]
                customer["display_name"] = profile.details["display_name"]
    return render(request, "workbench/enterprise_customer_detail.html", context)
