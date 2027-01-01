"""Enterprise forms for individual customer candidates, aliases and follow-up decisions."""
import logging
import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import InvalidPage, Paginator
from django.db import connection, transaction
from django.db.models import Exists, F, OuterRef, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from workbench.customers.service import (
    CustomerError,
    decide_alias,
    merge_customers,
    reassign_alias,
    record_event_from_candidate,
    resolve_party_alias,
)
from workbench.models import Customer, CustomerAlias, CustomerMerge, CustomerPrediction, IntakeCandidate, WorkbookSnapshot

from .customer_insights import (
    CUSTOMER_ID, EVENT_LABELS, OUTCOME_LABELS, PREDICTION_LABELS, _family_ids, _filters, _projection_context, _query_string,
    _alias_matches, _detail_filters, _inquiry_navigation, detail, render_detail,
)
from .customer_evidence import (
    CustomerEvidenceError, _owned_inquiry_source, create_owner_customer_inquiry_followup, save_owner_customer_review,
    owner_inquiry_page, owner_inquiry_save_token, save_owner_customer_profile_evidence, save_owner_inquiry_assessment,
    transition_owner_customer_inquiry_followup,
)
from .owner_inquiry_analysis import InquiryAnalysisError, analyze_owner_inquiry_excerpt
from .customer_followups import (
    evaluate_owner_silence_followup, owner_followup_backtest, reassigned_followup_ids,
    reconcile_owner_followup_outcomes, transition_owner_followup_action,
)
from .email_login import is_verified_enterprise_session
from .policy import capability_policy
from .models import WorkbookCustomerCandidate, WorkbookImport
from .source_fields import formula_notice
from .workbook_customer_sources import PRIVATE, can_send, customer_eligibility, customer_party, source_url

audit = logging.getLogger("tradeloom.operations.audit")
CANDIDATES_ROUTE = "enterprise-workbench-customer-candidates"


def _current_candidates(owner_id):
    return IntakeCandidate.objects.filter(
        customer_eligibility(owner_id),
        schema_version=1, status=IntakeCandidate.Status.UNCONFIRMED,
        mapping_revision__schema_version=1, mapping_revision__snapshot__status="ready",
        source_sha256__regex=r"^[a-f0-9]{64}$",
        source_sha256=F("mapping_revision__source_sha256"),
        typed_payload__schema_version=1, typed_payload__candidate_type="commercial_source",
        typed_payload__fields__party_text__0__state="present",
        typed_payload__fields__party_text__0__type="text",
    ).filter(source_sha256=F("mapping_revision__snapshot__source__sha256"))


def _single_text(fields, name):
    values = fields.get(name) if isinstance(fields, dict) else None
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        return None
    item = values[0]
    if set(item) != {"state", "type", "value"} or item["state"] != "present" or item["type"] != "text":
        return None
    value = item["value"]
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or any(ord(char) < 32 for char in value):
        return None
    return value.strip()


def _party(candidate):
    return customer_party(candidate.typed_payload)


def _candidate_projection(candidate, party_name):
    def note(name):
        values = candidate.typed_payload["fields"].get(name)
        refs = candidate.provenance.get(name) if isinstance(candidate.provenance, dict) else None
        if not (isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict)
                and isinstance(refs, list) and len(refs) == 1):
            return ""
        return formula_notice(refs[0], values[0].get("state"))

    return {
        "id": candidate.pk,
        "created_at": candidate.created_at,
        "url": _candidate_url(candidate.pk),
        "party_name": party_name,
        "party_notice": note("party_text"), "document_notice": note("document_reference"),
        "document_reference": _single_text(candidate.typed_payload.get("fields"), "document_reference"),
    }


def _locked_candidate(candidate_id, user):
    if not CUSTOMER_ID.fullmatch(candidate_id):
        raise CustomerError("candidate_not_found", 404)
    receipt = IntakeCandidate.objects.filter(pk=candidate_id).values(
        "candidate_type", "mapping_revision__snapshot_id",
    ).first()
    if receipt is None:
        raise CustomerError("candidate_not_found", 404)
    if receipt["candidate_type"] == PRIVATE:
        workbook_id = WorkbookCustomerCandidate.objects.filter(candidate_id=candidate_id).values_list(
            "source__mapping__workbook_id", flat=True,
        ).first()
        # Enterprise mapping and sending both lock the workbook before the snapshot.
        if not WorkbookImport.objects.select_for_update().filter(pk=workbook_id, owner=user).exists():
            raise CustomerError("candidate_not_found", 404)
    # Legacy mapping creation also locks the source snapshot before appending a revision.
    if not WorkbookSnapshot.objects.select_for_update().filter(pk=receipt["mapping_revision__snapshot_id"]).exists():
        raise CustomerError("candidate_not_found", 404)
    candidate = _current_candidates(user.pk).filter(pk=candidate_id).only("id", "candidate_type", "typed_payload").first()
    if candidate is None:
        raise CustomerError("candidate_stale", 409)
    return candidate, _party(candidate)[1]


def _candidate_url(candidate_id=None):
    url = reverse(CANDIDATES_ROUTE)
    return url + ("?" + urlencode({"candidate": candidate_id}) if candidate_id else "")


def _registered_customer_id(candidate, normalized):
    # Alias moves can leave events on different customers. Never choose one of them.
    if candidate.candidate_type != PRIVATE or not can_send(candidate):
        return None
    conflicts = candidate.customer_events.exclude(customer_id=OuterRef("customer_id"))
    registered = candidate.customer_events.filter(
        ~Exists(conflicts),
        alias__normalized_text=normalized, alias__decision=CustomerAlias.Decision.CONFIRMED,
        alias__customer_id=F("customer_id"), customer__merged_into__isnull=True,
        event_type__in=EVENT_LABELS, occurred_on__lte=timezone.localdate(),
    ).values_list("customer_id", flat=True).first()
    return registered if registered and CUSTOMER_ID.fullmatch(registered) else None


def workbook_candidate_url(user_id, caps, candidate_id, *, customer_id=None):
    if not CUSTOMER_ID.fullmatch(candidate_id) or not (caps["customer_event_create"] or caps["customer_alias_decide"]):
        return ""
    candidate = _current_candidates(user_id).filter(pk=candidate_id, candidate_type=PRIVATE).first()
    if not candidate or not can_send(candidate):
        return ""
    normalized = _party(candidate)[1]
    if customer_id is not None:
        if _registered_customer_id(candidate, normalized) != customer_id:
            return ""
    elif CustomerAlias.objects.filter(normalized_text=normalized, decision=CustomerAlias.Decision.REJECTED).exists():
        return ""
    return _candidate_url(candidate.pk)


def _post_caps(request, capability):
    if not is_verified_enterprise_session(request):
        raise PermissionDenied
    caps = capability_policy(request.user)
    if not caps[capability]:
        raise PermissionDenied
    return caps


def _fresh_post_caps(request, capability):
    latest = get_user_model().objects.filter(pk=request.user.pk).first()
    if latest is None:
        raise PermissionDenied
    request.user = latest
    return _post_caps(request, capability)


def _lock_customer_identity():
    # Candidate writers lock aliases before customers; merges lock customers
    # before moving aliases. Take this transaction lock before either order.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(618, 1402)")


def _values(request, required, optional=()):
    params = request.POST
    field_names = params.keys() - {"csrfmiddlewaretoken"}
    if request.FILES or not set(required) <= field_names <= set(required) | set(optional):
        raise CustomerError("invalid_form", 400)
    if any(len(params.getlist(name)) != 1 for name in params):
        raise CustomerError("invalid_form", 400)
    return params


def _error(request, exc, back_url):
    labels = {
        "candidate_not_found": "商业候选不存在。",
        "candidate_stale": "该候选的来源或映射已过期，请重新选择。",
        "invalid_party_text": "此候选缺少可用的客户方名称。",
        "party_rejected": "该客户别名已拒绝，无法登记事件。",
        "idempotency_conflict": "该候选已按此事件类型登记，发生日期与原记录不同。",
        "alias_create_denied": "该候选尚无客户别名，请由有新增别名权限的人员处理。",
        "alias_changed": "待确认别名已变更，请重新打开候选。",
        "confirmed_alias_changed": "已确认别名的归属已变更，请刷新当前客户。",
        "customer_already_merged": "客户的合并关系已变更，请返回列表重新选择。",
        "invalid_identity_note": "操作说明不得超过 500 个字符。",
        "customer_changed": "客户已变更，请返回列表重新选择。",
        "action_changed": "跟进状态已变更，请刷新后重试。",
        "prediction_stale": "订单来源归属或固定输入已变化，请勿据此采纳旧建议。",
        "action_not_found": "该客户下没有这条跟进建议。",
        "invalid_action_transition": "当前跟进状态不支持该操作。",
        "invalid_evaluation_date": "请输入有效的评估日期，日期不能晚于今天。",
        "invalid_backtest_range": "请输入有效的回测日期和间隔。结束日期不能晚于今天，且最多评估 100 次。",
        "invalid_reconciliation_date": "请输入有效的观察截止日期，日期不能晚于今天。",
        "invalid_event_date": "请输入有效的发生日期，日期不能晚于今天。",
        "customer_inquiry_not_found": "此询盘不属于当前账号可复核的工作簿来源。",
        "customer_source_unavailable": "原始工作簿行引用不完整或来源已变更，无法保存复核。",
        "invalid_inquiry_assessment_form": "评估表单字段无效。",
        "inquiry_assessment_preview_expired": "评估预览无法验证或已过期，请重新预览。",
        "inquiry_assessment_request_reused": "这次保存请求已用于其他评估，请刷新后重试。",
        "invalid_inquiry_excerpt": "请提供不超过 12000 字、200 行的摘录。",
        "invalid_inquiry_selection": "请核对买方标签和主题。有卖方发言时请填写不同的卖方标签。",
        "inquiry_buyer_lines_required": "仅核对买方时，每行须标明同一买方且属于所选主题。有卖方发言请填写卖方标签。",
        "inquiry_buyer_seller_topic_required": "所选主题中须包含明确的买方和卖方发言。",
        "invalid_customer_review": "复核字段、评估状态或说明无效。",
        "customer_review_fields_required": "请至少选择一个已复核字段。",
        "invalid_customer_followup": "请输入有效的内部跟进事项和到期日。",
        "customer_followup_stale": "来源复核已更新或已停止本次报价，请刷新后查看当前状态。",
        "customer_followup_changed": "提醒状态或内容已变更，请刷新后重试。",
        "invalid_customer_followup_transition": "当前提醒状态不支持该操作。",
    }
    return render(request, "workbench/enterprise_customer_operation_error.html", {
        "message": labels.get(exc.code, "提交的操作无效。"),
        "back_url": back_url,
        "business_embed": True,
        "enterprise_business_pane": True,
    }, status=exc.status)


@never_cache
@require_GET
def candidates(request):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not (caps["customer_event_create"] or caps["customer_alias_decide"]):
        raise PermissionDenied
    if set(request.GET) - {"page", "candidate", "q"} or any(
        len(request.GET.getlist(name)) != 1 for name in request.GET
    ):
        raise Http404
    page_number = request.GET.get("page", "1")
    query = request.GET.get("q", "").strip()
    if not re.fullmatch(r"[0-9]{1,9}", page_number) or int(page_number) < 1 or len(query) > 200:
        raise Http404
    eligible = _current_candidates(request.user.pk).only(
        "id", "candidate_type", "typed_payload", "provenance", "created_at",
    ).order_by("-created_at", "id")
    candidate_id = request.GET.get("candidate")
    context = _projection_context(caps)
    if candidate_id is None:
        page = Paginator(eligible, 25).get_page(page_number)
        validated = []
        for row in page.object_list:
            try:
                party_name, normalized = _party(row)
                validated.append((_candidate_projection(row, party_name), normalized))
            except CustomerError:
                continue
        rejected = set(CustomerAlias.objects.filter(
            normalized_text__in=[normalized for _, normalized in validated],
            decision=CustomerAlias.Decision.REJECTED,
        ).values_list("normalized_text", flat=True))
        rows = [row for row, normalized in validated if normalized not in rejected]
        context.update(page=page, candidates=rows)
    else:
        if not CUSTOMER_ID.fullmatch(candidate_id):
            raise Http404
        candidate = eligible.filter(pk=candidate_id).first()
        if candidate is None:
            raise Http404
        try:
            party_name, normalized = _party(candidate)
        except CustomerError:
            raise Http404 from None
        alias = CustomerAlias.objects.filter(normalized_text=normalized).only("id", "decision", "raw_text").first()
        context.update(
            candidate_id=candidate_id, candidate=_candidate_projection(candidate, party_name),
            event_types=EVENT_LABELS.items(), today=timezone.localdate(),
            candidate_source_url=source_url(candidate_id) if candidate.candidate_type == PRIVATE else "",
        )
        if caps["customer_alias_data"] and alias and alias.decision == CustomerAlias.Decision.CONFIRMED:
            customer_id = _registered_customer_id(candidate, normalized)
            if customer_id:
                context["registered_customer_url"] = reverse(
                    "enterprise-workbench-customer-detail", args=[customer_id], query={"from_candidate": candidate_id},
                )
        if alias and alias.decision == CustomerAlias.Decision.SUGGESTED:
            context["pending_alias"] = {"id": alias.pk, "name": alias.raw_text}
            if caps["customer_alias_decide"]:
                customers = Customer.objects.filter(merged_into__isnull=True).order_by("display_name", "id")
                if query:
                    matching = Q(display_name__icontains=query) | Q(pk__in=_alias_matches(query))
                    if re.fullmatch(r"[0-9a-fA-F]{8,32}", query):
                        matching |= Q(pk__iendswith=query)
                    customers = customers.filter(matching)
                choices = Paginator(customers.values("id", "display_name"), 50).get_page(int(page_number))
                context.update(customers=choices, query=query)
        elif alias and alias.decision == CustomerAlias.Decision.REJECTED:
            context["alias_rejected"] = True
        context["can_record"] = caps["customer_event_create"] and (alias is not None or caps["customer_alias_create"])
    return render(request, "workbench/enterprise_customer_candidates.html", context)


@never_cache
@require_POST
@csrf_protect
def record_event(request, candidate_id):
    _post_caps(request, "customer_event_create")
    try:
        data = _values(request, ("event_type", "occurred_on"))
        event_type = data["event_type"]
        if event_type not in EVENT_LABELS:
            raise CustomerError("invalid_form", 400)
        occurred_on = data["occurred_on"]
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", occurred_on):
                raise ValueError
            day = date.fromisoformat(occurred_on)
            if day > timezone.localdate():
                raise ValueError
        except ValueError:
            raise CustomerError("invalid_event_date") from None
        with transaction.atomic():
            _lock_customer_identity()
            caps = _fresh_post_caps(request, "customer_event_create")
            candidate, normalized = _locked_candidate(candidate_id, request.user)
            # Serialize with an alias decision or reassignment through the existing row.
            alias = CustomerAlias.objects.select_for_update().filter(normalized_text=normalized).first()
            if alias is None:
                if not caps["customer_alias_create"]:
                    raise CustomerError("alias_create_denied", 403)
                alias = resolve_party_alias(candidate, allow_enterprise_source=True)
                CustomerAlias.objects.select_for_update().get(pk=alias.pk)
            event, _, created = record_event_from_candidate(candidate.pk, event_type, day, allow_enterprise_source=True)
        if event is None:
            messages.info(request, "请先处理待确认别名，再选择同一候选登记事件。")
        elif created:
            audit.info("customer_event actor_id=%s target_id=%s decision=record", request.user.pk, event.pk)
            messages.success(request, "事件已登记。")
        else:
            messages.info(request, "该事件已登记。")
    except CustomerError as exc:
        return _error(request, exc, _candidate_url())
    return redirect(_candidate_url(candidate_id))


@never_cache
@require_POST
@csrf_protect
def resolve_alias(request, candidate_id):
    caps = _post_caps(request, "customer_alias_decide")
    try:
        data = _values(request, ("alias_id", "decision"), ("customer_id", "display_name"))
        alias_id, decision = data["alias_id"], data["decision"]
        provided = data.keys() - {"csrfmiddlewaretoken", "alias_id", "decision"}
        if decision == "reject" and not provided:
            target = {}
        elif decision == "confirm" and provided == {"customer_id"} and CUSTOMER_ID.fullmatch(data["customer_id"]):
            target = {"customer_id": data["customer_id"]}
        elif decision == "confirm" and provided == {"display_name"}:
            if not caps["customer_create_from_alias"]:
                raise PermissionDenied
            name = data["display_name"].strip()
            if not name or len(name) > 200 or any(ord(char) < 32 for char in name):
                raise CustomerError("invalid_form", 400)
            target = {"display_name": name}
        else:
            raise CustomerError("invalid_form", 400)
        with transaction.atomic():
            _lock_customer_identity()
            latest = _fresh_post_caps(request, "customer_alias_decide")
            if "display_name" in target and not latest["customer_create_from_alias"]:
                raise PermissionDenied
            candidate, normalized = _locked_candidate(candidate_id, request.user)
            alias = CustomerAlias.objects.select_for_update().filter(pk=alias_id, normalized_text=normalized).first()
            if alias is None or alias.decision != CustomerAlias.Decision.SUGGESTED:
                raise CustomerError("alias_changed", 409)
            if "customer_id" in target and not Customer.objects.select_for_update().filter(
                pk=target["customer_id"], merged_into__isnull=True,
            ).first():
                raise CustomerError("customer_changed", 409)
            decide_alias(alias.pk, decision, allow_enterprise_source=candidate.candidate_type == PRIVATE, **target)
        audit.info("customer_alias actor_id=%s target_id=%s decision=%s", request.user.pk, alias.pk, decision)
        if decision == "confirm":
            messages.success(request, "别名已确认，可以登记此候选的事件。")
        else:
            messages.success(request, "别名已拒绝。")
    except CustomerError as exc:
        return _error(request, exc, _candidate_url())
    return redirect(_candidate_url(candidate_id))


def _followup_return_url(request, detail_url):
    query, pages = _filters(request.GET, timeline=True)
    query_string = _query_string(query, pages["page"], request.GET)
    if request.GET.get("tab"):
        query_string += ("&" if query_string else "") + urlencode({"tab": request.GET["tab"]})
    if pages["events"] != 1:
        query_string += ("&" if query_string else "") + urlencode({"events": pages["events"]})
    return detail_url + ("?" + query_string if query_string else "")


def _history_date(value, error):
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise CustomerError(error, 400) from None
    if day.isoformat() != value or day > timezone.localdate():
        raise CustomerError(error, 400)
    return day


def _change_customer_identity(request, customer_id, operation):
    reassigning = operation == "reassign_alias"
    capability = "customer_alias_reassign" if reassigning else "customer_merge"
    _post_caps(request, capability)
    if not CUSTOMER_ID.fullmatch(customer_id):
        raise Http404
    detail_url = reverse("enterprise-workbench-customer-detail", args=[customer_id])
    try:
        detail_url = _followup_return_url(request, detail_url)
    except ValueError:
        return HttpResponse("客户筛选参数无效。", status=400, content_type="text/plain; charset=utf-8")
    try:
        other_field = "target_customer_id" if reassigning else "source_customer_id"
        alias_fields = ("alias_id", "expected_customer_id", "expected_version") if reassigning else ()
        fields = _values(request, ("operation", other_field, "confirm", *alias_fields), ("note",))
        other_id = fields[other_field]
        note = fields.get("note", "")
        if (fields["confirm"] != "yes" or not CUSTOMER_ID.fullmatch(other_id) or other_id == customer_id
                or (reassigning and (not CUSTOMER_ID.fullmatch(fields["alias_id"])
                                     or not CUSTOMER_ID.fullmatch(fields["expected_customer_id"])
                                     or not 1 <= len(fields["expected_version"]) <= 40))):
            raise CustomerError("invalid_form", 400)
        if len(note) > 500 or "\x00" in note:
            raise CustomerError("invalid_identity_note", 400)
        note = note.strip()
        with transaction.atomic():
            _lock_customer_identity()
            customers = {
                row.pk: row for row in Customer.objects.select_for_update()
                .filter(pk__in=[customer_id, other_id]).order_by("id")
            }
            current, other = customers.get(customer_id), customers.get(other_id)
            _fresh_post_caps(request, capability)
            if current is None or current.merged_into_id is not None:
                detail_url = reverse("enterprise-workbench-customers")
                raise CustomerError("customer_changed", 409)
            if other is None:
                raise CustomerError("customer_changed", 409)

            if reassigning:
                if other.merged_into_id is not None:
                    raise CustomerError("customer_changed", 409)
                alias = CustomerAlias.objects.select_for_update().filter(
                    pk=fields["alias_id"], decision=CustomerAlias.Decision.CONFIRMED,
                    customer_id=fields["expected_customer_id"], customer_id__in=_family_ids(current.pk),
                ).first()
                if alias is None or alias.updated_at.isoformat() != fields["expected_version"]:
                    raise CustomerError("confirmed_alias_changed", 409)
                reassign_alias(alias.pk, other.pk, note)
                audit_kind, target_id = "alias_reassigned", alias.pk
                success = "别名已改派，之后登记的新事件将归入所选客户。"
            elif other.merged_into_id is None:
                merge = merge_customers(other.pk, current.pk, note)
                audit_kind, target_id = "merged", merge.pk
                success = "客户已合并，原始历史保留并在当前客户下汇总。"
            elif other.merged_into_id == current.pk and CustomerMerge.objects.filter(
                source_customer=other, target_customer=current, note=note,
            ).exists():
                messages.info(request, "该客户已按相同方向合并。")
                return redirect(detail_url)
            else:
                raise CustomerError("customer_already_merged", 409)
        audit.info("customer_identity actor_id=%s target_id=%s decision=%s", request.user.pk, target_id, audit_kind)
        messages.success(request, success)
        return redirect(detail_url)
    except CustomerError as exc:
        return _error(request, exc, detail_url)


def _history_followup(request, customer_id, operation):
    _post_caps(request, "customer_insights" if operation == "backtest" else "customer_action_decide")
    if not CUSTOMER_ID.fullmatch(customer_id):
        raise Http404
    detail_url = reverse("enterprise-workbench-customer-detail", args=[customer_id])
    try:
        detail_url = _followup_return_url(request, detail_url)
    except ValueError:
        return HttpResponse("客户筛选参数无效。", status=400, content_type="text/plain; charset=utf-8")
    try:
        if operation == "backtest":
            fields = _values(request, ("operation", "start", "end"), ("step_days",))
            start = _history_date(fields["start"], "invalid_backtest_range")
            end = _history_date(fields["end"], "invalid_backtest_range")
            step_days = fields.get("step_days", "30")
            if not re.fullmatch(r"[0-9]{1,3}", step_days):
                raise CustomerError("invalid_backtest_range", 400)
            if not Customer.objects.filter(pk=customer_id, merged_into__isnull=True).exists():
                raise CustomerError("customer_changed", 409)
            result = owner_followup_backtest(request.user, customer_id, start, end, int(step_days))
            if result["customer_id"] != customer_id:
                raise CustomerError("customer_changed", 409)
            summary = result["summary"]
            hit_rate = summary["hit_rate"]
            # Match the row labels. A disputed order can censor a fully observed window.
            review_count = sum(1 for row in result["rows"] if row.get("needs_review"))
            return render_detail(request, customer_id, backtest={
                "summary": summary,
                "review_count": review_count,
                "short_count": summary["censored_count"] - review_count,
                "hit_rate": f"{Decimal(hit_rate) * 100:.1f}%" if hit_rate is not None else "—",
                "rows": [{
                    "as_of": row["as_of"], "order_count": row["order_count"],
                    "silence_days": row["silence_days"], "threshold_days": row["threshold_days"],
                    "result": PREDICTION_LABELS.get(row["result"], "—"),
                    "outcome": "订单来源、单号或日期待核对，暂不计入命中率" if row.get("needs_review") else {
                                "order_placed": "观察窗内有已核实订单记录",
                                "no_order": "观察窗内未发现已核实订单记录"}.get(
                                    row["outcome"], OUTCOME_LABELS.get(row["outcome"], "—"),
                                ),
                } for row in result["rows"]],
            }, backtest_fields={"start": start.isoformat(), "end": end.isoformat(), "step_days": int(step_days)})

        fields = _values(request, ("operation", "as_of", "confirm"))
        if fields["confirm"] != "yes":
            raise CustomerError("invalid_form", 400)
        as_of = _history_date(fields["as_of"], "invalid_reconciliation_date")
        with transaction.atomic():
            canonical = Customer.objects.select_for_update().filter(pk=customer_id, merged_into__isnull=True).first()
            if canonical is None:
                raise CustomerError("customer_changed", 409)
            _fresh_post_caps(request, "customer_action_decide")
            result = reconcile_owner_followup_outcomes(request.user, canonical.pk, as_of)
        audit.info("customer_followup_reconciled actor_id=%s target_id=%s resolved_count=%s",
                   request.user.pk, canonical.pk, result["resolved_count"])
        messages.success(request, "回填完成：已回填 %(resolved)d 条，待观察 %(pending)d 条。" % {
            "resolved": result["resolved_count"], "pending": result["pending_count"],
        })
        return redirect(detail_url)
    except CustomerError as exc:
        return _error(request, exc, detail_url)


def _contact_conflict(request, customer_id):
    response = render_detail(request, customer_id, profile_ui={
        "tab": "profile", "crm_error": "档案、联系时段或停联设置已变化，请核对当前资料后再安排联系。"})
    if response.status_code == 200:
        response.status_code = 409
    return response


def _preview_update(request, customer_id):
    from workbench.models import OwnerSku
    from .customer_drafts import UpdateDraftForm
    from .customer_draft_choice import choose
    from .customer_outreach import paused, pending_stops, waiting_until
    from .models import OwnerCustomerProfile

    try:
        post = _values(request, ("operation", "revision"), (*UpdateDraftForm.base_fields, "assist"))
    except CustomerError:
        return HttpResponse("请从客户跟进页重新填写。", status=400)
    assisted = "assist" in post
    if assisted and (post["assist"] != "deepseek_once" or request.GET
                     or request.content_type != "application/x-www-form-urlencoded"
                     or not post.get("purpose") or not post.get("tone")):
        return HttpResponse("请从客户跟进页选择提问方向及语气并单次授权。", status=400)

    selection = None
    original = None
    # Check again after the provider returns, including when using a local fallback.
    for phase in range(2):
        with transaction.atomic():
            caps = _fresh_post_caps(request, "owner_tools")
            if not caps["customer_insights"] or not caps["batch_detail"] or not CUSTOMER_ID.fullmatch(customer_id):
                raise PermissionDenied
            _lock_customer_identity()
            profile = get_object_or_404(OwnerCustomerProfile.objects.select_for_update(),
                owner=request.user, customer_id=customer_id, customer__merged_into__isnull=True)
            if (str(profile.revision) != post["revision"] or paused(profile)
                    or waiting_until(profile) or pending_stops(request.user, customer_id, profile)):
                return _contact_conflict(request, customer_id)
            form = UpdateDraftForm(request.user, post)
            valid = form.is_valid()
            if assisted and (valid or phase):
                sku = OwnerSku.objects.select_for_update().filter(
                    owner=request.user, active=True, sku=form.cleaned_data.get("sku")
                ).values_list("pk", "updated_at").first()
                identity = (profile.pk, sku)
                if not valid or not sku or (phase and identity != original):
                    return _contact_conflict(request, customer_id)
            if not assisted or not valid or phase:
                preview = form.preview(selection) if valid else None
                response = render_detail(request, customer_id, profile_ui={
                    "tab": "overview", "update_form": form, "update_preview": preview,
                    "draft_assisted": bool(selection), "draft_fallback": assisted and not selection,
                })
                if not preview and response.status_code == 200:
                    response.status_code = 400
                return response
            original = identity
            options = {k: form.cleaned_data[k] for k in ("locale", "topic", "purpose", "tone")}
        selection = choose(**options)


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def customer_detail(request, customer_id):
    if request.method == "GET":
        return detail(request, customer_id)

    operation = request.POST.get("operation")
    from .customer_profiles import OPERATIONS, change_profile, remember_followup_receipt
    if operation == "transcribe_inquiry":
        from .customer_inquiry_speech import preview_voice
        return preview_voice(request, customer_id)
    if operation == "preview_update":
        return _preview_update(request, customer_id)
    if operation=="calendar_followup":
        from .customer_outreach import calendar_file, pending_stops
        from .models import OwnerCustomerProfile,OwnerCustomerCommunication
        if not _fresh_post_caps(request,"owner_tools")["customer_insights"] or not CUSTOMER_ID.fullmatch(customer_id):
            raise PermissionDenied
        try:
            params=_values(request,("operation","revision","slot"))
        except CustomerError:
            return HttpResponse("请重新选择时段。",status=400)
        with transaction.atomic():
            profile=get_object_or_404(OwnerCustomerProfile.objects.select_for_update(),
                owner=request.user,customer_id=customer_id,customer__merged_into__isnull=True)
            if str(profile.revision)!=params["revision"] or pending_stops(request.user,customer_id,profile):
                return _contact_conflict(request, customer_id)
            latest=OwnerCustomerCommunication.objects.filter(profile__owner=request.user,
                profile__customer_id__in=_family_ids(customer_id)).first()
            result = calendar_file(profile,latest,params["slot"],timezone.now())
            return _contact_conflict(request, customer_id) if result.status_code == 409 else result
    if operation in OPERATIONS:
        return change_profile(request, customer_id)
    if operation in ("owner_auto_followup", "owner_followup_action"):
        _post_caps(request, "customer_action_decide")
        _post_caps(request, "owner_tools")
        if not CUSTOMER_ID.fullmatch(customer_id):
            raise Http404
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer_id])
        try:
            caps = _fresh_post_caps(request, "owner_tools")
            if operation == "owner_auto_followup":
                _values(request, ("operation",))
                json_refresh = request.headers.get("Accept", "").startswith("application/json")
                profile_state = {}
                with transaction.atomic():
                    canonical = Customer.objects.select_for_update().filter(
                        pk=customer_id, merged_into__isnull=True,
                    ).first()
                    if canonical is None:
                        raise CustomerError("customer_changed", 409)
                    prediction, action = evaluate_owner_silence_followup(request.user, canonical.pk)
                    if json_refresh and caps["customer_insights"]:
                        from .customer_outreach import customer_paused
                        from .models import OwnerCustomerProfile
                        revision = OwnerCustomerProfile.objects.filter(
                            owner=request.user, customer=canonical,
                        ).values_list("revision", flat=True).first()
                        moved = reassigned_followup_ids(request.user, [canonical.pk])
                        profile_state = {"profile_revision": str(revision or 0),
                                         "reassigned_actions": sorted(map(str, moved)),
                                         "followup_paused": customer_paused(request.user, canonical.pk)}
                audit.info("owner_customer_followup_evaluated actor_id=%s target_id=%s result=%s",
                           request.user.pk, prediction.pk, prediction.result)
                if json_refresh:
                    # The immutable action records its initial state. Decisions are append-only.
                    action_status = ""
                    if action is not None:
                        action_status = (action.decisions.filter(owner=request.user)
                                         .order_by("-created_at", "-id")
                                         .values_list("status", flat=True).first() or action.status)
                    return JsonResponse({"ok": True, **profile_state, "prediction": str(prediction.pk),
                                         "result": prediction.result, "action": str(action.pk) if action else None,
                                         "suggestion": action.suggestion if action else "",
                                         "due_on": action.due_on.isoformat() if action and action.due_on else "",
                                         "action_status": action_status,
                                         "rule_id": prediction.rule_id,
                                         "rule_version": prediction.rule_version,
                                         "predicted_on": prediction.predicted_on.isoformat(),
                                         "silence_days": prediction.input_snapshot.get("silence_days"),
                                         "threshold_days": prediction.input_snapshot.get("rule", {}).get("threshold_days")})
                messages.success(request, "已按负责人可核实的订单记录刷新建议。")
                return redirect(detail_url)
            fields = _values(request, ("operation", "action_id", "expected_status", "decision", "request_key"), ("note",))
            action, revision = transition_owner_followup_action(
                request.user, customer_id, fields["action_id"], fields["expected_status"],
                fields["decision"], fields["request_key"], fields.get("note", ""),
            )
            audit.info("owner_customer_followup_decided actor_id=%s action_id=%s status=%s",
                       request.user.pk, action.pk, revision.status)
            remember_followup_receipt(request, customer_id, "负责人跟进建议状态已追加记录。")
            return redirect(detail_url)
        except CustomerError as exc:
            if request.headers.get("Accept", "").startswith("application/json"):
                return JsonResponse({"ok": False, "error": exc.code}, status=exc.status)
            if operation == "owner_followup_action" and exc.status in (400, 409):
                response = render_detail(request, customer_id, profile_ui={
                    "tab": "overview", "action_draft_id": request.POST.get("action_id", ""),
                    "action_draft_note": request.POST.get("note", "")[:2000],
                    "crm_error": ("处理备注不能超过 500 个字。" if len(request.POST.get("note", "")) > 500
                                  else "建议状态、来源或提交内容已变化，请核对后再处理。"),
                })
                response.status_code = exc.status
                return response
            return _error(request, exc, detail_url)
    if operation in ("save_owner_customer_profile_evidence", "preview_owner_inquiry_assessment",
                     "save_owner_inquiry_assessment", "save_customer_review",
                     "create_owner_inquiry_followup", "complete_owner_inquiry_followup", "dismiss_owner_inquiry_followup"):
        caps = _post_caps(request, "owner_tools")
        if not CUSTOMER_ID.fullmatch(customer_id):
            raise Http404
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer_id])
        if request.GET:
            try:
                _, pages, origin = _detail_filters(request.GET)
            except ValueError:
                return JsonResponse({"detail": "客户筛选参数无效。"}, status=400)
            if "inquiry_page" in request.GET:
                try:
                    owner_inquiry_page(request.user, customer_id, pages["inquiry_page"])
                except InvalidPage:
                    raise Http404 from None
            params, _ = _inquiry_navigation(request, customer_id, caps, origin)
            if params:
                detail_url += "?" + params.urlencode()
    if operation == "save_owner_customer_profile_evidence":
        params = request.POST
        fields = {"operation", "event_id", "dimension", "signal", "basis", "note", "status", "stance",
                  "source_fields", "request_key", "expected_revision"}
        if (request.FILES or set(params) - fields - {"csrfmiddlewaretoken"}
                or any(len(params.getlist(name)) != 1 for name in fields - {"source_fields"})
                or len(params.getlist("source_fields")) > 8):
            return _error(request, CustomerEvidenceError("invalid_customer_profile_evidence"), detail_url)
        try:
            expected_revision = int(params["expected_revision"])
            row = save_owner_customer_profile_evidence(
                request.user, customer_id, params["event_id"], dimension=params["dimension"],
                signal=params["signal"], basis=params["basis"], note=params["note"], status=params["status"],
                stance=params["stance"], source_fields=params.getlist("source_fields"),
                request_key=params["request_key"], expected_revision=expected_revision,
            )
        except (ValueError, CustomerEvidenceError) as exc:
            error = exc if isinstance(exc, CustomerEvidenceError) else CustomerEvidenceError("invalid_customer_profile_evidence")
            return _error(request, error, detail_url)
        audit.info("owner_customer_profile_evidence actor_id=%s evidence_id=%s status=%s",
                   request.user.pk, row.pk, row.status)
        messages.success(request, "客户画像证据版本已保存；只有负责人确认的记录进入当前画像。")
        return redirect(detail_url)
    if operation in ("preview_owner_inquiry_assessment", "save_owner_inquiry_assessment"):
        try:
            caps = _fresh_post_caps(request, "owner_tools")
            if not (caps["customer_insights"] and caps["workbook_requirement_read"]):
                raise PermissionDenied
            saving = operation == "save_owner_inquiry_assessment"
            try:
                required = ("operation", "event_id", "excerpt_text", "buyer_label", "seller_label", "topic")
                fields = _values(request, ("operation", "event_id", "confirmation") if saving else required)
            except CustomerError:
                raise CustomerEvidenceError("invalid_inquiry_assessment_form") from None
            if saving:
                save_owner_inquiry_assessment(
                    request.user, customer_id, fields["event_id"], confirmation=fields["confirmation"],
                )
                messages.success(request, "本次私有询盘评估及引用行已保存。")
                return redirect(detail_url)
            source = _owned_inquiry_source(request.user.pk, customer_id, fields["event_id"])
            preview = analyze_owner_inquiry_excerpt(
                fields["excerpt_text"], fields["buyer_label"], fields["seller_label"], fields["topic"],
            )
            preview["event_id"] = fields["event_id"]
            preview["confirmation"] = owner_inquiry_save_token(request.user, source, preview)
            return render_detail(request, customer_id, inquiry_assessment_preview=preview)
        except CustomerEvidenceError as exc:
            return _error(request, exc, detail_url)
        except InquiryAnalysisError as exc:
            return _error(request, CustomerEvidenceError(exc.code), detail_url)
    if operation in ("create_owner_inquiry_followup", "complete_owner_inquiry_followup",
                     "dismiss_owner_inquiry_followup"):
        params = request.POST
        if operation == "create_owner_inquiry_followup":
            fields = {"operation", "review_id", "reminder_text", "due_on"}
            if (request.FILES or set(params) - fields - {"csrfmiddlewaretoken"}
                    or any(len(params.getlist(name)) != 1 for name in fields)):
                return _error(request, CustomerEvidenceError("invalid_customer_followup"), detail_url)
            due_on = None
            if params["due_on"]:
                try:
                    due_on = date.fromisoformat(params["due_on"])
                except ValueError:
                    return _error(request, CustomerEvidenceError("invalid_customer_followup"), detail_url)
                if due_on.isoformat() != params["due_on"]:
                    return _error(request, CustomerEvidenceError("invalid_customer_followup"), detail_url)
            try:
                reminder = create_owner_customer_inquiry_followup(
                    request.user, customer_id, params["review_id"], params["reminder_text"], due_on,
                )
            except CustomerEvidenceError as exc:
                return _error(request, exc, detail_url)
            audit.info("owner_inquiry_reminder_confirmed actor_id=%s reminder_id=%s review_id=%s",
                       request.user.pk, reminder.pk, reminder.review_id)
            messages.success(request, "个人内部询盘提醒已建立，不会发送给客户。")
            return redirect(detail_url)

        fields = {"operation", "followup_id", "expected_status"}
        if (request.FILES or set(params) - fields - {"csrfmiddlewaretoken"}
                or any(len(params.getlist(name)) != 1 for name in fields)):
            return _error(request, CustomerEvidenceError("invalid_customer_followup_transition"), detail_url)
        decision = "complete" if operation == "complete_owner_inquiry_followup" else "dismiss"
        try:
            reminder = transition_owner_customer_inquiry_followup(
                request.user, customer_id, params["followup_id"], params["expected_status"], decision,
            )
        except CustomerEvidenceError as exc:
            return _error(request, exc, detail_url)
        audit.info("owner_inquiry_reminder_decided actor_id=%s reminder_id=%s decision=%s",
                   request.user.pk, reminder.pk, decision)
        messages.success(request, "个人询盘提醒状态已更新。")
        return redirect(detail_url)
    if operation == "save_customer_review":
        params = request.POST
        scalar_fields = {"operation", "event_id", "assessment", "note"}
        repeated_fields = {"reviewed_fields", "unsupported_fields"}
        allowed_fields = scalar_fields | repeated_fields | {"csrfmiddlewaretoken"}
        if (request.FILES or set(params) - allowed_fields
                or not scalar_fields <= set(params)
                or any(len(params.getlist(name)) != 1 for name in scalar_fields)
                or any(len(params.getlist(name)) > 9 for name in repeated_fields)):
            return _error(request, CustomerEvidenceError("invalid_customer_review"), detail_url)
        try:
            review = save_owner_customer_review(
                request.user, customer_id, params["event_id"],
                reviewed_fields=params.getlist("reviewed_fields"),
                unsupported_fields=params.getlist("unsupported_fields"),
                assessment=params["assessment"], note=params["note"],
            )
        except CustomerEvidenceError as exc:
            return _error(request, exc, detail_url)
        audit.info("customer_evidence_review actor_id=%s review_id=%s assessment=%s",
                   request.user.pk, review.pk, review.assessment)
        messages.success(request, "客户资料复核已保存，来源快照与行引用已保留。")
        return redirect(detail_url)
    if operation in ("reassign_alias", "merge_customer"):
        return _change_customer_identity(request, customer_id, operation)
    if operation in ("backtest", "reconcile"):
        return _history_followup(request, customer_id, operation)

    _post_caps(request, "customer_action_decide")
    if not CUSTOMER_ID.fullmatch(customer_id):
        raise Http404
    detail_url = reverse("enterprise-workbench-customer-detail", args=[customer_id])
    try:
        detail_url = _followup_return_url(request, detail_url)
    except ValueError:
        return HttpResponse("客户筛选参数无效。", status=400, content_type="text/plain; charset=utf-8")
    try:
        as_of_text = _values(request, ("as_of",))["as_of"]
        try:
            as_of = date.fromisoformat(as_of_text)
        except ValueError:
            raise CustomerError("invalid_evaluation_date", 400) from None
        if as_of.isoformat() != as_of_text or as_of > timezone.localdate():
            raise CustomerError("invalid_evaluation_date", 400)
        with transaction.atomic():
            canonical = Customer.objects.select_for_update().filter(pk=customer_id, merged_into__isnull=True).first()
            if canonical is None:
                raise CustomerError("customer_changed", 409)
            prediction, _ = evaluate_owner_silence_followup(request.user, canonical.pk, as_of)
    except CustomerError as exc:
        return _error(request, exc, detail_url)

    audit.info(
        "customer_followup_evaluated actor_id=%s target_id=%s result=%s",
        request.user.pk, prediction.pk, prediction.result,
    )
    result_messages = {
        CustomerPrediction.Result.RECOMMENDED: "跟进建议已就绪。",
        CustomerPrediction.Result.INSUFFICIENT_DATA: "已完成评估，订单数据不足，暂无跟进建议。",
        CustomerPrediction.Result.NOT_RECOMMENDED: "已完成评估，暂不需要跟进。",
    }
    messages.success(request, result_messages[prediction.result])
    return redirect(detail_url)


@never_cache
@require_POST
@csrf_protect
def update_followup(request, customer_id, action_id):
    _post_caps(request, "customer_action_decide")
    # This split-route is deliberately closed: legacy global action IDs cannot be
    # mutated through a private owner session. Owner actions use customer_detail.
    raise PermissionDenied
