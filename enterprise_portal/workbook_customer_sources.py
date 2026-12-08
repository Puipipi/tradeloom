"""Bridge explicitly selected private workbook data into the customer review queue."""
from urllib.parse import urlencode

from django.db.models import F, OuterRef, Q, Subquery
from django.urls import reverse

from workbench.customers.service import CustomerError, normalize_party_text
from workbench.intake.mapping import build_mapping, fingerprint
from workbench.intake.schemas import MappingError, SCHEMA_VERSION
from workbench.models import IntakeCandidate, IntakeMappingRevision, WorkbookSnapshot

from .models import WorkbookCustomerCandidate, WorkbookFieldMapping


COMMERCIAL = "commercial_source"
PRIVATE = IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE


def customer_party(payload):
    fields = payload.get("fields") if isinstance(payload, dict) else None
    values = fields.get("party_text") if isinstance(fields, dict) else None
    if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
        raise CustomerError("invalid_party_text")
    item = values[0]
    if set(item) != {"state", "type", "value"} or item["state"] != "present" or item["type"] != "text":
        raise CustomerError("invalid_party_text")
    value = item["value"]
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise CustomerError("invalid_party_text")
    return normalize_party_text(value)


def _commercial_role(payload):
    semantics = payload.get("semantics") if isinstance(payload, dict) else None
    return semantics.get("commercial_role") if isinstance(semantics, dict) else None


def _is_procurement_candidate(payload):
    return _commercial_role(payload) == "procurement"


def _has_confirmed_customer_role(payload):
    return _commercial_role(payload) == "sales_or_pricing"


def can_send(candidate):
    if candidate is None or not _has_confirmed_customer_role(candidate.typed_payload):
        return False
    try:
        customer_party(candidate.typed_payload)
    except CustomerError:
        return False
    return True


def send_to_customers(record, snapshot, mapping, source):
    """Caller holds the workbook lock and has checked owner, CSRF and latest version."""
    locked_snapshot = WorkbookSnapshot.objects.select_for_update(of=("self",)).select_related("source").get(pk=snapshot.pk)
    if locked_snapshot.status != "ready" or locked_snapshot.source_id != record.source_id or mapping.snapshot_id != locked_snapshot.pk:
        raise MappingError("customer_source_changed")
    body = mapping.mapping
    digest = locked_snapshot.source.sha256
    if (body.get("source_sha256") != digest
            or fingerprint({key: value for key, value in body.items() if key != "expected_revision"}) != mapping.mapping_sha256):
        raise MappingError("customer_source_changed")
    payload, provenance = build_mapping(locked_snapshot, body)
    if payload != source.typed_payload or provenance != source.provenance:
        raise MappingError("customer_source_changed")
    if _is_procurement_candidate(source.typed_payload):
        raise MappingError("procurement_not_customer")
    link = WorkbookCustomerCandidate.objects.filter(source=source).first()
    if link is not None:
        if not IntakeCandidate.objects.filter(customer_eligibility(record.owner_id), pk=link.candidate_id).exists():
            raise MappingError("customer_source_changed")
        return link
    if not _has_confirmed_customer_role(source.typed_payload):
        raise MappingError("customer_role_unconfirmed")
    if not can_send(source):
        raise MappingError("customer_party_missing")

    mappings = IntakeMappingRevision.objects.filter(snapshot=locked_snapshot, candidate_type=PRIVATE)
    latest_private = mappings.order_by("-revision").values_list("revision", flat=True).first() or 0
    key = f"enterprise:customer-source:{source.pk}"
    compatible = mappings.create(
        snapshot=locked_snapshot, candidate_type=PRIVATE, source_sha256=digest,
        schema_version=SCHEMA_VERSION, revision=latest_private + 1,
        mapping=body, mapping_sha256=mapping.mapping_sha256, idempotency_key=key, actor=PRIVATE,
    )
    candidate = IntakeCandidate.objects.create(
        mapping_revision=compatible, source_sha256=digest, candidate_type=PRIVATE,
        schema_version=SCHEMA_VERSION, typed_payload=payload, provenance=provenance,
        idempotency_key=key, actor=PRIVATE,
    )
    return WorkbookCustomerCandidate.objects.create(source=source, candidate=candidate)


def customer_eligibility(owner_id):
    """Legacy latest is per snapshot; private latest is per actual workbook receipt."""
    latest_legacy = IntakeMappingRevision.objects.filter(
        snapshot_id=OuterRef("mapping_revision__snapshot_id"), candidate_type=COMMERCIAL,
    ).order_by("-revision").values("pk")[:1]
    latest_workbook = WorkbookFieldMapping.objects.filter(
        workbook_id=OuterRef("workbook_customer_handoff__source__mapping__workbook_id"), candidate_type=COMMERCIAL,
    ).order_by("-revision").values("pk")[:1]
    return Q(candidate_type=COMMERCIAL, mapping_revision__candidate_type=COMMERCIAL,
             mapping_revision_id=Subquery(latest_legacy)) | Q(
        candidate_type=PRIVATE, mapping_revision__candidate_type=PRIVATE,
        workbook_customer_handoff__source__mapping__candidate_type=COMMERCIAL,
        workbook_customer_handoff__source__mapping__workbook__owner_id=owner_id,
        workbook_customer_handoff__source__mapping_id=Subquery(latest_workbook),
        mapping_revision__snapshot_id=F("workbook_customer_handoff__source__mapping__snapshot_id"),
        mapping_revision__snapshot__source_id=F("workbook_customer_handoff__source__mapping__workbook__source_id"),
        mapping_revision__mapping_sha256=F("workbook_customer_handoff__source__mapping__mapping_sha256"),
        mapping_revision__mapping=F("workbook_customer_handoff__source__mapping__mapping"),
        typed_payload=F("workbook_customer_handoff__source__typed_payload"),
        provenance=F("workbook_customer_handoff__source__provenance"),
    )


def source_url(candidate_id):
    link = WorkbookCustomerCandidate.objects.filter(candidate_id=candidate_id).values(
        "source__mapping__workbook_id", "source__mapping__revision",
    ).first()
    if link is None:
        return ""
    return reverse("enterprise-workbench-source-detail", args=[link["source__mapping__workbook_id"]]) + "?" + urlencode({
        "tab": "fields", "type": COMMERCIAL, "mapping": link["source__mapping__revision"],
    })
