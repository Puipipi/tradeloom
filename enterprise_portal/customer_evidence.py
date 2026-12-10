"""Owner-only review records tied to an explicitly handed-off workbook source."""
import re

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max

from workbench.models import Customer, CustomerAlias, CustomerEvent, IntakeCandidate

from .models import OwnerCustomerEvidenceReview, WorkbookCustomerCandidate, WorkbookImport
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
    for event_id in eligible_ids:
        try:
            event, candidate, workbook, mapping, snapshot, refs = _owned_inquiry_source(
                user.pk, customer_id, event_id,
            )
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
    return {
        "owner_inquiries": inquiries,
        "owner_evidence_reviews": reviews,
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
