from io import BytesIO
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from uuid import uuid4
from urllib.parse import urlencode
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from enterprise_portal.models import (
    BusinessQuoteDraft, BusinessQuoteRevision, OwnerCustomerEvidenceReview,
    OwnerCustomerInquiryFollowup, OwnerCustomerProfileEvidence, OwnerQuoteSourcing, WorkbookCustomerCandidate,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.models import Customer, CustomerAlias, CustomerEvent

from .test_workbooks import initialize_test_store, uploaded


class PrivateCustomerEvidenceReviewTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        cls.owner, cls.peer, cls.registrar = [
            User.objects.create_user(f"private-evidence-{role}") for role in ("owner", "peer", "registrar")
        ]
        cls.owner.groups.add(owners)
        cls.peer.groups.add(owners)
        grants = Permission.objects.filter(
            content_type__app_label="workbench",
            codename__in=("add_customerevent", "add_customeralias", "change_customeralias"),
        )
        cls.owner.user_permissions.add(*grants)
        cls.registrar.groups.add(Group.objects.create(name="工厂登记员"))
        cls.registrar.user_permissions.add(*owners.permissions.all(), *grants)

    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory(prefix="tradeloom-private-customer-evidence-")
        self.addCleanup(scratch.cleanup)
        data = Path(scratch.name).resolve()
        staged = override_settings(
            TRADELOOM_DATA_ROOT=data,
            TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
            MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static",
        )
        staged.enable()
        self.addCleanup(staged.disable)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)

    @staticmethod
    def _workbook(unit="roll", order_ref="SYNTHETIC-ORDER-REF", buyer="Synthetic buyer"):
        book = Workbook()
        sheet = book.active
        sheet.title = "private-sheet-title"
        sheet.append([buyer, order_ref, 13.50, "CNY", "SYNTHETIC-PRIVATE-CELL",
                      "Synthetic ribbon", unit, 10])
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    @staticmethod
    def _post(client, url, fields):
        token = client.cookies.get("csrftoken")
        if token:
            fields = {**fields, "csrfmiddlewaretoken": token.value}
        return client.post(url, fields)

    def _owned_inquiry(self, unit="roll", order_ref="SYNTHETIC-ORDER-REF", buyer="Synthetic buyer"):
        existing_candidate_ids = set(WorkbookCustomerCandidate.objects.values_list("candidate_id", flat=True))
        listing = reverse("enterprise-workbench-sources")
        self.assertEqual(self.client.get(listing).status_code, 200)
        response = self._post(self.client, listing, {
            "workbook": uploaded("synthetic-inquiry.xlsx", self._workbook(unit, order_ref, buyer)),
        })
        self.assertEqual(response.status_code, 302)
        mapping_url = response.url + "?tab=fields&type=commercial_source"
        self.assertEqual(self.client.get(mapping_url).status_code, 200)
        coordinates = {
            "party_text": "1:A1", "document_reference": "1:B1", "unit_price": "1:C1",
            "currency": "1:D1", "notes": "1:E1", "item_description": "1:F1", "unit": "1:G1",
            "quantity": "1:H1",
        }
        mapping_fields = {
            f"field_{field}": coordinates.get(field, "")
            for field in FIELD_SCHEMAS["commercial_source"]
        }
        saved = self._post(self.client, mapping_url, {
            "action": "save", "revision": "0", "commercial_role": "sales_or_pricing",
            "price_nature": "unknown", **mapping_fields,
        })
        self.assertEqual(saved.status_code, 302)
        candidate_ready = self._post(self.client, saved.url, {"action": "candidate", "revision": "1"})
        self.assertEqual(candidate_ready.status_code, 302)
        sent = self._post(self.client, saved.url, {
            "action": "send_customer", "revision": "1", "confirm_customer": "yes",
        })
        self.assertEqual(sent.status_code, 302)
        candidate = WorkbookCustomerCandidate.objects.exclude(candidate_id__in=existing_candidate_ids).order_by(
            "-created_at", "-candidate_id",
        ).first().candidate
        record_url = reverse("enterprise-workbench-customer-record-event", args=[candidate.pk])
        event_data = {"event_type": "inquiry", "occurred_on": timezone.localdate().isoformat()}
        self.assertEqual(self._post(self.client, record_url, event_data).status_code, 302)
        alias = CustomerAlias.objects.get(source_candidate=candidate)
        customer = Customer.objects.create(display_name="Synthetic owned customer")
        decide_url = reverse("enterprise-workbench-customer-decide-alias", args=[candidate.pk])
        self.assertEqual(self._post(self.client, decide_url, {
            "alias_id": alias.pk, "decision": "confirm", "customer_id": customer.pk,
        }).status_code, 302)
        self.assertEqual(self._post(self.client, record_url, event_data).status_code, 302)
        return customer, candidate, CustomerEvent.objects.get(source_candidate=candidate)

    def test_owner_review_keeps_exact_private_source_and_blocks_other_owner_and_registrar(self):
        customer, candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-testid="owner-customer-inquiry"')
        self.assertContains(page, "1 / A1")
        for source_content in ("SYNTHETIC-ORDER-REF", "SYNTHETIC-PRIVATE-CELL", "private-sheet-title"):
            self.assertNotContains(page, source_content)

        saved = self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text", "quantity"], "unsupported_fields": ["quantity"],
            "assessment": "stop_quote", "note": "Synthetic owner review note.",
        })
        self.assertEqual(saved.status_code, 302)
        review = OwnerCustomerEvidenceReview.objects.get()
        self.assertEqual(review.owner_id, self.owner.pk)
        self.assertEqual(review.customer_id, customer.pk)
        self.assertEqual(review.event_id, event.pk)
        self.assertEqual(review.source_candidate_id, candidate.pk)
        self.assertEqual(review.source_sha256, candidate.source_sha256)
        self.assertEqual(review.source_snapshot_id, candidate.mapping_revision.snapshot_id)
        self.assertEqual(review.source_row_refs[0]["source_id"], candidate.mapping_revision.snapshot.source_id)
        self.assertEqual(review.source_row_refs[0]["snapshot_id"], candidate.mapping_revision.snapshot_id)
        self.assertEqual(review.source_row_refs[0]["coordinate"], "A1")
        self.assertEqual(review.assessment, OwnerCustomerEvidenceReview.Assessment.STOP_QUOTE)
        self.assertEqual(review.revision, 1)
        self.assertContains(self.client.get(detail_url), "Synthetic owner review note.")

        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertEqual(peer.get(detail_url).status_code, 200)
        self.assertNotContains(peer.get(detail_url), "Synthetic owner review note.")
        self.assertNotContains(peer.get(detail_url), review.source_sha256)
        self.assertEqual(self._post(peer, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "unknown", "note": "foreign owner attempt",
        }).status_code, 404)
        self.assertEqual(OwnerCustomerEvidenceReview.objects.count(), 1)

        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(detail_url).status_code, 403)
        self.assertEqual(self._post(registrar, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "unknown", "note": "registrar attempt",
        }).status_code, 403)
        self.assertEqual(OwnerCustomerEvidenceReview.objects.count(), 1)

    def test_latest_quote_ready_inquiry_opens_signed_owner_scoped_quote_and_replays_exactly(self):
        customer, _candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        review_response = self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text", "item_description", "unit", "quantity"],
            "unsupported_fields": [],
            "assessment": "quote_ready", "note": "Private synthetic review note.",
        })
        self.assertEqual(review_response.status_code, 302)
        review = OwnerCustomerEvidenceReview.objects.get()
        detail = self.client.get(detail_url)
        self.assertContains(detail, "打开报价草稿表单")
        quote_url = reverse("enterprise-owner-quote-drafts")
        start = self.client.get(quote_url, {
            "customer": customer.pk, "inquiry": event.pk, "review": review.pk,
        })
        self.assertEqual(start.status_code, 200)
        self.assertEqual(self.client.get(quote_url, {
            "customer": customer.pk, "inquiry": event.pk, "review": "z" * 36,
        }).status_code, 400)
        self.assertEqual(start.context["new_initial"]["customer_label"], "Synthetic buyer")
        self.assertEqual(start.context["new_initial"]["item_label"], "Synthetic ribbon")
        self.assertEqual(start.context["new_initial"]["quote_unit"], "roll")
        self.assertEqual(start.context["new_initial"]["quantity_1"], "10")
        self.assertNotIn("unit_price", start.context["new_initial"])
        source_token = start.context["source_token"]
        self.assertTrue(source_token)
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertEqual(peer.get(quote_url, {
            "customer": customer.pk, "inquiry": event.pk, "review": review.pk,
        }).status_code, 404)

        today = timezone.localdate()
        end = today + timedelta(days=7)
        payload = {
            "customer_label": start.context["new_initial"]["customer_label"],
            "item_label": start.context["new_initial"]["item_label"], "quote_unit": "卷",
            "quote_currency": "CNY", "quote_date": today.isoformat(), "valid_until": end.isoformat(),
            "basis_evidence": "Owner-entered synthetic basis", "basis_date": today.isoformat(),
            "basis_valid_until": end.isoformat(), "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "10", "cost_1": "2.50", "margin_1": "20",
            **{f"{key}_{i}": "" for i in range(2, 6) for key in ("quantity", "cost", "margin")},
        }
        csrf = self.client.cookies["csrftoken"].value
        key = start.context["new_request_key"]
        invalid = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": key,
                   "source_token": source_token, **{**payload, "cost_1": "not-a-price"}}
        invalid_response = self.client.post(quote_url, urlencode(invalid),
                                            content_type="application/x-www-form-urlencoded")
        self.assertEqual(invalid_response.status_code, 400)
        self.assertEqual(invalid_response.context["source_token"], source_token)
        self.assertEqual(invalid_response.context["new_request_key"], key)
        self.assertEqual(invalid_response.context["new_initial"]["cost_1"], "not-a-price")
        self.assertEqual(invalid_response.context["inquiry_origin"]["review_id"], str(review.pk))
        fields = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": key,
                  "source_token": source_token, **payload}
        created = self.client.post(quote_url, urlencode(fields),
                                   content_type="application/x-www-form-urlencoded")
        self.assertEqual(created.status_code, 302, created.content[:500])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = BusinessQuoteRevision.objects.get(draft=draft, revision=1)
        origin = first.snapshot["origin"]
        self.assertEqual(origin["type"], "owner_customer_inquiry_review.v1")
        self.assertEqual(origin["review_id"], str(review.pk))
        self.assertEqual(set(origin["field_sources"]), {"party_text", "item_description", "unit", "quantity"})
        self.assertEqual(origin["field_sources"]["party_text"][0]["coordinate"], "A1")
        self.assertEqual(origin["field_sources"]["item_description"][0]["coordinate"], "F1")
        self.assertEqual(origin["field_sources"]["quantity"][0]["coordinate"], "H1")
        self.assertEqual(origin["field_sources"]["unit"][0]["coordinate"], "G1")
        for forbidden in ("note", "SYNTHETIC-ORDER-REF", "SYNTHETIC-PRIVATE-CELL"):
            self.assertNotIn(forbidden, str(origin))
        readback = self.client.get(created.url)
        self.assertContains(readback, "客户询盘复核")
        self.assertContains(readback, review.pk)
        self.assertContains(readback, "单元格 A1")
        self.assertContains(readback, "单元格 F1")

        revision_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": uuid4().hex,
                           "draft_id": str(draft.pk), "expected_revision": "1",
                           **{**payload, "item_label": "Synthetic ribbon updated"}}
        revision = self.client.post(quote_url, urlencode(revision_fields),
                                    content_type="application/x-www-form-urlencoded")
        self.assertEqual(revision.status_code, 302, revision.content[:500])
        self.assertEqual(BusinessQuoteRevision.objects.get(draft=draft, revision=2).snapshot["origin"], origin)

        newer = self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "stop_quote", "note": "Newer synthetic stop decision.",
        })
        self.assertEqual(newer.status_code, 302)
        self.assertNotContains(self.client.get(detail_url), "打开报价草稿表单")
        self.assertEqual(self.client.get(quote_url, {
            "customer": customer.pk, "inquiry": event.pk, "review": review.pk,
        }).status_code, 409)
        for assessment in ("needs_information", "unknown"):
            self._post(self.client, detail_url, {
                "operation": "save_customer_review", "event_id": event.pk,
                "reviewed_fields": ["party_text"], "unsupported_fields": [],
                "assessment": assessment, "note": "Synthetic non-ready review.",
            })
            latest = OwnerCustomerEvidenceReview.objects.filter(owner=self.owner, event=event).order_by("-revision").first()
            self.assertNotContains(self.client.get(detail_url), "打开报价草稿表单")
            self.assertEqual(self.client.get(quote_url, {
                "customer": customer.pk, "inquiry": event.pk, "review": latest.pk,
            }).status_code, 409)
        replay = self.client.post(quote_url, urlencode(fields),
                                  content_type="application/x-www-form-urlencoded")
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)
        self.assertEqual(BusinessQuoteRevision.objects.filter(draft=draft).count(), 2)
        stale_new_request = {**fields, "request_key": uuid4().hex}
        stale = self.client.post(quote_url, urlencode(stale_new_request),
                                 content_type="application/x-www-form-urlencoded")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)

    def test_latest_quote_ready_inquiry_opens_supplier_sourcing_and_stop_blocks_new_linked_quote(self):
        customer, _candidate, event = self._owned_inquiry(unit="yd")
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        self.assertEqual(self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text", "item_description", "unit", "quantity"],
            "unsupported_fields": [], "assessment": "quote_ready", "note": "Supplier-source synthetic review.",
        }).status_code, 302)
        review = OwnerCustomerEvidenceReview.objects.get()
        detail = self.client.get(detail_url)
        self.assertContains(detail, "准备供应商询价草稿")
        route = reverse("enterprise-owner-quote-sourcing")
        start = self.client.get(route, {"customer": customer.pk, "inquiry": event.pk, "review": review.pk})
        self.assertEqual(start.status_code, 200)
        origin = start.context["source_origin"]
        self.assertEqual(origin["type"], "owner_customer_inquiry_review.v1")
        self.assertEqual(origin["owner_id"], str(self.owner.pk))
        self.assertEqual(origin["review_id"], str(review.pk))
        self.assertEqual(start.context["initial"]["quote_unit"], "yd")
        source_token = start.context["source_token"]
        key = uuid4().hex
        fields = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
            "action": "create_sourcing", "request_key": key, "source_token": source_token,
            "customer_label": "Synthetic buyer", "item_label": "Synthetic ribbon", "quote_unit": "yd",
            "specification": "38mm synthetic", "mode": "stock", "quantity_1": "10",
            **{f"quantity_{i}": "" for i in range(2, 6)}}
        saved = self.client.post(route, urlencode(fields), content_type="application/x-www-form-urlencoded")
        self.assertEqual(saved.status_code, 302, saved.content[:500])
        sourcing = OwnerQuoteSourcing.objects.get(owner=self.owner, request_key=key)
        self.assertEqual(sourcing.origin, origin)
        self.assertContains(self.client.get(saved.url), "Synthetic ribbon")

        self.assertEqual(self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "stop_quote", "note": "Newer synthetic stop decision.",
        }).status_code, 302)
        stale = {**fields, "request_key": uuid4().hex}
        blocked = self.client.post(route, urlencode(stale), content_type="application/x-www-form-urlencoded")
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(OwnerQuoteSourcing.objects.filter(owner=self.owner).count(), 1)
        self.assertEqual(self.client.get(saved.url).status_code, 200)
        from enterprise_portal.owner_quotes import OwnerQuoteError
        from enterprise_portal.owner_supplier_quotes import create_customer_quote
        with self.assertRaises(OwnerQuoteError) as stale_quote:
            create_customer_quote(self.owner, sourcing.pk, {"request_key": uuid4().hex}, selected_replies={})
        self.assertEqual(stale_quote.exception.status, 409)

    def test_review_rejects_unreviewed_unsupported_fields_and_non_inquiries(self):
        customer, candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        mismatched = self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": ["quantity"],
            "assessment": "quote_ready", "note": "synthetic mismatch",
        })
        self.assertEqual(mismatched.status_code, 400)
        no_review = self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": [], "unsupported_fields": [],
            "assessment": "quote_ready", "note": "synthetic empty fields",
        })
        self.assertEqual(no_review.status_code, 400)
        self.assertEqual(self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": uuid4().hex,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "quote_ready", "note": "synthetic wrong source",
        }).status_code, 404)
        self.assertFalse(OwnerCustomerEvidenceReview.objects.exists())

    def test_owner_profile_signal_is_versioned_private_and_uses_exact_workbook_refs(self):
        customer, _candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-testid="owner-customer-profile-source"')
        self.assertContains(page, "1:C1")
        self.assertNotContains(page, "SYNTHETIC-PRIVATE-CELL")
        first = {
            "operation": "save_owner_customer_profile_evidence", "event_id": event.pk,
            "dimension": "price", "signal": "single_quote", "basis": "customer_stated",
            "status": "pending", "stance": "supports", "source_fields": ["unit_price"],
            "request_key": uuid4().hex, "expected_revision": "0", "note": "Synthetic pending review.",
        }
        self.assertEqual(self._post(self.client, detail_url, first).status_code, 302)
        row = OwnerCustomerProfileEvidence.objects.get()
        self.assertEqual(row.owner_id, self.owner.pk)
        self.assertEqual(row.customer_id, customer.pk)
        self.assertEqual(row.event_id, event.pk)
        self.assertEqual(row.selected_fields, ["unit_price"])
        self.assertEqual(row.source_row_refs[0]["coordinate"], "C1")
        self.assertFalse(self.client.get(detail_url).context["owner_profile_active"])
        self.assertEqual(self._post(self.client, detail_url, first).status_code, 302)
        self.assertEqual(OwnerCustomerProfileEvidence.objects.count(), 1)
        corrected = {**first, "request_key": uuid4().hex, "expected_revision": "1",
                     "basis": "owner_confirmed", "status": "confirmed", "stance": "contradicts",
                     "note": "Synthetic owner correction."}
        self.assertEqual(self._post(self.client, detail_url, corrected).status_code, 302)
        self.assertEqual(OwnerCustomerProfileEvidence.objects.count(), 2)
        corrected_page = self.client.get(detail_url)
        self.assertEqual(len(corrected_page.context["owner_profile_active"]), 1)
        self.assertContains(corrected_page, 'name="expected_revision" value="2"')
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertFalse(peer.get(detail_url).context["owner_profile_events"])
        self.assertIn(self._post(peer, detail_url, first).status_code, (400, 403, 404))

    def test_profile_evidence_rejects_unreviewed_inference_stale_versions_and_unbound_fields(self):
        customer, _, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        base = {
            "operation": "save_owner_customer_profile_evidence", "event_id": event.pk,
            "dimension": "price", "signal": "single_quote", "basis": "assistant_inferred",
            "status": "confirmed", "stance": "supports", "source_fields": ["unit_price"],
            "request_key": uuid4().hex, "expected_revision": "0", "note": "Synthetic inference.",
        }
        self.assertEqual(self._post(self.client, detail_url, base).status_code, 400)
        invalid = {**base, "basis": "customer_stated", "request_key": uuid4().hex,
                   "source_fields": ["not_a_field"]}
        self.assertEqual(self._post(self.client, detail_url, invalid).status_code, 400)
        pending = {**base, "status": "pending", "request_key": uuid4().hex}
        self.assertEqual(self._post(self.client, detail_url, pending).status_code, 302)
        stale = {**pending, "request_key": uuid4().hex}
        self.assertEqual(self._post(self.client, detail_url, stale).status_code, 409)
        self.assertEqual(OwnerCustomerProfileEvidence.objects.count(), 1)

    def test_profile_compares_same_signal_only_across_distinct_verified_order_references(self):
        customer, candidate_a, _ = self._owned_inquiry(order_ref="SYNTHETIC-ORDER-A")
        _other_customer, candidate_b, _ = self._owned_inquiry(
            order_ref="SYNTHETIC-ORDER-B", buyer="Synthetic buyer B",
        )
        alias_a = CustomerAlias.objects.get(source_candidate=candidate_a)
        alias_b = CustomerAlias.objects.get(source_candidate=candidate_b)
        CustomerAlias.objects.filter(pk=alias_b.pk).update(customer=customer)
        alias_b.refresh_from_db()
        order_events = []
        for candidate, alias in ((candidate_a, alias_a), (candidate_b, alias_b)):
            order_events.append(CustomerEvent.objects.create(
                customer=customer, alias=alias, source_candidate=candidate, event_type=CustomerEvent.Kind.ORDER,
                occurred_on=date(2026, 1, 1), source_refs={
                    "candidate_id": candidate.pk, "snapshot_id": candidate.mapping_revision.snapshot_id,
                    "source_sha256": candidate.source_sha256, "provenance": candidate.provenance,
                }, dedupe_key=sha256(uuid4().bytes).hexdigest(),
            ))
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        for event, key, stance in ((order_events[0], "SYNTHETIC-ORDER-A", "supports"),
                                   (order_events[1], "SYNTHETIC-ORDER-B", "contradicts")):
            fields = {
                "operation": "save_owner_customer_profile_evidence", "event_id": event.pk,
                "dimension": "price", "signal": "single_quote", "basis": "owner_confirmed",
                "status": "confirmed", "stance": stance, "source_fields": ["unit_price"],
                "request_key": uuid4().hex, "expected_revision": "0", "note": f"Synthetic {key} evidence.",
            }
            self.assertEqual(self._post(self.client, detail_url, fields).status_code, 302)
        with patch("enterprise_portal.customer_evidence.PROFILE_SOURCE_LIMIT", 1):
            context = self.client.get(detail_url).context
        self.assertEqual(len(context["owner_profile_events"]), 1)
        self.assertEqual(len(context["owner_profile_active"]), 2)
        comparison, = context["owner_profile_comparisons"]
        self.assertTrue(comparison["varies"])
        self.assertEqual({row.order_reference for row in comparison["rows"]},
                         {"SYNTHETIC-ORDER-A", "SYNTHETIC-ORDER-B"})

    def test_owner_confirmed_reminder_is_review_bound_private_and_idempotent(self):
        customer, _, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "needs_information", "note": "Synthetic source review.",
        })
        review = OwnerCustomerEvidenceReview.objects.get()
        malformed = self._post(self.client, detail_url, {
            "operation": "create_owner_inquiry_followup", "review_id": "not-a-uuid",
            "reminder_text": "Malformed identifier check", "due_on": "",
        })
        self.assertEqual(malformed.status_code, 400)
        self.assertFalse(OwnerCustomerInquiryFollowup.objects.exists())
        values = {
            "operation": "create_owner_inquiry_followup", "review_id": review.pk,
            "reminder_text": "Ask owner to verify synthetic specification", "due_on": "",
        }
        self.assertEqual(self._post(self.client, detail_url, values).status_code, 302)
        self.assertEqual(self._post(self.client, detail_url, values).status_code, 302)
        reminder = OwnerCustomerInquiryFollowup.objects.get()
        self.assertEqual(OwnerCustomerInquiryFollowup.objects.count(), 1)
        self.assertEqual(reminder.review_id, review.pk)
        self.assertIsNone(reminder.due_on)
        malformed_transition = self._post(self.client, detail_url, {
            "operation": "complete_owner_inquiry_followup", "followup_id": "not-a-uuid",
            "expected_status": "open",
        })
        self.assertEqual(malformed_transition.status_code, 409)
        self.assertContains(self.client.get(detail_url), "Ask owner to verify synthetic specification")

        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertNotContains(peer.get(detail_url), "Ask owner to verify synthetic specification")
        self.assertEqual(self._post(peer, detail_url, values).status_code, 404)

        completed = self._post(self.client, detail_url, {
            "operation": "complete_owner_inquiry_followup", "followup_id": reminder.pk,
            "expected_status": "open",
        })
        self.assertEqual(completed.status_code, 302)
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, OwnerCustomerInquiryFollowup.Status.COMPLETED)
        self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "stop_quote", "note": "Later synthetic stop-quote review.",
        })
        history = self.client.get(detail_url)
        self.assertContains(history, "已完成")
        self.assertNotContains(history, "提醒已失效")

    def test_newer_stop_quote_makes_internal_reminder_stale_and_immutable(self):
        customer, _, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "needs_information", "note": "Initial synthetic review.",
        })
        review = OwnerCustomerEvidenceReview.objects.get()
        self._post(self.client, detail_url, {
            "operation": "create_owner_inquiry_followup", "review_id": review.pk,
            "reminder_text": "Synthetic follow-up", "due_on": "",
        })
        reminder = OwnerCustomerInquiryFollowup.objects.get()
        self._post(self.client, detail_url, {
            "operation": "save_customer_review", "event_id": event.pk,
            "reviewed_fields": ["party_text"], "unsupported_fields": [],
            "assessment": "stop_quote", "note": "Later synthetic stop-quote review.",
        })
        self.assertContains(self.client.get(detail_url), "来源复核已更新，提醒已失效")
        stale = self._post(self.client, detail_url, {
            "operation": "complete_owner_inquiry_followup", "followup_id": reminder.pk,
            "expected_status": "open",
        })
        self.assertEqual(stale.status_code, 409)
        reminder.refresh_from_db()
        self.assertEqual(reminder.status, OwnerCustomerInquiryFollowup.Status.OPEN)
