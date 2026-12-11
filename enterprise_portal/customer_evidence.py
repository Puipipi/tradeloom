"""Owner-only review records tied to an explicitly handed-off workbook source."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from workbench.models import Customer, CustomerAlias, CustomerEvent, IntakeCandidate

from .models import (
    OwnerCustomerEvidenceReview, OwnerCustomerInquiryFollowup, WorkbookCustomerCandidate, WorkbookImport,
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


def _owned_inquiry_source(owner_id, customer_id, event_id):
    if not CUSTOMER_ID.fullmatch(str(customer_id)) or not CUSTOMER_ID.fullmatch(str(event_id)):
        raise CustomerEvidenceError("customer_inquiry_not_found", 404)
    event = CustomerEvent.objects.select_related("alias", "source_candidate__mapping_revision__snapshot__source").filter(
        pk=event_id,
        customer_id=customer_id,
        event_type=CustomerEvent.Kind.INQUIRY,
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


def owner_customer_evidence_context(user, customer_id):
    _require_owner(user)
    eligible_ids = list(CustomerEvent.objects.filter(
        customer_id=customer_id,
        event_type=CustomerEvent.Kind.INQUIRY,
        alias__decision=CustomerAlias.Decision.CONFIRMED,
        alias__customer_id=customer_id,
        source_candidate__candidate_type=PRIVATE,
    ).values_list("pk", flat=True)[:100])
    inquiries = []
    source_memo = {}
    for event_id in eligible_ids:
        try:
            event, candidate, workbook, mapping, snapshot, refs = _owned_inquiry_source(
                user.pk, customer_id, event_id,
            )
            source_memo[event_id] = (event, candidate, workbook, mapping, snapshot, refs)
        except CustomerEvidenceError:
            continue
        inquiries.append({
            "id": event.pk,
            "occurred_on": event.occurred_on,
            "snapshot_id": snapshot.pk,
            "source_sha256": candidate.source_sha256,
            "mapping_revision": mapping.revision,
            "row_refs": refs,
        })
    reviews = list(OwnerCustomerEvidenceReview.objects.filter(
        owner=user, customer_id=customer_id,
    ).select_related("event", "source_snapshot").order_by("-created_at", "id")[:50])
    owner_followups = list(OwnerCustomerInquiryFollowup.objects.filter(
        review__owner=user, review__customer_id=customer_id,
    ).select_related("review", "review__event").order_by("-created_at", "id")[:50])
    event_ids = {review.event_id for review in reviews} | {row.review.event_id for row in owner_followups}
    latest_by_event = _latest_owner_reviews_by_event(user, event_ids)
    quote_ready_reviews = []
    if capability_policy(user)["quotation_data"]:
        for review in reviews:
            if (latest_by_event.get(review.event_id) != review.revision
                    or review.assessment != OwnerCustomerEvidenceReview.Assessment.QUOTE_READY):
                continue
            try:
                _review_source_is_current(user, review, source_memo)
            except CustomerEvidenceError:
                continue
            quote_ready_reviews.append(review)
    reminder_review_ids = set(OwnerCustomerInquiryFollowup.objects.filter(
        review_id__in=[review.pk for review in reviews],
    ).values_list("review_id", flat=True))
    eligible_followup_reviews = []
    for review in reviews:
        latest = latest_by_event.get(review.event_id)
        if (review.pk not in reminder_review_ids and latest == review.revision
                and review.assessment == OwnerCustomerEvidenceReview.Assessment.NEEDS_INFORMATION):
            try:
                _review_source_is_current(user, review, source_memo)
            except CustomerEvidenceError:
                continue
            eligible_followup_reviews.append(review)
    return {
        "owner_inquiries": inquiries,
        "owner_evidence_reviews": reviews,
        "owner_quote_ready_inquiry_reviews": quote_ready_reviews,
        "owner_inquiry_followup_reviews": eligible_followup_reviews,
        "owner_inquiry_followups": owner_customer_inquiry_followups(
            user, customer_id, source_memo=source_memo, latest_by_event=latest_by_event,
            rows=owner_followups,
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
    for row in rows:
        try:
            _review_source_is_current(user, row.review, source_memo)
        except CustomerEvidenceError:
            continue
        latest = latest_by_event.get(row.review.event_id) if latest_by_event is not None else _latest_owner_review(
            user, row.review.event_id,
        )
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
