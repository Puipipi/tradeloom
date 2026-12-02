"""Reviewed customer evidence. Every read is scoped to a canonical customer family."""
from datetime import date
import re
from itertools import islice

from django.db import IntegrityError, transaction
from django.utils import timezone

from workbench.intake.narrative_storage import (
    MAX_EVIDENCE_LINE_SPAN, cleanup_unreferenced_narrative, open_narrative,
    prepare_narrative, store_narrative,
)
from workbench.models import (
    Customer, CustomerAction, CustomerContact, CustomerConversation, CustomerERPBinding, CustomerERPIdentity, CustomerEvent,
    CustomerObservation, CustomerObservationRevision, CustomerPrediction, CustomerMarkScan, CustomerEvidenceMark,
)
from workbench.orders_api import _field_value
from workbench.erpnext.api import _client_from_settings
from workbench.erpnext.client import ErpNextError

from . import chinese_evidence, profile_dimensions
from .service import ACTION_TRANSITIONS, CustomerError, _hash, action_payload, customer_family_ids, evaluate_silence_followup, resolve_customer


def _text(value, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise CustomerError("invalid_profile_text")
    return value.strip()


def _date(value):
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
    except (ValueError, TypeError):
        raise CustomerError("invalid_profile_date") from None
    return parsed


def _within(model, family, **lookup):
    row = model.objects.filter(customer_id__in=family, **lookup).first()
    if row is None:
        raise CustomerError("profile_record_not_found", 404)
    return row


def add_contact(customer_id, name, reference=""):
    customer = resolve_customer(customer_id)
    name = _text(name, 200, True)
    reference = _text(reference, 200)
    if reference:
        row = CustomerContact.objects.filter(customer_id__in=customer_family_ids(customer), reference=reference).first()
        if row is None:
            row, _ = CustomerContact.objects.get_or_create(customer=customer, reference=reference, defaults={"name": name})
        if row.name != name:
            raise CustomerError("contact_reference_conflict", 409)
    else:
        row = CustomerContact.objects.create(customer=customer, name=name)
    return {"id": row.pk, "name": row.name, "reference": row.reference}


def _source_dict(source):
    return {"id": source.pk, "source_id": source.pk, "display_name": source.display_name,
            "line_count": source.line_count, "sha256": source.sha256}


def import_chat(customer_id, upload):
    customer = resolve_customer(customer_id)
    prepared = prepare_narrative(upload)
    storage_key = None
    try:
        with transaction.atomic():
            source, _, storage_key = store_narrative(prepared)
            family = customer_family_ids(customer)
            link = CustomerConversation.objects.filter(customer_id__in=family, source=source).first()
            if link is None:
                link, _ = CustomerConversation.objects.get_or_create(customer=customer, source=source)
            _mark_scan(family, link, prepared["content"].decode("utf8").splitlines())
    except Exception:
        cleanup_unreferenced_narrative(storage_key)
        raise
    return _source_dict(source)


def excerpt(customer_id, source_id, start, end):
    source = _within(CustomerConversation, customer_family_ids(customer_id), source_id=source_id).source
    if (type(start) is not int or type(end) is not int or not 1 <= start <= end <= source.line_count
            or end - start + 1 > MAX_EVIDENCE_LINE_SPAN):
        raise CustomerError("invalid_line_range")
    with open_narrative(source.pk) as stream:
        lines = stream.read().decode("utf-8").splitlines()
    return [{"line": n, "text": lines[n-1]} for n in range(start, end + 1)]


_STAFF_LABELS = {"sales", "salesperson", "seller", "staff", "agent", "销售", "客服", "业务员", "我方", "销售员"}
_TIMESTAMP = re.compile(r"^\[?(\d{4}-\d{2}-\d{2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?\]?\s+")
_SPEAKER = re.compile(r"^(?:\[[^\]]+\]\s*)?([^:：\n]{1,60})[:：]\s*")


def _verify_attribution(family, lines, speaker, role, contact_id, order_id, cited_date):
    contacts = CustomerContact.objects.filter(customer_id__in=family)
    named = {r.pk for r in contacts if speaker.casefold() in (r.name.casefold(), r.reference.casefold())}
    if role == "buyer" and (speaker.casefold() in _STAFF_LABELS or (named and contact_id not in named)):
        raise CustomerError("contradictory_contact")
    passages = []
    for line in lines:
        text = line["text"].strip()
        timestamp = _TIMESTAMP.match(text)
        if timestamp:
            line_date = _date(timestamp[1])
            if cited_date and cited_date != line_date:
                raise CustomerError("contradictory_interaction_date")
            cited_date = line_date
            text = text[timestamp.end():]
        label = _SPEAKER.match(text)
        if label and label[1].strip().casefold() != speaker.casefold():
            raise CustomerError("contradictory_speaker_label")
        passages.append(text)
    if order_id:
        text = "\n".join(passages)
        for event in CustomerEvent.objects.filter(customer_id__in=family, event_type="order").select_related("source_candidate"):
            reference = _field_value(event.source_candidate, "document_reference")
            if (event.pk != order_id and isinstance(reference, str) and reference and
                    re.search(r"(?<![a-zA-Z0-9_-])" + re.escape(reference) + r"(?![a-zA-Z0-9_-])", text, re.I)):
                raise CustomerError("contradictory_order_reference")
    return cited_date


def _multiple_interactions(customer_id, citations):
    passages = {}
    for index, citation in enumerate(citations):
        for previous in citations[:index]:
            if citation["source_id"] == previous["source_id"]:
                if not citation["date"] or not previous["date"] or citation["date"] == previous["date"]:
                    continue
                if citation["end"] < previous["start"] or previous["end"] < citation["start"]:
                    return True
            else:
                if citation["date"] and previous["date"] and citation["date"] != previous["date"]:
                    return True
                keys = [(c["source_id"], c["start"], c["end"]) for c in (citation, previous)]
                for key in keys:
                    if key not in passages:
                        lines = excerpt(customer_id, *key)
                        passages[key] = " ".join(row["text"].strip().casefold() for row in lines)
                if passages[keys[0]] != passages[keys[1]]:
                    return True
    return False


def _citations(customer, source_id, raw, verifying):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 20:
        raise CustomerError("invalid_profile_citations")
    family = customer_family_ids(customer)
    result = []
    for item in raw:
        if not isinstance(item, dict):
            raise CustomerError("invalid_profile_citations")
        sid = _text(item.get("source_id", source_id), 32, True)
        start, end = item.get("start"), item.get("end")
        lines = excerpt(customer.pk, sid, start, end)
        speaker = _text(item.get("speaker", ""), 200)
        role = item.get("role", "other")
        if role not in ("buyer", "staff", "other"):
            raise CustomerError("invalid_speaker_role")
        contact_id = _text(item.get("contact_id") or "", 32)
        order_id = _text(item.get("order_id") or "", 32)
        if contact_id:
            _within(CustomerContact, family, pk=contact_id)
        if role != "buyer" and contact_id:
            raise CustomerError("invalid_buyer_attribution")
        if order_id:
            _within(CustomerEvent, family, pk=order_id, event_type="order")
        if verifying and (not speaker or (role == "buyer" and not contact_id)):
            raise CustomerError("speaker_review_required")
        cited_date = _date(item.get("date"))
        if verifying:
            cited_date = _verify_attribution(family, lines, speaker, role, contact_id, order_id, cited_date)
        signal = item.get("signal", "supporting")
        if signal not in ("supporting", "contrary"):
            raise CustomerError("invalid_citation_signal")
        result.append({"signal":signal, "source_id": sid, "start": start, "end": end, "speaker": speaker, "role": role,
                       "contact_id": contact_id, "order_id": order_id, "date": cited_date.isoformat() if cited_date else ""})
    if source_id not in {c["source_id"] for c in result}:
        raise CustomerError("missing_selected_source")
    return result


def _normalize(customer, source_id, data, verifying=False, retained_marks=()):
    if not isinstance(data, dict):
        raise CustomerError("invalid_profile_observation")
    kind = data.get("kind")
    if kind not in ("explicit", "pattern", "order_feedback", "commitment"):
        raise CustomerError("invalid_observation_kind")
    sentiment = data.get("sentiment", "neutral")
    if sentiment not in ("positive", "negative", "neutral", "mixed"):
        raise CustomerError("invalid_sentiment")
    citations = _citations(customer, source_id, data.get("citations"), verifying)
    marks = _selected_marks(customer, source_id, data.get("mark_ids", []), retained_marks)
    for mark in marks:
        e = mark["evidence"]
        if not any(c["source_id"] == source_id and c["start"] <= e["line"] <= c["end"] and
                   c["speaker"] == mark["speaker"] for c in citations):
            raise CustomerError("mark_citation_mismatch")
        if verifying:
            if mark["role"] == "staff" and kind != "commitment":
                raise CustomerError("buyer_evidence_required")
            # Seller options are embedded in the buyer's selection mark as related
            # context; a reported third party's requirement must stay attributed.
            if mark["details"].get("reported") and mark["decision_maker"] not in str(data.get("statement","")):
                raise CustomerError("reported_decision_maker_required")
    due = _date(data.get("due_on"))
    outstanding = data.get("outstanding", False)
    if type(outstanding) is not bool:
        raise CustomerError("invalid_feedback_state")
    if verifying:
        if kind != "commitment" and any(c["role"] != "buyer" for c in citations):
            raise CustomerError("buyer_evidence_required")
        if len({c["contact_id"] for c in citations if c["contact_id"]}) > 1:
            raise CustomerError("mixed_contact_evidence")
        if kind == "pattern" and not _multiple_interactions(customer.pk, citations):
            raise CustomerError("multiple_interactions_required")
        if kind == "order_feedback" and (any(not c["order_id"] for c in citations)
                                           or len({c["order_id"] for c in citations}) != 1):
            raise CustomerError("order_selection_required")
        if kind == "commitment":
            if not due:
                raise CustomerError("commitment_date_required")
            mentioned_dates = set()
            for c in citations:
                for line in excerpt(customer.pk, c["source_id"], c["start"], c["end"]):
                    message = _TIMESTAMP.sub("", line["text"].strip())
                    mentioned_dates.update(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", message))
            if mentioned_dates and due.isoformat() not in mentioned_dates:
                raise CustomerError("contradictory_commitment_date")
    marked = [m["details"] for m in marks if "dimension" in m["details"]]
    dimension = data.get("dimension", marked[0]["dimension"] if marked else "")
    basis = data.get("basis", marked[0]["basis"] if marked else "assistant_inferred")
    if not isinstance(dimension,str) or (dimension and dimension not in profile_dimensions.DIMENSIONS):
        raise CustomerError("invalid_profile_dimension")
    if not isinstance(basis,str) or basis not in profile_dimensions.BASES:
        raise CustomerError("invalid_profile_basis")
    if verifying and dimension and basis != "assistant_inferred":
        statement = _text(data.get("statement", ""),2000,True)
        supporting = [c for c in citations if c["role"]=="buyer" and c["signal"]=="supporting"]
        direct = [m for m in marks if m["details"].get("dimension")==dimension and m["details"].get("basis")==basis
                  and any(c["source_id"]==m["evidence"]["source_id"] and c["speaker"]==m["speaker"]
                          and c["start"]<=m["evidence"]["line"]<=c["end"] for c in supporting)]
        if not direct:
            # Match a complete assertion. A substring may reverse a negation or
            # detach a quotation from the person to whom it was attributed.
            literal = False
            if not marks and basis == "customer_stated":
                for c in supporting:
                    for line in excerpt(customer.pk,c["source_id"],c["start"],c["end"]):
                        text = line["text"]
                        prefix = chinese_evidence.PREFIX.match(text)
                        if prefix and prefix["speaker"].strip() == c["speaker"]:
                            body = text[prefix.end():].strip().rstrip("。.")
                            literal |= (statement.rstrip("。.")==body and not profile_dimensions.REPORT.search(body)
                                        and not profile_dimensions.QUOTES.search(body) and not re.search(r"[?？]|吗$",body))
            if not literal:
                raise CustomerError("direct_profile_evidence_required")
    return {"dimension":dimension,"basis":basis,"kind": kind, "aspect": _text(data.get("aspect", ""), 120, True),
            "statement": _text(data.get("statement", ""), 2000, True), "sentiment": sentiment,
            "recommendation": _text(data.get("recommendation", ""), 1000),
            "uncertainty": _text(data.get("uncertainty", ""), 1000), "due_on": due.isoformat() if due else "",
            "outstanding": outstanding, "citations": citations, "mark_ids": [m["id"] for m in marks], "marks":marks}


def _observation(row):
    return {**row.data, "id": row.pk, "source_id": row.source_id, "status": row.status,
            "customer_id": row.customer_id}


@transaction.atomic
def propose(customer_id, source_id, data):
    customer = resolve_customer(customer_id)
    data = _normalize(customer, source_id, data)
    # AI wording, advice, and confidence may change on a retry. Evidence
    # location, speaker, observation kind and aspect identify the finding.
    fingerprint = _hash([source_id, data["kind"], data["aspect"].casefold(),
                         sorted((c["source_id"], c["start"], c["end"], c["speaker"].casefold()) for c in data["citations"])])
    if data["mark_ids"]:
        # Keep unchanged findings idempotent across scanner upgrades while the
        # public mark IDs themselves identify one specific scanner generation.
        anchors = []
        for mark in data["marks"]:
            e = mark["evidence"]
            anchors.append(chinese_evidence._key(e["source_id"], e["line"], e["start"], e["end"],
                                                 mark["category"], version=1))
        fingerprint = _hash([fingerprint, sorted(anchors)])
    family = customer_family_ids(customer)
    keys = [_hash([cid, fingerprint]) for cid in family]
    row = CustomerObservation.objects.filter(fingerprint__in=keys).first()
    if row is None:
        row, created = CustomerObservation.objects.get_or_create(fingerprint=_hash([customer.pk, fingerprint]),
            defaults={"customer": customer, "source_id": source_id, "data": data})
        if created:
            CustomerObservationRevision.objects.create(observation=row, status=row.status, data=data)
    return _observation(row)


@transaction.atomic
def review(customer_id, observation_id, data):
    customer = resolve_customer(customer_id)
    row = CustomerObservation.objects.select_for_update().filter(customer_id__in=customer_family_ids(customer), pk=observation_id).first()
    if row is None:
        raise CustomerError("profile_record_not_found", 404)
    if not isinstance(data, dict) or data.get("status") not in ("verified", "rejected"):
        raise CustomerError("invalid_review_status")
    status = data["status"]
    normalized = _normalize(customer, row.source_id, {**row.data, **data}, status == "verified",
                            retained_marks=row.data.get("marks", []))
    if row.data != normalized or row.status != status:
        prior_due = row.data.get("due_on")
        row.data, row.status = normalized, status
        row.save(update_fields=["data", "status", "updated_at"])
        CustomerObservationRevision.objects.create(observation=row, status=status, data=normalized)
        actionable = normalized["kind"] == "commitment" or (normalized["kind"] == "order_feedback" and normalized["outstanding"])
        if status == "verified" and actionable:
            task, created = CustomerAction.objects.get_or_create(observation=row, defaults={
                "customer": customer, "action_type": "follow_up", "suggestion": normalized["recommendation"] or normalized["statement"],
                "due_on": _date(normalized["due_on"]), "owner": _text(data.get("owner", ""), 200)})
            if not created:
                task.suggestion = normalized["recommendation"] or normalized["statement"]
                if prior_due != normalized["due_on"]:
                    task.due_on = _date(normalized["due_on"])
                if task.status == "dismissed" and task.outcome == "依据已由复核人员修订":
                    task.status, task.outcome = "suggested", ""
                task.save(update_fields=["suggestion", "due_on", "status", "outcome", "updated_at"])
        else:
            CustomerAction.objects.filter(observation=row, status__in=["suggested", "accepted"]).update(status="dismissed", outcome="依据已由复核人员修订")
    return _observation(row)


def _task(row):
    inquiry = row.inquiry.data["action"] if row.inquiry_id else None
    citations = row.observation.data["citations"] if row.observation_id else []
    if inquiry:
        citations = [{**c, "char_start":c["start"], "char_end":c["end"], "start":c["line"], "end":c["line"]}
                     for c in inquiry["citations"]]
    return {**action_payload(row), "owner": row.owner, "outcome": row.outcome or row.note, "observation_id": row.observation_id,
            "reason": inquiry["reason"] if inquiry else row.observation.data["statement"] if row.observation_id else row.suggestion,
            "citations": citations, "inquiry_id":row.inquiry_id, "window":inquiry["window"] if inquiry else "",
            "order_event_id": row.episode, "allowed_statuses": [row.status, *ACTION_TRANSITIONS[row.status]]}


@transaction.atomic
def update_task(customer_id, task_id, data):
    row = CustomerAction.objects.select_for_update().filter(customer_id__in=customer_family_ids(customer_id), pk=task_id).first()
    if row is None:
        raise CustomerError("profile_record_not_found", 404)
    if not isinstance(data, dict):
        raise CustomerError("invalid_followup_update")
    status = data.get("status", row.status)
    if status not in CustomerAction.Status.values:
        raise CustomerError("invalid_followup_status")
    if status != row.status and status not in ACTION_TRANSITIONS[row.status]:
        code = "followup_already_closed" if row.status in ("completed", "dismissed") else "invalid_action_transition"
        raise CustomerError(code, 409)
    row.owner = _text(data.get("owner", row.owner), 200)
    row.outcome = _text(data.get("outcome", row.outcome), 1000)
    if "due_on" in data:
        row.due_on = _date(data["due_on"])
    if row.status != status:
        row.status, row.decided_at = status, timezone.now()
    row.save()
    return _task(row)


def auto_followup(customer_id, as_of=None):
    customer = resolve_customer(customer_id)
    family = customer_family_ids(customer)
    today = as_of or timezone.localdate()
    orders = CustomerEvent.objects.filter(customer_id__in=family, event_type="order", occurred_on__lte=today)
    count = orders.count()
    if count < 3:
        return
    prior = CustomerPrediction.objects.filter(customer=customer, predicted_on=today, rule_id="customer_silence_followup")
    if prior.filter(input_snapshot__metrics__silence_days__coverage__order_count=count).exists():
        return
    evaluate_silence_followup(customer.pk, today)


def bind_erp_order(customer_id, order_id):
    """Confirm an order against the exact ERP primary key and its Customer link."""
    customer = resolve_customer(customer_id)
    family = customer_family_ids(customer)
    event = _within(CustomerEvent, family, pk=order_id, event_type="order")
    reference = _field_value(event.source_candidate, "document_reference")
    if not isinstance(reference, str) or not reference.strip():
        raise CustomerError("missing_order_reference")
    try:
        client = _client_from_settings()
        if client is None:
            raise CustomerError("erpnext_not_configured", 409)
        order = client.get_record("Sales Order", reference)
        customer_name = order.data.get("customer")
        if not isinstance(customer_name, str) or not customer_name:
            raise CustomerError("missing_erp_customer")
        party = client.get_record("Customer", customer_name)
    except ErpNextError as exc:
        raise CustomerError("erpnext_" + exc.code, 409) from exc
    for record, kind, key in [(order, "Sales Order", reference), (party, "Customer", customer_name)]:
        if (record.doctype != kind or record.data.get("name") != key or
                record.external_ref.get("name") != key or record.external_ref.get("doctype") != kind):
            raise CustomerError("erpnext_reference_mismatch", 409)
    instance = party.external_ref.get("instance_id")
    if not instance or order.external_ref.get("instance_id") != instance:
        raise CustomerError("erpnext_instance_mismatch", 409)
    with transaction.atomic():
        # Lock the authoritative identity even across distinct local companies.
        # A dedicated unique customer link serializes first-time claims.
        Customer.objects.select_for_update().get(pk=customer.pk)
        claim, _ = CustomerERPIdentity.objects.get_or_create(instance=instance, name=customer_name, defaults={"customer": customer})
        if claim.customer_id not in family or CustomerERPIdentity.objects.filter(
                instance=instance, customer_id__in=family).exclude(name=customer_name).exists():
            raise CustomerError("erpnext_customer_conflict", 409)
        try:
            binding, _ = CustomerERPBinding.objects.get_or_create(event=event, defaults={
                "instance": instance, "order_name": reference, "customer_name": customer_name,
                "customer_ref": party.external_ref, "order_ref": order.external_ref})
        except IntegrityError as exc:
            raise CustomerError("erpnext_order_conflict", 409) from exc
        if (binding.instance, binding.order_name, binding.customer_name) != (instance, reference, customer_name):
            raise CustomerError("erpnext_order_conflict", 409)
    return {"customer": binding.customer_ref, "sales_order": binding.order_ref}


def _orders(family):
    orders = []
    bindings = {b.event_id: b for b in CustomerERPBinding.objects.filter(event__customer_id__in=family)}
    for event in CustomerEvent.objects.filter(customer_id__in=family, event_type="order").select_related("source_candidate"):
        reference = _field_value(event.source_candidate, "document_reference") or ""
        binding = bindings.get(event.pk)
        orders.append({"id": event.pk, "reference": reference, "occurred_on": event.occurred_on.isoformat(),
                       "erpnext": {"customer": binding.customer_ref, "sales_order": binding.order_ref} if binding else event.source_refs.get("erpnext", {})})
    return orders


def _contacts(family):
    return list(CustomerContact.objects.filter(customer_id__in=family).values("id", "name", "reference"))


@transaction.atomic
def _mark_scan(family, link, lines=None):
    scan, created = CustomerMarkScan.objects.get_or_create(conversation=link, version=chinese_evidence.VERSION)
    if created:
        if lines is None:
            with open_narrative(link.source_id) as stream:
                lines = stream.read().decode("utf8").splitlines()
        contacts, orders = {}, {}
        for row in _contacts(family):
            for name in {row["name"].casefold(), row["reference"].casefold()} - {""}:
                contacts.setdefault(name, []).append(row["id"])
        for row in _orders(family):
            if row["reference"]:
                orders.setdefault(row["reference"].upper(), []).append(row["id"])
        marks = chinese_evidence.extract(link.source_id, lines, contacts, orders)
        while batch := list(islice(marks, 128)):
            CustomerEvidenceMark.objects.bulk_create([CustomerEvidenceMark(scan=scan, key=m["id"], data=m) for m in batch])
    return scan


def analysis_marks(customer_id, source_id, offset=0, limit=20):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50:
        raise CustomerError("invalid_marks_page")
    family = customer_family_ids(customer_id)
    scan = _mark_scan(family, _within(CustomerConversation, family, source_id=source_id))
    total = scan.marks.count()
    if offset > total:
        raise CustomerError("invalid_marks_page")
    items = list(scan.marks.order_by("pk").values_list("data", flat=True)[offset:offset+limit])
    following = offset+len(items)
    return {"source_id":source_id, "total":total, "offset":offset,
            "next_offset":following if following < total else None, "items":items}


def _selected_marks(customer, source_id, keys, retained_marks=()):
    if not isinstance(keys, list) or len(keys)>20 or any(not isinstance(k,str) or not re.fullmatch(r"[0-9a-f]{24}",k) for k in keys):
        raise CustomerError("invalid_evidence_mark")
    if not keys:
        return []
    family = customer_family_ids(customer)
    scan = _mark_scan(family, _within(CustomerConversation, family, source_id=source_id))
    # Only evidence already persisted on this observation may survive an
    # upgrade. A new proposal must cite keys from the current assigned scan.
    rows = {m["id"]:m for m in retained_marks if m["id"] in keys and m["evidence"]["source_id"]==source_id}
    fresh = set(keys)-set(rows)
    rows.update((row.key,row.data) for row in scan.marks.filter(key__in=fresh))
    if len(rows) != len(keys):
        raise CustomerError("invalid_evidence_mark")
    return [rows[k] for k in keys]


def propose_mark(customer_id, source_id, mark_id):
    customer = resolve_customer(customer_id)
    mark, = _selected_marks(customer, source_id, [mark_id])
    e = mark["evidence"]
    kind = "order_feedback" if mark["category"] in ("product_feedback", "service_feedback") or mark["details"].get("dimension")=="experience" else "explicit"
    reported = mark["details"].get("reported")
    statement = f'{mark["speaker"]}转述{mark["decision_maker"]}的意见：{e["quote"]}' if reported else e["quote"]
    return propose(customer.pk, source_id, {
        "kind":kind, "aspect":mark["meaning"], "statement":statement, "mark_ids":[mark_id],
        "recommendation":mark["details"].get("recommendation",""), "uncertainty":mark["uncertainty"], "sentiment":mark["details"].get("sentiment", "neutral"),
        "citations":[{"source_id":source_id, "start":e["line"], "end":e["line"],
                      "speaker":mark["speaker"], "role":mark["role"],
                      "contact_id":mark["contact_id"], "order_id":mark["order_id"]}]})


def analysis_context(customer_id, source_id):
    family = customer_family_ids(customer_id)
    link = _within(CustomerConversation, family, source_id=source_id)
    return {**_source_dict(link.source), "contacts": _contacts(family), "orders": _orders(family),
            "marks_total": _mark_scan(family,link).marks.count()}


def profile(customer_id):
    customer = resolve_customer(customer_id)
    family = customer_family_ids(customer)
    auto_followup(customer.pk)
    sources = CustomerConversation.objects.filter(customer_id__in=family).select_related("source")
    observations = [_observation(row) for row in CustomerObservation.objects.filter(customer_id__in=family).order_by("-updated_at")]
    tasks = CustomerAction.objects.filter(customer_id__in=family).select_related("observation","inquiry")
    return {"customer_id": customer.pk, "contacts": _contacts(family),
            "orders": _orders(family), "sources": [_source_dict(link.source) for link in sources],
            "profile_dimensions":profile_dimensions.overview(observations), "observations": observations, "tasks": [_task(row) for row in tasks]}


def reviewed_sequences(customer_id, source_id):
    family = customer_family_ids(customer_id)
    _within(CustomerConversation, family, source_id=source_id)
    rows = [_observation(r) for r in CustomerObservation.objects.filter(customer_id__in=family, status="verified")]
    contacts = {c["contact_id"] for r in rows for c in r["citations"] if c["source_id"] == source_id and c["role"] == "buyer" and c["contact_id"]}
    summary = profile_dimensions.overview(rows)["sequences"]
    return {"sequences":[{k:seq[k] for k in ("sequence_key","contact_id","steps","order_count","contrary_count")}
                         for seq in summary if seq["contact_id"] in contacts]}
