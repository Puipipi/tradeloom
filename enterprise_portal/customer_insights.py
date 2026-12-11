"""Read-only directory and customer insight projections for the enterprise personal pane."""
import re
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, F, Max, Q
from django.db.models.expressions import RawSQL
from django.db.models.functions import TruncMonth
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from workbench.customers.service import (
    FOLLOWUP_RULE_ID, FOLLOWUP_RULE_VERSION, customer_activity_months,
    customer_event_chart_context, customer_monthly_activity,
)
from workbench.models import Customer, CustomerAction, CustomerAlias, CustomerEvent, CustomerMerge, CustomerPrediction

from .email_login import is_verified_enterprise_session
from .policy import capability_policy


PAGE_SIZE = 25
CUSTOMER_ID = re.compile(r"[a-f0-9]{32}")
EVENT_LABELS = {
    CustomerEvent.Kind.INQUIRY: "询盘",
    CustomerEvent.Kind.QUOTATION: "报价",
    CustomerEvent.Kind.ORDER: "订单",
    CustomerEvent.Kind.ISSUE: "问题",
    CustomerEvent.Kind.REPLY: "回复",
}
ACTION_LABELS = {
    CustomerAction.Status.SUGGESTED: "待处理",
    CustomerAction.Status.ACCEPTED: "已接受",
    CustomerAction.Status.COMPLETED: "已完成",
    CustomerAction.Status.DISMISSED: "已忽略",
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
NUMBER = r"[0-9]{1,12}(?:\.[0-9]{1,6})?"
FOLLOWUP_TEXT = re.compile(
    rf"建议跟进：已沉默 {NUMBER} 天，历史下单间隔中位数 {NUMBER} 天，覆盖 [0-9]{{1,12}} 笔订单。"
)


def _filters(params, *, timeline=False):
    names = {"q", "page", "events"} if timeline else {"q", "page"}
    if set(params) - names or any(len(params.getlist(name)) > 1 for name in params):
        raise ValueError
    query = params.get("q", "").strip()
    if len(query) > 200 or any(ord(char) < 32 for char in query):
        raise ValueError
    pages = {}
    for name in ("page", "events") if timeline else ("page",):
        value = params.get(name, "1")
        if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) < 1:
            raise ValueError
        pages[name] = int(value)
    return query, pages


def _query_string(query, page=1):
    return urlencode({key: value for key, value in (
        ("q", query), ("page", page if page != 1 else ""),
    ) if value})


def _projection_context(caps):
    return {
        "business_embed": True,
        "enterprise_business_pane": True,
        "caps": caps,
        "customer_title": "客户洞察" if caps["customer_insights"] else "客户名录",
    }


def _alias_matches(query):
    # Start from matching confirmed aliases and walk upward to each current customer.
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return RawSQL("""
        WITH RECURSIVE matching(id, merged_into_id) AS (
            SELECT customer.id, customer.merged_into_id
            FROM workbench_customer customer
            JOIN workbench_customeralias alias ON alias.customer_id = customer.id
            WHERE alias.decision = %s AND alias.raw_text ILIKE %s
            UNION
            SELECT parent.id, parent.merged_into_id
            FROM workbench_customer parent
            JOIN matching child ON parent.id = child.merged_into_id
        )
        SELECT id FROM matching WHERE merged_into_id IS NULL
    """, (CustomerAlias.Decision.CONFIRMED, pattern))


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
            ),
            actions AS (
                SELECT root_id, count(*) AS total
                FROM family JOIN workbench_customeraction action ON action.customer_id = family.customer_id
                JOIN workbench_customerprediction prediction
                  ON prediction.id = action.prediction_id AND prediction.customer_id = action.customer_id
                WHERE action.action_type = %s AND action.status = ANY(%s)
                  AND prediction.prediction_type = %s AND prediction.rule_id = %s AND prediction.rule_version = %s
                  AND prediction.result = %s AND prediction.predicted_on <= %s
                GROUP BY root_id
            )
            SELECT family.root_id, coalesce(events.total, 0), events.last_order, coalesce(actions.total, 0)
            FROM family LEFT JOIN events USING (root_id) LEFT JOIN actions USING (root_id)
            WHERE family.root_id = family.customer_id
        """, (
            customer_ids, CustomerEvent.Kind.ORDER, list(EVENT_LABELS), today,
            CustomerAction.Kind.FOLLOW_UP, [CustomerAction.Status.SUGGESTED, CustomerAction.Status.ACCEPTED],
            CustomerPrediction.Kind.SILENCE_FOLLOWUP, FOLLOWUP_RULE_ID, FOLLOWUP_RULE_VERSION,
            CustomerPrediction.Result.RECOMMENDED, today,
        ))
        return {root: (count, last_order, actions) for root, count, last_order, actions in cursor.fetchall()}


def followup_actions(customer_id):
    return CustomerAction.objects.filter(
        customer_id__in=_family_ids(customer_id),
        action_type=CustomerAction.Kind.FOLLOW_UP, status__in=ACTION_LABELS,
        prediction__customer_id=F("customer_id"),
        prediction__prediction_type=CustomerPrediction.Kind.SILENCE_FOLLOWUP,
        prediction__rule_id=FOLLOWUP_RULE_ID, prediction__rule_version=FOLLOWUP_RULE_VERSION,
        prediction__result=CustomerPrediction.Result.RECOMMENDED,
        prediction__predicted_on__lte=timezone.localdate(),
    )


def _history_days(value):
    text = str(value) if type(value) in (str, int, float) else ""
    return text if re.fullmatch(NUMBER, text) else None


def _prediction_history(family, today):
    rows = CustomerPrediction.objects.filter(
        customer_id__in=family,
        prediction_type=CustomerPrediction.Kind.SILENCE_FOLLOWUP,
        predicted_on__lte=today,
    ).order_by("-predicted_on", "-created_at", "id").values(
        "predicted_on", "result", "outcome", "rule_id", "rule_version", "input_snapshot",
    )[:30]
    for row in rows:
        snapshot = row["input_snapshot"]
        metrics = snapshot.get("metrics") if isinstance(snapshot, dict) else None
        silence = metrics.get("silence_days") if isinstance(metrics, dict) else None
        rule = snapshot.get("rule") if isinstance(snapshot, dict) else None
        yield {
            "predicted_on": row["predicted_on"],
            "result_label": PREDICTION_LABELS.get(row["result"], "—"),
            "outcome_label": OUTCOME_LABELS.get(row["outcome"], "—"),
            "silence_days": _history_days(silence.get("value")) if isinstance(silence, dict) else None,
            "threshold_days": _history_days(rule.get("threshold_days")) if isinstance(rule, dict) else None,
            "rule": f"{FOLLOWUP_RULE_ID} · {row['rule_version']}"
            if row["rule_id"] == FOLLOWUP_RULE_ID and re.fullmatch(r"v[1-9][0-9]{0,3}", row["rule_version"]) else "—",
        }


@never_cache
@require_GET
def directory(request):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["customer_data"]:
        raise PermissionDenied
    try:
        query, pages = _filters(request.GET)
    except ValueError:
        return JsonResponse({"detail": "客户筛选参数无效。"}, status=400)
    customers = Customer.objects.filter(merged_into__isnull=True).order_by("display_name", "id")
    if query:
        matching = Q(display_name__icontains=query)
        if caps["customer_alias_data"]:
            matching |= Q(pk__in=_alias_matches(query))
        customers = customers.filter(matching)
    page = Paginator(customers.values("id", "display_name", "created_at", "updated_at"), PAGE_SIZE).get_page(pages["page"])
    customers = list(page.object_list)
    summaries = _directory_summary([customer["id"] for customer in customers]) if caps["customer_insights"] else {}
    detail_query = _query_string(query, page.number)
    for customer in customers:
        if caps["customer_insights"]:
            customer["event_count"], customer["last_order"], customer["open_actions"] = summaries.get(
                customer["id"], (0, None, 0),
            )
        if caps["customer_alias_data"] and CUSTOMER_ID.fullmatch(customer["id"]):
            url = reverse("enterprise-workbench-customer-detail", args=[customer["id"]])
            customer["detail_url"] = url + ("?" + detail_query if detail_query else "")
    return render(request, "workbench/enterprise_customer_directory.html", {
        **_projection_context(caps),
        "customers": customers,
        "page": page,
        "query": query,
        "page_query": _query_string(query),
    })


@never_cache
@require_GET
def detail(request, customer_id):
    return render_detail(request, customer_id)


def render_detail(request, customer_id, *, backtest=None, backtest_fields=None):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["customer_alias_data"]:
        raise PermissionDenied
    if not CUSTOMER_ID.fullmatch(customer_id):
        raise Http404
    try:
        query, pages = _filters(request.GET, timeline=True)
    except ValueError:
        return JsonResponse({"detail": "客户筛选参数无效。"}, status=400)
    customer = get_object_or_404(
        Customer.objects.values("id", "display_name"), pk=customer_id, merged_into__isnull=True,
    )
    family = _family_ids(customer_id)
    confirmed_aliases = CustomerAlias.objects.filter(
        customer_id__in=family, decision=CustomerAlias.Decision.CONFIRMED,
    ).order_by("raw_text", "id")
    return_query = _query_string(query, pages["page"])
    directory_url = reverse("enterprise-workbench-customers")
    context = {
        **_projection_context(caps),
        "customer": customer,
        "aliases": confirmed_aliases.values_list("raw_text", flat=True),
        "directory_url": directory_url + ("?" + return_query if return_query else ""),
        "return_query": return_query,
    }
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
        event_page = Paginator(
            events.order_by("-occurred_on", "-created_at", "id").values("event_type", "occurred_on"),
            PAGE_SIZE,
        ).get_page(pages["events"])
        for event in event_page.object_list:
            event["label"] = EVENT_LABELS[event["event_type"]]
        actions = list(followup_actions(customer_id).order_by(
            "-prediction__predicted_on", "-created_at", "id",
        ).values("id", "suggestion", "status", "due_on")[:30])
        context["followup_query"] = urlencode({
            key: value for key, value in (("q", query), ("page", pages["page"]), ("events", pages["events"]))
            if value and value != 1
        })
        for action in actions:
            action["label"] = ACTION_LABELS[action["status"]]
            if not FOLLOWUP_TEXT.fullmatch(action["suggestion"]):
                action["suggestion"] = "建议跟进"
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
            "predictions": list(_prediction_history(family, today)),
            "backtest": backtest,
            "backtest_fields": backtest_fields or {
                "start": (today - timedelta(days=180)).isoformat(), "end": today.isoformat(), "step_days": 30,
            },
        })
    if caps["owner_tools"]:
        from .customer_evidence import owner_customer_evidence_context, owner_customer_profile_context
        context.update(owner_customer_evidence_context(request.user, customer_id))
        context.update(owner_customer_profile_context(request.user, customer_id))
    return render(request, "workbench/enterprise_customer_detail.html", context)
