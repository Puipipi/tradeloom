from __future__ import annotations

import secrets
from datetime import date, timedelta
from urllib.parse import urlencode

from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Q, Subquery
from django.http import Http404, QueryDict
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from workbench.business_urls import public_url
from workbench.models import (
    Customer,
    CustomerAction,
    CustomerAlias,
    CustomerContact,
    CustomerEvent,
    CustomerMerge,
    CustomerPrediction,
    CustomerProfile,
    IntakeCandidate,
)
from workbench.views import _page_context

from .profile import (
    DuplicateCustomer,
    GRADE_VALUES,
    PROFILE_FORM_DEFAULTS,
    STATUS_VALUES,
    CustomerDeleteBlocked,
    add_contact,
    add_follow_up,
    clean_profile,
    create_customer,
    delete_contact,
    delete_customer,
    rename_customer,
    save_profile,
    set_primary_contact,
    set_status,
    tags_text,
    update_contact,
)
from .service import (
    CustomerError,
    analyze_customer,
    customer_family_ids,
    resolve_customer,
)


EVENT_LABELS = {
    CustomerEvent.Kind.INQUIRY: "询盘",
    CustomerEvent.Kind.QUOTATION: "报价",
    CustomerEvent.Kind.ORDER: "下单",
    CustomerEvent.Kind.ISSUE: "异常",
    CustomerEvent.Kind.REPLY: "回复",
}
PREDICTION_LABELS = {
    CustomerPrediction.Result.INSUFFICIENT_DATA: "数据不足",
    CustomerPrediction.Result.NOT_RECOMMENDED: "暂不建议",
    CustomerPrediction.Result.RECOMMENDED: "建议跟进",
}
OUTCOME_LABELS = {
    CustomerPrediction.Outcome.PENDING: "等待观察",
    CustomerPrediction.Outcome.ORDER_PLACED: "观察期内下单",
    CustomerPrediction.Outcome.NO_ORDER: "观察期内未下单",
}
ACTION_LABELS = {
    CustomerAction.Status.SUGGESTED: "待处理",
    CustomerAction.Status.ACCEPTED: "已采纳",
    CustomerAction.Status.COMPLETED: "已完成",
    CustomerAction.Status.DISMISSED: "已放弃",
}
GRADE_LABELS = dict(CustomerProfile.Grade.choices)
STATUS_LABELS = dict(CustomerProfile.Status.choices)
CONTACT_ERRORS = {
    "contact_name_required": "联系人姓名必填。",
    "contact_name_too_long": "联系人姓名最多 120 个字符。",
    "contact_title_too_long": "联系人职位最多 120 个字符。",
    "contact_email_too_long": "联系人邮箱最多 254 个字符。",
    "contact_phone_too_long": "联系人电话最多 64 个字符。",
    "contact_notes_too_long": "联系人备注最多 300 个字符。",
    "contact_email_invalid": "联系人邮箱格式不正确。",
    "contact_phone_invalid": "联系人电话只能包含数字、空格与 + - ( ) .。",
    "contact_not_found": "联系人不存在或已删除。",
    "contact_primary_required": "客户至少要保留一位主联系人。要换人，请给另一位联系人点「设为主联系人」。",
}
DELETE_ERRORS = {
    "has_events": "该客户已有入账事件，不能删除。要停用的话，把状态改成「沉默」或「黑名单」。",
    "merged": "该客户参与过客户合并，合并记录需要保留，不能删除。",
    "alias_reassigned": "该客户名下的别名发生过改派，别名历史需要保留，不能删除。",
    "alias_target": "这个 ID 指向的是别名归属客户，请在该客户页面操作。",
}
FOLLOWUP_ERRORS = {
    "followup_summary_required": "跟进内容必填，写一句结论即可。",
    "followup_summary_too_long": "跟进内容最多 2000 个字符，请精简后再保存。",
    "followup_date_invalid": "沟通日期格式不正确。",
    "followup_date_future": "沟通日期不能晚于今天；还没发生的事请填「下次跟进」。",
    "followup_next_date_invalid": "下次跟进日期格式不正确。",
    "followup_resolves_invalid": "要关闭的建议不存在或已处理，请刷新页面后重试。",
}
STATUS_ERRORS = {
    "invalid_status": "客户状态无效。",
}

# 沉默天数分级：30 天提醒，60 天视为需要主动唤回。
SILENCE_WARNING_DAYS = 30
SILENCE_CRITICAL_DAYS = 60

# 跟进记录默认只列最近 10 条，展开后最多一次取 200 条（单客户实际不会更多）。
RECENT_FOLLOW_UP_COUNT = 10
FOLLOW_UP_EXPANDED_LIMIT = 200

# 事件与推测同样默认截断，展开后一次取到上限，避免长页面上无从翻查更早记录。
RECENT_EVENT_COUNT = 50
EVENT_EXPANDED_LIMIT = 500
RECENT_PREDICTION_COUNT = 30
PREDICTION_EXPANDED_LIMIT = 200

# 概览建议总条数上限：先放完全部未处理，剩下的名额才给最近已处理，
# 否则 [:30] 会先把最旧的未处理建议截掉，页面上再也看不到。
RECENT_ACTION_COUNT = 30

# 一次性参数（成功提示、错误码、草稿令牌）与行内编辑状态只在落地那一次有意义。
# 标签、展开、收起链接一律不携带，避免错误提示跟着人跨屏走、编辑器被反复唤起。
TRANSIENT_QUERY_KEYS = frozenset(
    {
        "created",
        "saved",
        "contact_saved",
        "status_saved",
        "followup_saved",
        "delete_error",
        "contact_error",
        "status_error",
        "followup_error",
        "draft",
        "edit_contact",
    }
)

# 表单提交后仍要保留的展示状态：展开、收起与评估基准日。
CARRY_QUERY_KEYS = ("followups", "events", "predictions", "as_of")

# 校验失败时把填过的内容暂存 5 分钟，重定向后回填，避免用户重写一遍。
CUSTOMER_DRAFT_TTL = 300
CUSTOMER_DRAFT_PREFIX = "workbench:customer-draft:"


def _stash_customer_draft(payload: dict) -> str:
    token = secrets.token_hex(16)
    cache.set(CUSTOMER_DRAFT_PREFIX + token, payload, CUSTOMER_DRAFT_TTL)
    return token


def _take_customer_draft(token: str) -> dict:
    if not token:
        return {}
    value = cache.get(CUSTOMER_DRAFT_PREFIX + token)
    return value if isinstance(value, dict) else {}


def _carried_params(request) -> dict:
    """把上一步的展开状态与基准日带过重定向，切状态/记跟进后不跳回全收起。"""
    raw = request.POST.get("next")
    if not isinstance(raw, str) or not raw:
        return {}
    parsed = QueryDict(raw)
    return {
        key: parsed.get(key)
        for key in CARRY_QUERY_KEYS
        if parsed.get(key)
    }

CUSTOMER_PAGE_SIZE = 25
GRADE_FILTER_CHOICES = [("", "全部等级"), *CustomerProfile.Grade.choices]
STATUS_FILTER_CHOICES = [("", "全部状态"), *CustomerProfile.Status.choices]


def _event_source_summary(event: CustomerEvent) -> str:
    refs = event.source_refs if isinstance(event.source_refs, dict) else {}
    provenance = refs.get("provenance") if isinstance(refs.get("provenance"), dict) else {}
    locators = provenance.get("party_text")
    locator = locators[0] if isinstance(locators, list) and locators else {}
    sheet = locator.get("sheet_index") if isinstance(locator, dict) else None
    coordinate = locator.get("coordinate") if isinstance(locator, dict) else None
    snapshot_id = refs.get("snapshot_id", "")
    location = f"工作表 {sheet} · {coordinate}" if sheet and coordinate else "来源位置待补"
    return f"{location} · 快照 {str(snapshot_id)[:8]}"


def _candidate_value(candidate: IntakeCandidate, field: str) -> str:
    fields = candidate.typed_payload.get("fields") if isinstance(candidate.typed_payload, dict) else {}
    values = fields.get(field) if isinstance(fields, dict) else None
    if not isinstance(values, list):
        return ""
    for item in values:
        if isinstance(item, dict) and item.get("state") == "present" and isinstance(item.get("value"), str):
            return item["value"].strip()
    return ""


def _commercial_candidates() -> list[IntakeCandidate]:
    rows = []
    candidates = IntakeCandidate.objects.filter(candidate_type="commercial_source").order_by(
        "-created_at", "-id"
    )[:50]
    for candidate in candidates:
        party_text = _candidate_value(candidate, "party_text")
        if not party_text:
            continue
        candidate.party_text = party_text
        candidate.document_reference = _candidate_value(candidate, "document_reference") or "无单据号"
        candidate.event_count = candidate.customer_events.count()
        rows.append(candidate)
        if len(rows) >= 20:
            break
    return rows


def _family_last_order():
    """客户族最近下单日（自身 + 直接合并来源），用于列表排序。"""
    family = Customer.objects.filter(
        Q(pk=OuterRef("pk")) | Q(merged_into_id=OuterRef("pk"))
    ).values("pk")
    return Subquery(
        CustomerEvent.objects.filter(
            customer_id__in=Subquery(family),
            event_type=CustomerEvent.Kind.ORDER,
        )
        .order_by("-occurred_on", "-created_at")
        .values("occurred_on")[:1]
    )


def _family_last_follow_up():
    """客户族最近一次人工跟进日（自身 + 直接合并来源），口径与详情页「最后跟进」一致。"""
    family = Customer.objects.filter(
        Q(pk=OuterRef("pk")) | Q(merged_into_id=OuterRef("pk"))
    ).values("pk")
    return Subquery(
        CustomerAction.objects.filter(
            customer_id__in=Subquery(family),
            origin=CustomerAction.Origin.LOGGED,
        )
        .order_by("-happened_on", "-created_at")
        .values("happened_on")[:1]
    )


def _decorate_rows(customers: list[Customer]) -> None:
    """一次批量补齐客户族统计，替换原先每行三次聚合查询。"""
    if not customers:
        return
    canonical = {row.pk: row.pk for row in customers}
    frontier = list(canonical)
    while frontier:
        merges = CustomerMerge.objects.filter(
            target_customer_id__in=frontier
        ).values_list("source_customer_id", "target_customer_id")
        frontier = []
        for source_id, target_id in merges:
            root = canonical.get(target_id)
            if root is None:
                continue
            canonical[source_id] = root
            frontier.append(source_id)

    family: dict[str, list[str]] = {}
    for customer_id, root in canonical.items():
        family.setdefault(root, []).append(customer_id)
    all_ids = [customer_id for ids in family.values() for customer_id in ids]

    event_rows = CustomerEvent.objects.filter(customer_id__in=all_ids).values("customer_id").annotate(
        total=Count("id"),
        last_order=Max("occurred_on", filter=Q(event_type=CustomerEvent.Kind.ORDER)),
    )
    action_rows = (
        CustomerAction.objects.filter(
            customer_id__in=all_ids,
            origin="rule",
            status__in=["suggested", "accepted"],
        )
        .values("customer_id")
        .annotate(total=Count("id"))
    )

    totals = {root: {"events": 0, "actions": 0, "last_order": None} for root in family}
    for row in event_rows:
        bucket = totals[canonical[row["customer_id"]]]
        bucket["events"] += row["total"]
        last_order = row["last_order"]
        if last_order and (bucket["last_order"] is None or last_order > bucket["last_order"]):
            bucket["last_order"] = last_order
    for row in action_rows:
        totals[canonical[row["customer_id"]]]["actions"] += row["total"]

    for row in customers:
        bucket = totals.get(row.pk)
        if bucket is None:
            continue
        row.event_count = bucket["events"]
        row.open_action_count = bucket["actions"]
        row.last_order_on = bucket["last_order"]


def _query_with(request, **changes) -> str:
    params = request.GET.copy()
    for key in TRANSIENT_QUERY_KEYS:
        params.pop(key, None)
    for key, value in changes.items():
        if value is None or value == "":
            params.pop(key, None)
        else:
            params[key] = value
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else "?"


def _detail_url(customer: Customer, **params) -> str:
    target = public_url(f"/customers/{customer.pk}")
    return f"{target}?{urlencode(params)}" if params else target


def _profile_form(profile: CustomerProfile | None) -> dict:
    form = dict(PROFILE_FORM_DEFAULTS)
    if profile is None:
        return form
    for field in PROFILE_FORM_DEFAULTS:
        form[field] = tags_text(profile.tags) if field == "tags" else getattr(profile, field, "") or ""
    return form


@ensure_csrf_cookie
def customer_list(request):
    queryset = (
        Customer.objects.filter(merged_into__isnull=True)
        .select_related("profile")
        .annotate(
            family_last_order=_family_last_order(),
            family_last_follow_up=_family_last_follow_up(),
        )
    )

    query = request.GET.get("q", "").strip()
    grade = request.GET.get("grade", "").strip()
    status = request.GET.get("status", "").strip()

    if query:
        queryset = queryset.filter(
            Q(display_name__icontains=query)
            | Q(aliases__raw_text__icontains=query)
            | Q(profile__name_en__icontains=query)
            | Q(profile__main_email__icontains=query)
            | Q(profile__main_phone__icontains=query)
            | Q(profile__website__icontains=query)
        ).distinct()
    if grade in GRADE_VALUES:
        queryset = queryset.filter(profile__grade=grade)
    else:
        grade = ""
    if status in STATUS_VALUES:
        queryset = queryset.filter(profile__status=status)
    else:
        status = ""

    sort = request.GET.get("sort", "name")
    if sort == "-created":
        queryset = queryset.order_by("-created_at", "-id")
    elif sort == "-last_order":
        queryset = queryset.order_by(F("family_last_order").desc(nulls_last=True), "display_name")
    elif sort == "-last_follow":
        queryset = queryset.order_by(
            F("family_last_follow_up").desc(nulls_last=True), "display_name"
        )
    else:
        sort = "name"
        queryset = queryset.order_by("display_name", "id")

    paginator = Paginator(queryset, CUSTOMER_PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    customers = list(page.object_list)
    _decorate_rows(customers)

    pending_aliases = CustomerAlias.objects.filter(
        decision=CustomerAlias.Decision.SUGGESTED
    ).select_related("source_candidate").order_by("created_at", "id")[:50]

    page_urls = {
        "prev": _query_with(request, page=page.previous_page_number()) if page.has_previous() else "",
        "next": _query_with(request, page=page.next_page_number()) if page.has_next() else "",
    }
    sort_links = {
        "name": _query_with(request, sort="name", page=None),
        "created": _query_with(request, sort="-created", page=None),
        "last_order": _query_with(request, sort="-last_order", page=None),
        "last_follow": _query_with(request, sort="-last_follow", page=None),
    }

    return render(
        request,
        "workbench/customers.html",
        _page_context(
            "customers",
            customers=customers,
            page_obj=page,
            page_urls=page_urls,
            sort=sort,
            sort_links=sort_links,
            total=paginator.count,
            just_deleted=request.GET.get("deleted") == "1",
            pending_aliases=pending_aliases,
            pending_alias_total=CustomerAlias.objects.filter(
                decision=CustomerAlias.Decision.SUGGESTED
            ).count(),
            commercial_candidates=_commercial_candidates(),
            customer_options=Customer.objects.filter(merged_into__isnull=True),
            filters={"q": query, "grade": grade, "status": status},
            grade_choices=GRADE_FILTER_CHOICES,
            status_choices=STATUS_FILTER_CHOICES,
            customer_total=Customer.objects.filter(merged_into__isnull=True).count(),
            open_action_total=CustomerAction.objects.filter(
                origin="rule", status__in=["suggested", "accepted"]
            ).count(),
            event_type_choices=CustomerEvent.Kind.choices,
            event_labels=EVENT_LABELS,
            today=timezone.localdate().isoformat(),
        ),
    )


@ensure_csrf_cookie
def customer_create(request):
    form = dict(PROFILE_FORM_DEFAULTS, display_name="")
    errors: dict[str, str] = {}
    duplicate = None
    status_code = 200

    if request.method == "POST":
        display_name = (request.POST.get("display_name") or "").strip()
        values, errors = clean_profile(request.POST)
        form = {**values, "display_name": display_name, "tags": tags_text(values["tags"])}
        if not display_name:
            errors["display_name"] = "请填写客户名称"
        elif len(display_name) > 200:
            errors["display_name"] = "客户名称最多 200 个字符"
        if not errors:
            try:
                customer = create_customer(display_name, values)
            except DuplicateCustomer as exc:
                duplicate = exc.customer
                errors["general"] = f"已存在同名客户「{exc.customer.display_name}」，请直接编辑该客户档案。"
            except CustomerError:
                errors["general"] = "客户名称无法建档，请检查是否包含异常字符。"
            else:
                return redirect(_detail_url(customer, created=1))
        status_code = 400

    return render(
        request,
        "workbench/customer_form.html",
        _page_context(
            "customers",
            mode="create",
            form=form,
            name_value=form.get("display_name", ""),
            errors=errors,
            duplicate=duplicate,
            grade_choices=CustomerProfile.Grade.choices,
            status_choices=CustomerProfile.Status.choices,
        ),
        status=status_code,
    )


@ensure_csrf_cookie
def customer_edit(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    if customer.pk != customer_id:
        return redirect(_detail_url(customer))

    profile = CustomerProfile.objects.filter(customer=customer).first()
    form = _profile_form(profile)
    errors: dict[str, str] = {}
    status_code = 200
    name_value = customer.display_name
    # 从哪一屏进来，取消/返回就回哪一屏；默认回概览。
    from_tab = request.GET.get("from", "")
    back_tab = from_tab if from_tab in {"overview", "profile", "analysis"} else "overview"

    if request.method == "POST":
        values, errors = clean_profile(request.POST)
        form = {**values, "tags": tags_text(values["tags"])}
        display_name = request.POST.get("display_name")
        display_name = display_name.strip() if isinstance(display_name, str) else ""
        if display_name:
            name_value = display_name
        if not display_name:
            errors["display_name"] = "请填写客户名称"
        elif len(display_name) > 200:
            errors["display_name"] = "客户名称最多 200 个字符"
        if not errors:
            try:
                with transaction.atomic():
                    rename_customer(customer, display_name)
                    save_profile(customer, values)
            except DuplicateCustomer as exc:
                errors["display_name"] = (
                    f"已存在同名客户「{exc.customer.display_name}」，请改用其他名称。"
                )
            except CustomerError:
                errors["display_name"] = "客户名称无法使用，请检查是否包含异常字符。"
            else:
                return redirect(_detail_url(customer, saved=1, tab="profile"))
        status_code = 400

    return render(
        request,
        "workbench/customer_form.html",
        _page_context(
            "customers",
            mode="edit",
            customer=customer,
            form=form,
            name_value=name_value,
            back_tab=back_tab,
            errors=errors,
            duplicate=None,
            grade_choices=CustomerProfile.Grade.choices,
            status_choices=CustomerProfile.Status.choices,
        ),
        status=status_code,
    )


@require_POST
def contact_add(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    try:
        add_contact(customer, request.POST)
    except CustomerError as exc:
        token = _stash_customer_draft(
            {
                "contact": {
                    "name": request.POST.get("name", ""),
                    "title": request.POST.get("title", ""),
                    "email": request.POST.get("email", ""),
                    "phone": request.POST.get("phone", ""),
                    "notes": request.POST.get("notes", ""),
                    "is_primary": request.POST.get("is_primary") == "1",
                }
            }
        )
        return redirect(
            _detail_url(customer, contact_error=exc.code, draft=token, tab="profile")
            + "#contacts"
        )
    return redirect(_detail_url(customer, contact_saved=1, tab="profile"))


@require_POST
def contact_delete(request, customer_id: str, contact_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    delete_contact(customer, contact_id)
    return redirect(_detail_url(customer, contact_saved=1, tab="profile"))


@require_POST
def contact_primary(request, customer_id: str, contact_id: str):
    try:
        customer = resolve_customer(customer_id)
        set_primary_contact(customer, contact_id)
    except CustomerError as exc:
        return redirect(_detail_url(customer, contact_error=exc.code, tab="profile"))
    return redirect(_detail_url(customer, contact_saved=1, tab="profile"))


@require_POST
def contact_edit(request, customer_id: str, contact_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    try:
        update_contact(customer, contact_id, request.POST)
    except CustomerError as exc:
        token = _stash_customer_draft(
            {
                "contact_edit": {
                    "name": request.POST.get("name", ""),
                    "title": request.POST.get("title", ""),
                    "email": request.POST.get("email", ""),
                    "phone": request.POST.get("phone", ""),
                    "notes": request.POST.get("notes", ""),
                    "is_primary": request.POST.get("is_primary") == "1",
                }
            }
        )
        return redirect(
            _detail_url(
                customer,
                contact_error=exc.code,
                edit_contact=contact_id,
                draft=token,
                tab="profile",
            )
            + "#contacts"
        )
    return redirect(_detail_url(customer, contact_saved=1, tab="profile"))


@require_POST
def customer_status(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    try:
        set_status(customer, (request.POST.get("status") or "").strip())
    except CustomerError as exc:
        return redirect(
            _detail_url(
                customer,
                status_error=exc.code,
                tab="overview",
                **_carried_params(request),
            )
        )
    return redirect(
        _detail_url(
            customer,
            status_saved=1,
            tab="overview",
            **_carried_params(request),
        )
    )


@require_POST
def followup_add(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    try:
        add_follow_up(customer, request.POST)
    except CustomerError as exc:
        token = _stash_customer_draft(
            {
                "follow_up": {
                    "happened_on": request.POST.get("happened_on", ""),
                    "channel": request.POST.get("channel", ""),
                    "summary": request.POST.get("summary", ""),
                    "next_follow_up_on": request.POST.get("next_follow_up_on", ""),
                    "resolves_action": request.POST.get("resolves_action", ""),
                }
            }
        )
        return redirect(
            _detail_url(
                customer,
                followup_error=exc.code,
                draft=token,
                tab="overview",
                **_carried_params(request),
            )
            + "#followups"
        )
    return redirect(
        _detail_url(
            customer,
            followup_saved=1,
            tab="overview",
            **_carried_params(request),
        )
    )


@require_POST
def customer_delete(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    if customer.pk != customer_id:
        return redirect(_detail_url(customer, delete_error="alias_target", tab="profile"))
    try:
        delete_customer(customer)
    except CustomerDeleteBlocked as exc:
        return redirect(_detail_url(customer, delete_error=exc.code, tab="profile"))
    return redirect(f"{public_url('/customers')}?deleted=1")


@ensure_csrf_cookie
def customer_detail(request, customer_id: str):
    try:
        customer = resolve_customer(customer_id)
    except CustomerError as exc:
        raise Http404("客户不存在") from exc
    if customer.pk != customer_id:
        query = request.GET.urlencode()
        target = public_url(f"/customers/{customer.pk}")
        return redirect(f"{target}?{query}" if query else target)
    family_ids = customer_family_ids(customer)
    date_error = ""
    raw_as_of = request.GET.get("as_of", "")
    if raw_as_of:
        try:
            as_of = date.fromisoformat(raw_as_of)
        except ValueError:
            as_of = timezone.localdate()
            date_error = "评估日期无效，已改用今天。"
    else:
        as_of = timezone.localdate()
    analysis = analyze_customer(customer_id, as_of)
    max_monthly = max((row["event_count"] for row in analysis["monthly_activity"]), default=0)
    for row in analysis["monthly_activity"]:
        row["bar_height"] = round(row["event_count"] * 100 / max_monthly) if max_monthly else 0
    event_breakdown = [
        {"key": kind, "label": EVENT_LABELS[kind], "count": analysis["event_counts"][kind]}
        for kind in CustomerEvent.Kind.values
    ]
    show_all_events = request.GET.get("events") == "all"
    event_query = CustomerEvent.objects.filter(customer_id__in=family_ids)
    event_total = event_query.count()
    events = list(event_query.select_related("source_candidate").order_by(
        "-occurred_on", "-created_at", "-id"
    )[: (EVENT_EXPANDED_LIMIT if show_all_events else RECENT_EVENT_COUNT)])
    for event in events:
        event.type_label = EVENT_LABELS[event.event_type]
        event.source_summary = _event_source_summary(event)
        event.document_reference = _candidate_value(event.source_candidate, "document_reference")
    show_all_predictions = request.GET.get("predictions") == "all"
    prediction_query = CustomerPrediction.objects.filter(customer_id__in=family_ids)
    prediction_total = prediction_query.count()
    predictions = list(prediction_query.order_by(
        "-predicted_on", "-created_at", "id"
    )[: (PREDICTION_EXPANDED_LIMIT if show_all_predictions else RECENT_PREDICTION_COUNT)])
    for prediction in predictions:
        prediction.result_label = PREDICTION_LABELS[prediction.result]
        prediction.outcome_label = OUTCOME_LABELS[prediction.outcome]
    action_query = CustomerAction.objects.filter(
        customer_id__in=family_ids,
        origin=CustomerAction.Origin.RULE,
    ).select_related("prediction")
    open_statuses = [
        CustomerAction.Status.SUGGESTED,
        CustomerAction.Status.ACCEPTED,
    ]
    # 未处理的按到期日先到先看；已处理的只在还有名额时补最近几条。
    # 先截断再排序会把最旧的未处理建议挤掉，所以拆成两次查询。
    open_action_list = list(
        action_query.filter(status__in=open_statuses).order_by(
            F("due_on").asc(nulls_last=True), "-created_at", "id"
        )[:RECENT_ACTION_COUNT]
    )
    actions = open_action_list + list(
        action_query.exclude(status__in=open_statuses).order_by("-created_at", "id")[
            : max(0, RECENT_ACTION_COUNT - len(open_action_list))
        ]
    )
    action_open_count = action_query.filter(status__in=open_statuses).count()
    action_open_hidden = max(0, action_open_count - len(open_action_list))
    for action in actions:
        action.status_label = ACTION_LABELS[action.status]
        action.can_accept = action.status == CustomerAction.Status.SUGGESTED
        action.can_complete = action.status == CustomerAction.Status.ACCEPTED
        action.can_dismiss = action.status in {
            CustomerAction.Status.SUGGESTED,
            CustomerAction.Status.ACCEPTED,
        }

    profile = CustomerProfile.objects.filter(customer=customer).first()
    contacts = list(CustomerContact.objects.filter(customer=customer))
    follow_up_query = CustomerAction.objects.filter(
        customer_id__in=family_ids,
        origin=CustomerAction.Origin.LOGGED,
    )
    follow_up_total = follow_up_query.count()
    show_all_followups = request.GET.get("followups") == "all"
    follow_ups = list(
        follow_up_query.order_by("-happened_on", "-created_at", "-id")[
            : (FOLLOW_UP_EXPANDED_LIMIT if show_all_followups else RECENT_FOLLOW_UP_COUNT)
        ]
    )
    channel_labels = dict(CustomerAction.Channel.choices)
    for follow_up in follow_ups:
        follow_up.channel_label = channel_labels.get(follow_up.channel, follow_up.channel)
    # 下次跟进取「最近到期」的一条，而不是最近记录里碰巧写了日期的那条。
    today = timezone.localdate()
    next_follow_up = (
        CustomerAction.objects.filter(
            customer_id__in=family_ids,
            due_on__gte=today,
            status__in=[CustomerAction.Status.SUGGESTED, CustomerAction.Status.ACCEPTED],
        )
        .order_by("due_on", "id")
        .first()
    )
    open_actions = open_action_list[:20]
    contact_error = CONTACT_ERRORS.get(request.GET.get("contact_error", ""), "")
    delete_error = DELETE_ERRORS.get(request.GET.get("delete_error", ""), "")
    followup_error = FOLLOWUP_ERRORS.get(request.GET.get("followup_error", ""), "")
    status_error = STATUS_ERRORS.get(request.GET.get("status_error", ""), "")
    edit_contact_id = request.GET.get("edit_contact", "")
    has_events = analysis["activity"]["event_count"] > 0
    # analyze_customer 返回的是 Decimal 的文本形式（如 "90"），比较前必须先转成数值，
    # 否则字符串与整数比较会抛 TypeError，导致有订单的客户详情页 500。
    silence_days = analysis["activity"].get("silence_days")
    silence_level = ""
    try:
        silence_value = int(float(silence_days)) if silence_days is not None else None
    except (TypeError, ValueError):
        silence_value = None
    if silence_value is not None:
        if silence_value >= SILENCE_CRITICAL_DAYS:
            silence_level = "critical"
        elif silence_value >= SILENCE_WARNING_DAYS:
            silence_level = "warning"

    # 详情页按标签分区：概览（当期状态与跟进）、档案（主数据与联系人）、分析（追溯与回测）。
    # 用查询参数切换而不是前端脚本隐藏，刷新、收藏、返回都能落在同一屏。
    tab = request.GET.get("tab") or "overview"
    if tab not in {"overview", "profile", "analysis"}:
        tab = "overview"
    if tab == "analysis" and not has_events:
        tab = "overview"
    tab_urls = {
        "overview": _query_with(request, tab="overview"),
        "profile": _query_with(request, tab="profile"),
        "analysis": _query_with(request, tab="analysis"),
    }
    # 校验失败后回填的表单草稿（令牌放在一次性参数里，读完即用，不写库）。
    draft = _take_customer_draft(request.GET.get("draft", ""))
    follow_up_draft = draft.get("follow_up") or {}
    contact_draft = draft.get("contact") or {}
    contact_edit_draft = draft.get("contact_edit") or {}
    # 展开已达单次上限时不再给「查看全部」链接（点它还是同一屏），改成说明。
    follow_up_capped = show_all_followups and follow_up_total > len(follow_ups)
    event_capped = show_all_events and event_total > len(events)
    prediction_capped = show_all_predictions and prediction_total > len(predictions)
    # 已处理条目被名额挤掉时给出总数，避免以为处理记录消失了。
    action_processed_total = action_query.exclude(status__in=open_statuses).count()
    action_processed_hidden = max(
        0, action_processed_total - (len(actions) - len(open_action_list))
    )
    # 没有任何提示时不要留一个空的提示堆，否则页面级栅格会多出一段间距。
    flash_visible = any(
        (
            request.GET.get("created") == "1",
            request.GET.get("saved") == "1",
            request.GET.get("contact_saved") == "1",
            request.GET.get("status_saved") == "1",
            request.GET.get("followup_saved") == "1",
            delete_error,
            contact_error,
            status_error,
            followup_error,
        )
    )

    # 三处长列表共用同一套「展开 / 收起」链接，保留 as_of 等既有参数。
    followup_urls = {
        "more": _query_with(request, followups="all"),
        "less": _query_with(request, followups=None),
    }
    event_urls = {
        "more": _query_with(request, events="all"),
        "less": _query_with(request, events=None),
    }
    prediction_urls = {
        "more": _query_with(request, predictions="all"),
        "less": _query_with(request, predictions=None),
    }

    return render(
        request,
        "workbench/customer_detail.html",
        _page_context(
            "customers",
            customer=customer,
            profile=profile,
            contacts=contacts,
            contact_error=contact_error,
            delete_error=delete_error,
            has_events=has_events,
            just_created=request.GET.get("created") == "1",
            just_saved=request.GET.get("saved") == "1",
            contact_saved=request.GET.get("contact_saved") == "1",
            follow_ups=follow_ups,
            follow_up_total=follow_up_total,
            recent_follow_up_count=RECENT_FOLLOW_UP_COUNT,
            show_all_followups=show_all_followups,
            followup_urls=followup_urls,
            event_total=event_total,
            recent_event_count=RECENT_EVENT_COUNT,
            show_all_events=show_all_events,
            event_urls=event_urls,
            prediction_total=prediction_total,
            recent_prediction_count=RECENT_PREDICTION_COUNT,
            show_all_predictions=show_all_predictions,
            prediction_urls=prediction_urls,
            next_follow_up=next_follow_up,
            open_actions=open_actions,
            followup_error=followup_error,
            followup_saved=request.GET.get("followup_saved") == "1",
            status_error=status_error,
            status_saved=request.GET.get("status_saved") == "1",
            edit_contact_id=edit_contact_id,
            tab=tab,
            tab_urls=tab_urls,
            action_open_count=action_open_count,
            action_open_hidden=action_open_hidden,
            action_processed_hidden=action_processed_hidden,
            flash_visible=flash_visible,
            follow_up_draft=follow_up_draft,
            contact_draft=contact_draft,
            contact_edit_draft=contact_edit_draft,
            follow_up_capped=follow_up_capped,
            event_capped=event_capped,
            prediction_capped=prediction_capped,
            follow_up_expanded_limit=FOLLOW_UP_EXPANDED_LIMIT,
            event_expanded_limit=EVENT_EXPANDED_LIMIT,
            prediction_expanded_limit=PREDICTION_EXPANDED_LIMIT,
            return_query=request.GET.urlencode(),
            recent_action_count=RECENT_ACTION_COUNT,
            silence_level=silence_level,
            silence_warning_days=SILENCE_WARNING_DAYS,
            silence_critical_days=SILENCE_CRITICAL_DAYS,
            status_choices=CustomerProfile.Status.choices,
            followup_channels=CustomerAction.Channel.choices,
            today=timezone.localdate().isoformat(),
            grade_label=GRADE_LABELS.get(profile.grade, "") if profile else "",
            status_label=STATUS_LABELS.get(profile.status, "") if profile else "",
            analysis=analysis,
            event_breakdown=event_breakdown,
            events=events,
            recent_documents=events[:3],
            predictions=predictions,
            actions=actions,
            aliases=CustomerAlias.objects.filter(customer_id__in=family_ids),
            customer_options=Customer.objects.filter(merged_into__isnull=True).exclude(pk=customer.pk),
            merge_history=CustomerMerge.objects.filter(target_customer=customer),
            merged_sources=customer.merged_sources.all(),
            as_of=as_of.isoformat(),
            date_error=date_error,
            backtest_start=(as_of - timedelta(days=180)).isoformat(),
            outcome_labels=OUTCOME_LABELS,
        ),
    )
