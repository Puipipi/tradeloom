"""Owner-only review records tied to an explicitly handed-off workbook source."""
import re
import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from django.core.exceptions import PermissionDenied
from django.core import signing
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Max, OuterRef, Subquery
from django.utils import timezone

from workbench.models import Customer, CustomerAlias, CustomerEvent, IntakeCandidate

from .models import (
    OwnerCustomerEvidenceReview, OwnerCustomerInquiryFollowup, OwnerCustomerProfileEvidence, OwnerInquiryAssessment,
    WorkbookCustomerCandidate, WorkbookImport,
)
from .policy import capability_policy
from .workbook_customer_sources import PRIVATE, customer_eligibility


REVIEWABLE_FIELDS = frozenset({
    "party_text", "document_reference", "item_description", "quantity", "unit",
    "unit_price", "amount", "currency", "notes",
})
FIELD_LABELS = {
    "party_text": "客户称呼", "document_reference": "单据编号", "item_description": "商品描述",
    "quantity": "数量", "unit": "单位", "unit_price": "单价", "amount": "金额",
    "currency": "币种", "notes": "备注",
}
COORDINATE = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}\Z")
SHA256 = re.compile(r"[a-f0-9]{64}\Z")
CUSTOMER_ID = re.compile(r"[a-f0-9]{32}\Z")
ASSESSMENTS = frozenset(OwnerCustomerEvidenceReview.Assessment.values)
INQUIRY_PREVIEW_SALT = "tradeloom.owner-inquiry-assessment.v1"


class CustomerEvidenceError(ValueError):
    def __init__(self, code, status=400):
        self.code = code
        self.status = status
        super().__init__(code)


def _require_owner(user):
    caps = capability_policy(user)
    if not (caps["owner_tools"] and caps["customer_insights"] and caps["workbook_requirement_read"]):
        raise PermissionDenied


def _source_row_refs(candidate, snapshot):
    provenance = candidate.provenance
    if not isinstance(provenance, dict) or not provenance:
        raise CustomerEvidenceError("customer_source_unavailable", 409)
    refs = {}
    for field_refs in provenance.values():
        if not isinstance(field_refs, list):
            raise CustomerEvidenceError("customer_source_unavailable", 409)
        for ref in field_refs:
            if not isinstance(ref, dict):
                raise CustomerEvidenceError("customer_source_unavailable", 409)
            if (ref.get("snapshot_id") != snapshot.pk
                    or ref.get("source_id") != snapshot.source_id
                    or ref.get("source_sha256") != snapshot.source.sha256
                    or type(ref.get("sheet_index")) is not int or ref["sheet_index"] < 1
                    or not isinstance(ref.get("coordinate"), str)
                    or not COORDINATE.fullmatch(ref["coordinate"])):
                raise CustomerEvidenceError("customer_source_unavailable", 409)
            key = (ref["sheet_index"], ref["coordinate"])
            refs[key] = {
                "source_id": snapshot.source_id,
                "snapshot_id": snapshot.pk,
                "source_sha256": snapshot.source.sha256,
                "sheet_index": ref["sheet_index"],
                "coordinate": ref["coordinate"],
            }
    if not refs:
        raise CustomerEvidenceError("customer_source_unavailable", 409)
    return [refs[key] for key in sorted(refs)]


def owned_customer_event_source(owner_id, customer_id, event_id, event_kind):
    if (event_kind not in (CustomerEvent.Kind.INQUIRY, CustomerEvent.Kind.ORDER)
            or not CUSTOMER_ID.fullmatch(str(customer_id)) or not CUSTOMER_ID.fullmatch(str(event_id))):
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    event = CustomerEvent.objects.select_related("alias", "source_candidate__mapping_revision__snapshot__source").filter(
        pk=event_id,
        customer_id=customer_id,
        event_type=event_kind,
        alias__decision=CustomerAlias.Decision.CONFIRMED,
        alias__customer_id=customer_id,
        source_candidate__candidate_type=PRIVATE,
    ).first()
    if event is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    candidate = IntakeCandidate.objects.filter(
        customer_eligibility(owner_id), pk=event.source_candidate_id, candidate_type=PRIVATE,
    ).select_related("mapping_revision__snapshot__source").first()
    if candidate is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    handoff = WorkbookCustomerCandidate.objects.select_related(
        "source__mapping__workbook__source", "source__mapping__snapshot",
    ).filter(candidate_id=candidate.pk, source__mapping__workbook__owner_id=owner_id).first()
    if handoff is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    return _validated_binding(event, candidate, handoff)


def _validated_binding(event, candidate, handoff):
    mapping = handoff.source.mapping
    snapshot = candidate.mapping_revision.snapshot
    semantics = candidate.typed_payload.get("semantics") if isinstance(candidate.typed_payload, dict) else None
    source_refs = event.source_refs if isinstance(event.source_refs, dict) else {}
    if (mapping.candidate_type != "commercial_source"
            or not isinstance(semantics, dict)
            or semantics.get("commercial_role") != "sales_or_pricing"
            or mapping.snapshot_id != snapshot.pk
            or handoff.source.typed_payload != candidate.typed_payload
            or handoff.source.provenance != candidate.provenance
            or candidate.source_sha256 != snapshot.source.sha256
            or handoff.source.mapping.workbook.source_id != snapshot.source_id
            or source_refs.get("candidate_id") != candidate.pk
            or source_refs.get("snapshot_id") != snapshot.pk
            or source_refs.get("source_sha256") != candidate.source_sha256
            or source_refs.get("provenance") != candidate.provenance):
        raise CustomerEvidenceError("customer_source_unavailable", 409)
    if not SHA256.fullmatch(candidate.source_sha256):
        raise CustomerEvidenceError("customer_source_unavailable", 409)
    return event, candidate, handoff.source.mapping.workbook, mapping, snapshot, _source_row_refs(candidate, snapshot)


def _owned_inquiry_source(owner_id, customer_id, event_id):
    return owned_customer_event_source(owner_id, customer_id, event_id, CustomerEvent.Kind.INQUIRY)


def _inquiry_source_binding(source):
    _event, candidate, workbook, mapping, snapshot, _refs = source
    return {"candidate_id": str(candidate.pk), "workbook_id": str(workbook.pk),
            "mapping_id": str(mapping.pk), "snapshot_id": str(snapshot.pk)}


def owner_inquiry_save_token(user, source, preview):
    _require_owner(user)
    event = source[0]
    return signing.dumps({
        "owner_id": str(user.pk), "event_id": event.pk, "request_key": uuid4().hex,
        "source_binding": _inquiry_source_binding(source),
        "result": {field: preview[field] for field in ("topic", "axes", "action")},
    }, salt=INQUIRY_PREVIEW_SALT, compress=True)


def save_owner_inquiry_assessment(user, customer_id, event_id, *, confirmation):
    _require_owner(user)
    if not confirmation or len(confirmation) > 100000:
        raise CustomerEvidenceError("invalid_inquiry_assessment_form")
    try:
        prepared = signing.loads(confirmation, salt=INQUIRY_PREVIEW_SALT, max_age=600)
    except signing.BadSignature:
        raise CustomerEvidenceError("inquiry_assessment_preview_expired") from None
    if (prepared["owner_id"], prepared["event_id"]) != (str(user.pk), event_id):
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    key = UUID(prepared["request_key"])
    result = prepared["result"]
    with transaction.atomic():
        customer = Customer.objects.select_for_update().filter(pk=customer_id, merged_into__isnull=True).first()
        if customer is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        source = _owned_inquiry_source(user.pk, customer.pk, event_id)
        event = source[0]
        binding = _inquiry_source_binding(source)
        if binding != prepared["source_binding"]:
            raise CustomerEvidenceError("customer_source_unavailable", 409)
        saved, created = OwnerInquiryAssessment.objects.get_or_create(
            owner=user, request_key=key, defaults={"event": event, "source_binding": binding, "result": result},
        )
        if not created and (saved.event_id != event.pk or saved.source_binding != binding or saved.result != result):
            raise CustomerEvidenceError("inquiry_assessment_request_reused", 409)
    return saved


def _owned_profile_source(owner_id, customer_id, event_id):
    event = CustomerEvent.objects.filter(
        pk=event_id, customer_id=customer_id, occurred_on__lte=timezone.localdate(),
    ).values_list("event_type", flat=True).first()
    if event not in (CustomerEvent.Kind.INQUIRY, CustomerEvent.Kind.ORDER):
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    return owned_customer_event_source(owner_id, customer_id, event_id, event)


PROFILE_DIMENSIONS = {
    "price": frozenset({"single_quote", "compare_prices", "value_premium"}),
    "information": frozenset({"shortlist", "comparison", "raw_data", "self_decides", "delegate_decision"}),
    "tradeoff": frozenset({"compared_options", "concession", "choice"}),
    "decision_evidence": frozenset({"personal_acceptance", "proof"}),
    "experience": frozenset({"product_acceptance", "notice", "position", "relationship", "terms", "overall_rating"}),
}
PROFILE_DIMENSION_LABELS = {
    "price": "价格与议价", "information": "资料与决策分工", "tradeoff": "条件与选择",
    "decision_evidence": "决策依据与归属", "experience": "订单体验",
}
PROFILE_SIGNAL_LABELS = {
    "single_quote": "一次报底价", "compare_prices": "对比报价", "value_premium": "为特定价值加价",
    "shortlist": "委托初筛", "comparison": "索取方案比较", "raw_data": "索取检测数据",
    "self_decides": "保留最终决定权", "delegate_decision": "委托最终决定",
    "compared_options": "方案属性比较", "concession": "条件取舍", "choice": "确认选项",
    "personal_acceptance": "联系人个人认可", "proof": "审批所需材料",
    "product_acceptance": "产品验收反馈", "notice": "交期变更通知", "position": "买方内部处境",
    "relationship": "合作关系反馈", "terms": "交易条款反馈", "overall_rating": "明确总体评价",
}
PROFILE_BASES = frozenset(OwnerCustomerProfileEvidence.Basis.values)
PROFILE_STATUSES = frozenset(OwnerCustomerProfileEvidence.Status.values)
PROFILE_SOURCE_LIMIT = 200


def _owner_events(owner_id, customer_id, *, profile=False):
    events = CustomerEvent.objects.filter(
        customer_id=customer_id,
        alias__decision=CustomerAlias.Decision.CONFIRMED, alias__customer_id=customer_id,
        source_candidate__candidate_type=PRIVATE,
        source_candidate__in=IntakeCandidate.objects.filter(customer_eligibility(owner_id)).values("pk"),
    ).order_by("-occurred_on", "-created_at", "id")
    if profile:
        return events.filter(
            event_type__in=(CustomerEvent.Kind.INQUIRY, CustomerEvent.Kind.ORDER),
            occurred_on__lte=timezone.localdate(),
        )
    return events.filter(event_type=CustomerEvent.Kind.INQUIRY)


def _read_bindings(owner_id, events):
    # Only bounded slices of _owner_events. The handoff is one-to-one, so joining
    # the proof cannot change the page size. Writes still resolve a fresh source.
    bindings = {}
    for event in events.select_related(
        "source_candidate__mapping_revision__snapshot__source",
        "source_candidate__workbook_customer_handoff__source__mapping__workbook",
    ):
        if not CUSTOMER_ID.fullmatch(event.customer_id) or not CUSTOMER_ID.fullmatch(event.pk):
            continue
        candidate = event.source_candidate
        handoff = candidate.workbook_customer_handoff
        if handoff.source.mapping.workbook.owner_id != owner_id:
            continue
        try:
            bindings[event.pk] = _validated_binding(event, candidate, handoff)
        except CustomerEvidenceError:
            continue
    return bindings


def owner_customer_profile_context(user, customer_id):
    _require_owner(user)
    events = _owner_events(user.pk, customer_id, profile=True)
    eligible = []
    source_memo = _read_bindings(user.pk, events[:PROFILE_SOURCE_LIMIT])
    for event, candidate, workbook, mapping, snapshot, refs in source_memo.values():
        doc_ref = _validated_field_value(candidate, snapshot, "document_reference")
        eligible.append({
            "id": event.pk, "kind": event.event_type, "occurred_on": event.occurred_on,
            "order_reference": doc_ref if event.event_type == CustomerEvent.Kind.ORDER else "",
            "reference_status": "已登记订单" if event.event_type == CustomerEvent.Kind.ORDER and doc_ref else "订单编号未知",
            "snapshot_id": snapshot.pk, "source_sha256": candidate.source_sha256,
            "row_refs": refs, "fields": _eligible_profile_fields(candidate, snapshot, refs),
            "request_key": uuid4().hex,
        })
    current = list(OwnerCustomerProfileEvidence.objects.filter(owner=user, customer_id=customer_id)
                   .select_related("event", "source_snapshot", "source_candidate", "source_mapping", "workbook")
                   .order_by("event_id", "dimension", "signal", "-revision")
                   .distinct("event_id", "dimension", "signal"))
    history = list(OwnerCustomerProfileEvidence.objects.filter(owner=user, customer_id=customer_id)
                   .select_related("event", "source_snapshot").order_by("-created_at", "id")[:200])
    # Older confirmed evidence can still contribute even outside the source picker.
    older_ids = list({row.event_id for rows in (current, history) for row in rows} - source_memo.keys())
    for start in range(0, len(older_ids), 200):
        older = events.filter(pk__in=older_ids[start:start + 200])
        source_memo.update(_read_bindings(user.pk, older))
    current_by_event = {}
    active = []
    for row in current:
        current_by_event.setdefault(row.event_id, []).append(row)
        binding = source_memo.get(row.event_id)
        if binding is None:
            row.profile_stale = True
            continue
        event, candidate, workbook, mapping, snapshot, refs = binding
        selected_refs = _profile_refs_for_fields(candidate, snapshot, row.selected_fields)
        row.profile_stale = bool(
            event.occurred_on != row.occurred_on or candidate.pk != row.source_candidate_id
            or workbook.pk != row.workbook_id or mapping.pk != row.source_mapping_id
            or snapshot.pk != row.source_snapshot_id or candidate.source_sha256 != row.source_sha256
            or selected_refs != row.source_row_refs
            or (event.event_type == CustomerEvent.Kind.ORDER
                and _validated_field_value(candidate, snapshot, "document_reference") != row.order_reference)
        )
        if not row.profile_stale and row.status == OwnerCustomerProfileEvidence.Status.CONFIRMED:
            active.append(row)
    for historical in history:
        historical.profile_dimension_label = PROFILE_DIMENSION_LABELS.get(historical.dimension, "未知维度")
        historical.profile_signal_label = PROFILE_SIGNAL_LABELS.get(historical.signal, "未知信号")
        try:
            binding = source_memo.get(historical.event_id)
            if binding is None:
                raise CustomerEvidenceError("customer_source_unavailable", 409)
            event, candidate, workbook, mapping, snapshot, refs = binding
            selected_refs = _profile_refs_for_fields(candidate, snapshot, historical.selected_fields)
            historical.profile_stale = bool(
                event.occurred_on != historical.occurred_on or candidate.pk != historical.source_candidate_id
                or workbook.pk != historical.workbook_id or mapping.pk != historical.source_mapping_id
                or snapshot.pk != historical.source_snapshot_id or candidate.source_sha256 != historical.source_sha256
                or selected_refs != historical.source_row_refs
                or (event.event_type == CustomerEvent.Kind.ORDER
                    and _validated_field_value(candidate, snapshot, "document_reference") != historical.order_reference)
            )
        except (CustomerEvidenceError, KeyError):
            historical.profile_stale = True
    for source in eligible:
        source["latest_profile_entries"] = current_by_event.get(source["id"], [])
        for row in source["latest_profile_entries"]:
            row.request_key = uuid4().hex
            row.profile_dimension_label = PROFILE_DIMENSION_LABELS.get(row.dimension, "未知维度")
            row.profile_signal_label = PROFILE_SIGNAL_LABELS.get(row.signal, "未知信号")
    for row in active:
        row.profile_dimension_label = PROFILE_DIMENSION_LABELS.get(row.dimension, "未知维度")
        row.profile_signal_label = PROFILE_SIGNAL_LABELS.get(row.signal, "未知信号")
    active.sort(key=lambda row: (row.occurred_on, row.created_at, str(row.pk)))
    comparable = {}
    for row in active:
        if row.event.event_type != CustomerEvent.Kind.ORDER:
            continue
        key = (row.dimension, row.signal)
        if row.order_reference:
            comparable.setdefault(key, []).append(row)
    for comparison_rows in comparable.values():
        comparison_rows.sort(key=lambda row: (row.occurred_on, row.created_at, str(row.pk)))
        for row in comparison_rows:
            row.profile_dimension_label = PROFILE_DIMENSION_LABELS.get(row.dimension, "未知维度")
            row.profile_signal_label = PROFILE_SIGNAL_LABELS.get(row.signal, "未知信号")
    return {
        "owner_profile_events": eligible,
        "owner_profile_history": history,
        "owner_profile_active": active,
        "owner_profile_comparisons": [{
            "rows": rows,
            "varies": len({r.stance for r in rows}) > 1,
        } for rows in comparable.values() if len({r.order_reference for r in rows}) >= 2],
        "owner_profile_dimensions": [{"key": k, "label": v} for k, v in (
            ("price", "价格与议价"), ("information", "资料与决策分工"), ("tradeoff", "条件与选择"),
            ("decision_evidence", "决策依据与归属"), ("experience", "订单体验"),
        )],
        "owner_profile_signal_choices": [
            {"dimension": dim, "signal": signal,
             "label": PROFILE_DIMENSION_LABELS[dim] + " · " + label}
            for dim, pairs in {
                "price": (("single_quote", "一次报底价"), ("compare_prices", "对比报价"), ("value_premium", "为特定价值加价")),
                "information": (("shortlist", "委托初筛"), ("comparison", "索取方案比较"), ("raw_data", "索取检测数据"), ("self_decides", "保留最终决定权"), ("delegate_decision", "委托最终决定")),
                "tradeoff": (("compared_options", "方案属性比较"), ("concession", "条件取舍"), ("choice", "确认选项")),
                "decision_evidence": (("personal_acceptance", "联系人个人认可"), ("proof", "审批所需材料")),
                "experience": (("product_acceptance", "产品验收反馈"), ("notice", "交期变更通知"), ("position", "买方内部处境"), ("relationship", "合作关系反馈"), ("terms", "交易条款反馈"), ("overall_rating", "明确总体评价")),
            }.items() for signal, label in pairs
        ],
    }


def _field_scalar(payload, field):
    fields = payload.get("fields") if isinstance(payload, dict) else None
    values = fields.get(field) if isinstance(fields, dict) else None
    if isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict):
        value = values[0].get("value")
        if values[0].get("state") == "present" and isinstance(value, str):
            value = value.strip()
            return value if value and len(value) <= 160 else ""
    return ""


def _validated_field_value(candidate, snapshot, field):
    value = _field_scalar(candidate.typed_payload, field)
    provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
    refs = provenance.get(field)
    if not value or not isinstance(refs, list):
        return ""
    valid = _source_row_refs(candidate, snapshot)
    if not any(isinstance(ref, dict) and any(
            ref.get("sheet_index") == item["sheet_index"] and ref.get("coordinate") == item["coordinate"]
            for item in valid) for ref in refs):
        return ""
    return value


def _eligible_profile_fields(candidate, snapshot, refs):
    provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
    fields = candidate.typed_payload.get("fields", {}) if isinstance(candidate.typed_payload, dict) else {}
    allowed = []
    for name, values in fields.items() if isinstance(fields, dict) else ():
        refs_for_field = provenance.get(name)
        if not isinstance(values, list) or not isinstance(refs_for_field, list) or not refs_for_field:
            continue
        exact = []
        for ref in refs_for_field:
            if (not isinstance(ref, dict) or ref.get("snapshot_id") != snapshot.pk
                    or ref.get("source_id") != snapshot.source_id
                    or ref.get("source_sha256") != snapshot.source.sha256
                    or type(ref.get("sheet_index")) is not int or not isinstance(ref.get("coordinate"), str)):
                continue
            exact.append({"sheet_index": ref["sheet_index"], "coordinate": ref["coordinate"]})
        value = values[0] if len(values) == 1 and isinstance(values[0], dict) else None
        if not value or value.get("state") != "present" or "value" not in value:
            continue
        if exact:
            allowed.append({"name": name, "label": FIELD_LABELS.get(name, name), "refs": exact})
    return allowed


def _profile_refs_for_fields(candidate, snapshot, fields):
    provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
    allowed = []
    for name in fields:
        refs = provenance.get(name)
        if not isinstance(refs, list):
            continue
        for ref in refs:
            if (not isinstance(ref, dict) or ref.get("snapshot_id") != snapshot.pk
                    or ref.get("source_id") != snapshot.source_id
                    or ref.get("source_sha256") != snapshot.source.sha256
                    or type(ref.get("sheet_index")) is not int or ref["sheet_index"] < 1
                    or not isinstance(ref.get("coordinate"), str) or not COORDINATE.fullmatch(ref["coordinate"])):
                continue
            item = {"source_id": snapshot.source_id, "snapshot_id": snapshot.pk,
                    "source_sha256": snapshot.source.sha256, "sheet_index": ref["sheet_index"],
                    "coordinate": ref["coordinate"]}
            if item not in allowed:
                allowed.append(item)
    return sorted(allowed, key=lambda r: (r["sheet_index"], r["coordinate"]))


def save_owner_customer_profile_evidence(user, customer_id, event_id, *, dimension, signal, basis,
                                         note, status, stance, source_fields, request_key, expected_revision):
    _require_owner(user)
    if (dimension not in PROFILE_DIMENSIONS or signal not in PROFILE_DIMENSIONS.get(dimension, ())
            or basis not in PROFILE_BASES or status not in PROFILE_STATUSES
            or stance not in {"supports", "contradicts", "unclear"}):
        raise CustomerEvidenceError("invalid_customer_profile_evidence")
    if status == OwnerCustomerProfileEvidence.Status.CONFIRMED and basis == OwnerCustomerProfileEvidence.Basis.ASSISTANT_INFERRED:
        raise CustomerEvidenceError("inference_requires_owner_correction")
    if (not isinstance(note, str) or len(note) > 500 or any(ord(c) < 32 and c not in "\n\t\r" for c in note)
            or "@" in note or re.search(r"(?:\+?\d[\d ()-]{7,}\d)", note)
            or not isinstance(source_fields, list) or not source_fields or len(source_fields) > 8
            or any(name not in REVIEWABLE_FIELDS for name in source_fields)
            or not re.fullmatch(r"[a-f0-9]{32,64}", str(request_key))
            or type(expected_revision) is not int or expected_revision < 0):
        raise CustomerEvidenceError("invalid_customer_profile_evidence")
    customer = Customer.objects.filter(pk=customer_id, merged_into__isnull=True).first()
    if customer is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    with transaction.atomic():
        Customer.objects.select_for_update().get(pk=customer.pk)
        event, candidate, workbook, mapping, snapshot, _ = _owned_profile_source(user.pk, customer_id, event_id)
        provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
        payload_fields = candidate.typed_payload.get("fields", {}) if isinstance(candidate.typed_payload, dict) else {}
        for field in sorted(set(source_fields)):
            refs = provenance.get(field)
            values = payload_fields.get(field) if isinstance(payload_fields, dict) else None
            if (not isinstance(refs, list) or not isinstance(values, list) or len(values) != 1
                    or not isinstance(values[0], dict) or values[0].get("state") != "present"
                    or "value" not in values[0]):
                raise CustomerEvidenceError("customer_source_unavailable", 409)
        selected = _profile_refs_for_fields(candidate, snapshot, sorted(set(source_fields)))
        if not selected:
            raise CustomerEvidenceError("customer_source_unavailable", 409)
        digest = hashlib.sha256(json.dumps({
            "event": event_id, "dimension": dimension, "signal": signal, "basis": basis,
            "note": note.strip(), "status": status, "stance": stance, "refs": selected,
            "fields": sorted(set(source_fields)), "expected": expected_revision,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prior = OwnerCustomerProfileEvidence.objects.filter(owner=user, request_key=request_key).first()
        if prior:
            if prior.payload_digest != digest:
                raise CustomerEvidenceError("customer_profile_request_reused", 409)
            return prior
        latest = OwnerCustomerProfileEvidence.objects.filter(
            owner=user, event=event, dimension=dimension, signal=signal,
        ).order_by("-revision").first()
        current_revision = latest.revision if latest else 0
        if current_revision != expected_revision:
            raise CustomerEvidenceError("customer_profile_changed", 409)
        try:
            with transaction.atomic():
                return OwnerCustomerProfileEvidence.objects.create(
                    owner=user, customer=customer, event=event, source_candidate=candidate, workbook=workbook,
                    source_mapping=mapping, source_snapshot=snapshot, source_sha256=candidate.source_sha256,
                    source_row_refs=selected, selected_fields=sorted(set(source_fields)), occurred_on=event.occurred_on,
                    order_reference=_validated_field_value(candidate, snapshot, "document_reference")
                        if event.event_type == CustomerEvent.Kind.ORDER else "",
                    stance=stance, dimension=dimension, signal=signal, basis=basis,
                    note=note.strip(), status=status, request_key=request_key, payload_digest=digest,
                    revision=current_revision + 1,
                )
        except IntegrityError as exc:
            prior = OwnerCustomerProfileEvidence.objects.filter(owner=user, request_key=request_key).first()
            if prior and prior.payload_digest == digest:
                return prior
            raise CustomerEvidenceError("customer_profile_request_reused", 409) from exc


def _price_unit_groups(provenance):
    # Use the validated field order for display only. The stored review uses sorted, unique row refs.
    prices, units = provenance.get("unit_price"), provenance.get("unit")
    if not prices or not units or len(prices) == len(units) == 1:
        return []
    return [
        {"label": FIELD_LABELS[field],
         "cells": [f"{ref['sheet_index']}:{ref['coordinate']}" for ref in provenance[field]]}
        for field in ("unit_price", "unit", "quantity", "currency", "amount") if provenance.get(field)
    ]


def owner_inquiry_page(user, customer_id, number):
    _require_owner(user)
    # Scope both the count and the slice to current handoffs before reading individual proofs.
    eligible_ids = _owner_events(user.pk, customer_id).values_list("pk", flat=True)
    return Paginator(eligible_ids, 100).page(number)


def owner_customer_evidence_context(user, customer_id, *, inquiry_page=1):
    page = owner_inquiry_page(user, customer_id, inquiry_page)
    inquiries = []
    if len(page) == 1:
        source_memo = {}
        try:
            source_memo[page[0]] = _owned_inquiry_source(user.pk, customer_id, page[0])
        except CustomerEvidenceError:
            pass
    else:
        events = _owner_events(user.pk, customer_id).filter(pk__in=list(page))
        source_memo = _read_bindings(user.pk, events)
    for event_id in page:
        if event_id not in source_memo:
            continue
        event, candidate, workbook, mapping, snapshot, refs = source_memo[event_id]
        inquiries.append({
            "id": event.pk,
            "occurred_on": event.occurred_on,
            "snapshot_id": snapshot.pk,
            "source_sha256": candidate.source_sha256,
            "mapping_revision": mapping.revision,
            "row_refs": refs,
            "workbook_id": workbook.pk,
            "price_unit_groups": _price_unit_groups(candidate.provenance),
        })
    latest_assessment = OwnerInquiryAssessment.objects.filter(
        owner=user, event_id=OuterRef("event_id"),
    ).order_by("-created_at", "pk").values("pk")[:1]
    saved_assessments = {
        row.event_id: row for row in OwnerInquiryAssessment.objects.filter(
            owner=user, event_id__in=source_memo, pk=Subquery(latest_assessment),
        ) if row.source_binding == _inquiry_source_binding(source_memo[row.event_id])
    }
    for inquiry in inquiries:
        inquiry["saved_assessment"] = saved_assessments.get(inquiry["id"])
    reviews = list(OwnerCustomerEvidenceReview.objects.filter(
        owner=user, customer_id=customer_id,
    ).select_related("event", "source_snapshot").order_by("-created_at", "id")[:50])
    owner_followups = list(OwnerCustomerInquiryFollowup.objects.filter(
        review__owner=user, review__customer_id=customer_id,
    ).select_related("review", "review__event").order_by("-created_at", "id")[:50])
    # A reminder can outlive its review window. Validate its source without
    # admitting that event to the current page's quote or follow-up choices.
    reviewed_ids = {row.event_id for row in reviews}
    action_ids = set(source_memo) | reviewed_ids
    missing = (reviewed_ids | {row.review.event_id for row in owner_followups}) - source_memo.keys()
    if missing:
        events = _owner_events(user.pk, customer_id).filter(pk__in=missing)
        source_memo.update(_read_bindings(user.pk, events))
        owner_followups = [row for row in owner_followups if row.review.event_id in source_memo]
    # Keep recent history bounded. A different inquiry's revisions must not crowd out
    # the current decision for an inquiry already on this page.
    latest_review = OwnerCustomerEvidenceReview.objects.filter(
        owner=user, event_id=OuterRef("event_id"),
    ).order_by("-revision").values("pk")[:1]
    current_reviews = OwnerCustomerEvidenceReview.objects.filter(
        owner=user, customer_id=customer_id, pk=Subquery(latest_review),
        event_id__in=action_ids.intersection(source_memo),
    ).select_related("event", "internal_followup").order_by("-created_at", "id")
    recent_ids = {review.pk for review in reviews}
    recent_reminders = {row.review_id for row in owner_followups}
    earlier = {}
    can_quote = capability_policy(user)["quotation_data"]
    quote_ready_reviews = []
    eligible_followup_reviews = []
    for review in current_reviews:
        try:
            _review_source_is_current(user, review, source_memo)
        except CustomerEvidenceError:
            continue
        if review.pk not in recent_ids:
            review.reviewed_labels = [FIELD_LABELS[k] for k in review.reviewed_fields if k in FIELD_LABELS]
            review.unsupported_labels = [FIELD_LABELS[k] for k in review.unsupported_fields if k in FIELD_LABELS]
            earlier[review.event_id] = review
        if can_quote and review.assessment == OwnerCustomerEvidenceReview.Assessment.QUOTE_READY:
            quote_ready_reviews.append(review)
        elif review.assessment == OwnerCustomerEvidenceReview.Assessment.NEEDS_INFORMATION:
            reminder = getattr(review, "internal_followup", None)
            if reminder is None:
                eligible_followup_reviews.append(review)
            elif reminder.status == OwnerCustomerInquiryFollowup.Status.OPEN and review.pk not in recent_reminders:
                owner_followups.append(reminder)
    for inquiry in inquiries:
        inquiry["earlier_review"] = earlier.get(inquiry["id"])
    return {
        "owner_inquiry_page": page,
        "owner_inquiries": inquiries,
        "owner_evidence_reviews": reviews,
        "owner_quote_ready_inquiry_reviews": quote_ready_reviews,
        "owner_inquiry_followup_reviews": eligible_followup_reviews,
        "owner_inquiry_followups": owner_customer_inquiry_followups(
            user, customer_id, source_memo=source_memo, rows=owner_followups,
        ),
        "owner_review_fields": [{"name": key, "label": label} for key, label in FIELD_LABELS.items()],
    }


def save_owner_customer_review(user, customer_id, event_id, *, reviewed_fields, unsupported_fields,
                               assessment, note):
    _require_owner(user)
    if (not isinstance(reviewed_fields, list) or not isinstance(unsupported_fields, list)
            or any(not isinstance(field, str) for field in reviewed_fields + unsupported_fields)
            or len(reviewed_fields) > len(REVIEWABLE_FIELDS) or len(unsupported_fields) > len(REVIEWABLE_FIELDS)
            or len(set(reviewed_fields)) != len(reviewed_fields)
            or len(set(unsupported_fields)) != len(unsupported_fields)
            or not set(reviewed_fields) <= REVIEWABLE_FIELDS
            or not set(unsupported_fields) <= REVIEWABLE_FIELDS
            or not set(unsupported_fields) <= set(reviewed_fields)):
        raise CustomerEvidenceError("invalid_customer_review")
    if assessment not in ASSESSMENTS:
        raise CustomerEvidenceError("invalid_customer_review")
    if (not isinstance(note, str) or len(note) > 2000
            or any(ord(char) < 32 and char not in "\n\t\r" for char in note)):
        raise CustomerEvidenceError("invalid_customer_review")
    if not reviewed_fields:
        raise CustomerEvidenceError("customer_review_fields_required")
    customer = Customer.objects.filter(pk=customer_id, merged_into__isnull=True).first()
    if customer is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    with transaction.atomic():
        Customer.objects.select_for_update().get(pk=customer.pk)
        event, candidate, workbook, mapping, snapshot, row_refs = _owned_inquiry_source(
            user.pk, customer.pk, event_id,
        )
        latest = OwnerCustomerEvidenceReview.objects.filter(owner=user, event=event).aggregate(
            revision=Max("revision"),
        )["revision"] or 0
        return OwnerCustomerEvidenceReview.objects.create(
            owner=user, customer=customer, event=event, source_candidate=candidate,
            workbook=workbook, source_mapping=mapping, source_snapshot=snapshot,
            source_sha256=candidate.source_sha256, source_row_refs=row_refs,
            reviewed_fields=sorted(reviewed_fields), unsupported_fields=sorted(unsupported_fields),
            assessment=assessment, note=note.strip(), revision=latest + 1,
        )


def _review_source_is_current(user, review, source_memo=None):
    source_memo = source_memo if source_memo is not None else {}
    binding = source_memo.get(review.event_id)
    if binding is None:
        binding = _owned_inquiry_source(user.pk, review.customer_id, review.event_id)
        source_memo[review.event_id] = binding
    event, candidate, workbook, mapping, snapshot, row_refs = binding
    if (event.pk != review.event_id or candidate.pk != review.source_candidate_id
            or workbook.pk != review.workbook_id or mapping.pk != review.source_mapping_id
            or snapshot.pk != review.source_snapshot_id
            or candidate.source_sha256 != review.source_sha256 or row_refs != review.source_row_refs):
        raise CustomerEvidenceError("customer_source_unavailable", 409)
    return event


def _latest_owner_reviews_by_event(user, event_ids):
    if not event_ids:
        return {}
    return {item["event_id"]: item["revision"] for item in OwnerCustomerEvidenceReview.objects.filter(
        owner=user, event_id__in=event_ids,
    ).values("event_id").annotate(revision=Max("revision"))}


def _latest_owner_review(user, event_id):
    return OwnerCustomerEvidenceReview.objects.filter(owner=user, event_id=event_id).order_by(
        "-revision", "-created_at", "-id",
    ).first()


def owner_inquiry_quote_seed(user, customer_id, event_id, review_id):
    """Return a current, latest quote-ready review and only its explicitly reviewed safe labels."""
    _require_owner(user)
    if not capability_policy(user)["quotation_data"]:
        raise PermissionDenied
    customer = Customer.objects.filter(pk=customer_id, merged_into__isnull=True).first()
    if customer is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    review = OwnerCustomerEvidenceReview.objects.select_related("event", "source_candidate__mapping_revision__snapshot__source").filter(
        pk=review_id, owner=user, customer=customer, event_id=event_id,
    ).first()
    if review is None:
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    latest = _latest_owner_review(user, review.event_id)
    if (latest is None or latest.pk != review.pk
            or review.assessment != OwnerCustomerEvidenceReview.Assessment.QUOTE_READY):
        raise CustomerEvidenceError("customer_quote_review_stale", 409)
    event = _review_source_is_current(user, review)
    candidate = review.source_candidate
    provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
    payload = candidate.typed_payload if isinstance(candidate.typed_payload, dict) else {}
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    supported = set(review.reviewed_fields) - set(review.unsupported_fields)
    prefill = {}
    source_fields = {}
    field_targets = {"party_text": "customer_label", "item_description": "item_label", "unit": "quote_unit"}

    def source_refs(field):
        refs = provenance.get(field)
        if not isinstance(refs, list) or not refs:
            return None
        concrete = []
        for ref in refs:
            if (not isinstance(ref, dict) or ref.get("source_id") != review.source_snapshot.source_id
                    or ref.get("snapshot_id") != review.source_snapshot_id
                    or ref.get("source_sha256") != review.source_sha256
                    or type(ref.get("sheet_index")) is not int or ref["sheet_index"] < 1
                    or not isinstance(ref.get("coordinate"), str)
                    or not COORDINATE.fullmatch(ref["coordinate"])):
                raise CustomerEvidenceError("customer_source_unavailable", 409)
            concrete.append({
                "source_id": str(ref["source_id"]), "snapshot_id": str(ref["snapshot_id"]),
                "source_sha256": ref["source_sha256"], "sheet_index": ref["sheet_index"],
                "coordinate": ref["coordinate"],
            })
        return concrete

    for source_field, target in field_targets.items():
        if source_field not in supported:
            continue
        values = fields.get(source_field)
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            continue
        value = values[0].get("value")
        if values[0].get("state") != "present" or values[0].get("type") != "text" or not isinstance(value, str):
            continue
        value = value.strip()
        if not value or any(ord(ch) < 32 for ch in value):
            continue
        if source_field == "party_text" and ("@" in value or re.search(r"(?:\+?\d[\d ()-]{7,}\d)", value)):
            continue
        if len(value) > {"customer_label": 160, "item_label": 200, "quote_unit": 80}[target]:
            continue
        refs = source_refs(source_field)
        if not refs:
            continue
        prefill[target] = value
        source_fields[source_field] = refs
    if "quantity" in supported and "unit" in supported and "quote_unit" in prefill:
        values = fields.get("quantity")
        if isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict):
            value = values[0].get("value")
            if (values[0].get("state") == "present" and values[0].get("type") == "decimal"
                    and isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)):
                try:
                    quantity = Decimal(value)
                except InvalidOperation:
                    quantity = Decimal(0)
                if (quantity.is_finite() and 0 < quantity <= Decimal("1000000000000")
                        and quantity.as_tuple().exponent >= -8):
                    refs = source_refs("quantity")
                    if refs:
                        prefill["quantity_1"] = value
                        source_fields["quantity"] = refs
    origin = {
        "type": "owner_customer_inquiry_review.v1",
        "owner_id": str(user.pk), "customer_id": str(customer.pk), "event_id": str(event.pk),
        "review_id": str(review.pk), "review_revision": review.revision,
        "source_candidate_id": str(candidate.pk), "workbook_id": str(review.workbook_id),
        "mapping_id": str(review.source_mapping_id), "mapping_revision": review.source_mapping.revision,
        "snapshot_id": str(review.source_snapshot_id), "source_sha256": review.source_sha256,
        "field_sources": source_fields,
    }
    return origin, prefill, review


def verify_owner_inquiry_quote_source(user, source):
    """Recheck a signed inquiry source against the latest owner review and exact workbook handoff."""
    if (not isinstance(source, dict) or source.get("type") != "owner_customer_inquiry_review.v1"
            or source.get("owner_id") != str(user.pk)):
        raise CustomerEvidenceError("customer_quote_source_invalid", 409)
    origin, _prefill, _review = owner_inquiry_quote_seed(
        user, source.get("customer_id"), source.get("event_id"), source.get("review_id"),
    )
    if origin != source:
        raise CustomerEvidenceError("customer_quote_source_changed", 409)
    return origin


def owner_customer_inquiry_followups(user, customer_id, *, source_memo=None, latest_by_event=None, rows=None):
    """Return only this owner's reminders whose linked workbook source still validates."""
    _require_owner(user)
    result = []
    source_memo = source_memo if source_memo is not None else {}
    if rows is None:
        rows = OwnerCustomerInquiryFollowup.objects.filter(
            review__owner=user, review__customer_id=customer_id,
        ).select_related("review", "review__event").order_by("-created_at", "id")[:50]
    if latest_by_event is None:
        latest_by_event = _latest_owner_reviews_by_event(user, {row.review.event_id for row in rows})
    for row in rows:
        try:
            _review_source_is_current(user, row.review, source_memo)
        except CustomerEvidenceError:
            continue
        latest = latest_by_event.get(row.review.event_id)
        row.is_stale = (row.status == OwnerCustomerInquiryFollowup.Status.OPEN
                        and (latest != row.review.revision
                             or row.review.assessment != OwnerCustomerEvidenceReview.Assessment.NEEDS_INFORMATION))
        result.append(row)
    return result


def create_owner_customer_inquiry_followup(user, customer_id, review_id, reminder_text, due_on=None):
    _require_owner(user)
    try:
        review_id = UUID(str(review_id))
    except (TypeError, ValueError, AttributeError):
        raise CustomerEvidenceError("invalid_customer_followup") from None
    if (not isinstance(reminder_text, str) or not reminder_text.strip() or len(reminder_text.strip()) > 500
            or any(ord(char) < 32 for char in reminder_text.strip())):
        raise CustomerEvidenceError("invalid_customer_followup")
    if due_on is not None and not isinstance(due_on, date):
        raise CustomerEvidenceError("invalid_customer_followup")
    with transaction.atomic():
        customer = Customer.objects.select_for_update().filter(
            pk=customer_id, merged_into__isnull=True,
        ).first()
        if customer is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        review = OwnerCustomerEvidenceReview.objects.select_for_update().filter(
            pk=review_id, owner=user, customer=customer,
        ).first()
        if review is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        _review_source_is_current(user, review)
        latest = _latest_owner_review(user, review.event_id)
        if (latest is None or latest.pk != review.pk
                or review.assessment != OwnerCustomerEvidenceReview.Assessment.NEEDS_INFORMATION):
            raise CustomerEvidenceError("customer_followup_stale", 409)
        row, created = OwnerCustomerInquiryFollowup.objects.get_or_create(
            review=review,
            defaults={"reminder_text": reminder_text.strip(), "due_on": due_on},
        )
        if not created and (row.reminder_text != reminder_text.strip() or row.due_on != due_on):
            raise CustomerEvidenceError("customer_followup_changed", 409)
        return row


def transition_owner_customer_inquiry_followup(user, customer_id, followup_id, expected_status, decision):
    _require_owner(user)
    try:
        followup_id = UUID(str(followup_id))
    except (TypeError, ValueError, AttributeError):
        raise CustomerEvidenceError("invalid_customer_followup_transition", 409) from None
    allowed = {OwnerCustomerInquiryFollowup.Status.OPEN: {"complete", "dismiss"}}
    if decision not in {"complete", "dismiss"}:
        raise CustomerEvidenceError("invalid_customer_followup_transition", 409)
    with transaction.atomic():
        reference = OwnerCustomerInquiryFollowup.objects.filter(
            pk=followup_id, review__owner=user, review__customer_id=customer_id,
        ).values("review__customer_id").first()
        if reference is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        customer = Customer.objects.select_for_update().filter(
            pk=reference["review__customer_id"], merged_into__isnull=True,
        ).first()
        if customer is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        row = OwnerCustomerInquiryFollowup.objects.select_for_update().select_related("review").filter(
            pk=followup_id, review__owner=user, review__customer=customer,
        ).first()
        if row is None:
            raise CustomerEvidenceError("customer_inquiry_not_found", 404)
        _review_source_is_current(user, row.review)
        latest = _latest_owner_review(user, row.review.event_id)
        if (latest is None or latest.pk != row.review_id
                or row.review.assessment != OwnerCustomerEvidenceReview.Assessment.NEEDS_INFORMATION):
            raise CustomerEvidenceError("customer_followup_stale", 409)
        if row.status != expected_status:
            raise CustomerEvidenceError("customer_followup_changed", 409)
        if decision not in allowed.get(row.status, set()):
            raise CustomerEvidenceError("invalid_customer_followup_transition", 409)
        row.status = (OwnerCustomerInquiryFollowup.Status.COMPLETED if decision == "complete"
                      else OwnerCustomerInquiryFollowup.Status.DISMISSED)
        row.decided_at = timezone.now()
        row.save(update_fields=["status", "decided_at", "updated_at"])
        return row
