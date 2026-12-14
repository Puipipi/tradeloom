import re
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
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from enterprise_portal.models import (
    BusinessQuoteDraft, BusinessQuoteRevision, OwnerCustomerEvidenceReview,
    OwnerCustomerInquiryFollowup, OwnerCustomerProfileEvidence, OwnerCustomerFollowupAction,
    OwnerCustomerFollowupActionDecision, OwnerCustomerFollowupOutcome, OwnerCustomerFollowupPrediction, OwnerQuoteSourcing,
    OwnerInquiryAssessment, WorkbookCustomerCandidate,
)
from enterprise_portal.customer_followups import (
    evaluate_owner_silence_followup, owner_followup_backtest, reconcile_owner_followup_outcomes,
    transition_owner_followup_action,
)
from enterprise_portal.owner_customer_followup_scheduler import run_due_followups
from enterprise_portal.owner_inquiry_analysis import analyze_owner_inquiry_excerpt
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

    def _owned_inquiry(self, unit="roll", order_ref="SYNTHETIC-ORDER-REF", buyer="Synthetic buyer", customer=None):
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
        customer = customer or Customer.objects.create(display_name="Synthetic owned customer")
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

    def test_owner_inquiry_assessment_is_bound_request_only_and_cites_the_selected_excerpt(self):
        customer, _candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(detail_url)
        self.assertContains(page, 'name="operation" value="preview_owner_inquiry_assessment"')

        excerpt = (
            "Buyer: SKU-ALPHA 用于礼盒包装，褪色，100 米定制，样品下周要。\n"
            "Seller: SKU-ALPHA 最低起订量 500 米，我们可以定制，建议先打样。\n"
            "Buyer: SKU-ALPHA 只接受定制，现货不行。"
        )
        before = (
            OwnerCustomerEvidenceReview.objects.count(), OwnerCustomerInquiryFollowup.objects.count(),
            BusinessQuoteDraft.objects.count(), BusinessQuoteRevision.objects.count(),
        )
        with patch("enterprise_portal.customer_operations.audit.info") as audit_info:
            response = self._post(self.client, detail_url, {
                "operation": "preview_owner_inquiry_assessment", "event_id": event.pk,
                "excerpt_text": excerpt, "buyer_label": "Buyer", "seller_label": "Seller",
                "topic": "SKU-ALPHA",
            })
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))
        self.assertContains(response, 'data-testid="owner-inquiry-assessment-preview"')
        self.assertContains(response, "停止本次定制报价")
        self.assertContains(response, "100 米定制")
        self.assertContains(response, "最低起订量 500 米")
        self.assertContains(response, "摘录第 1 行")
        self.assertContains(response, "摘录第 2 行")
        self.assertContains(response, "摘录第 3 行")
        self.assertNotContains(response, "SYNTHETIC-PRIVATE-CELL")
        audit_info.assert_not_called()
        self.assertFalse(OwnerInquiryAssessment.objects.exists())
        self.assertEqual((
            OwnerCustomerEvidenceReview.objects.count(), OwnerCustomerInquiryFollowup.objects.count(),
            BusinessQuoteDraft.objects.count(), BusinessQuoteRevision.objects.count(),
        ), before)

        # Only the selected persisted owner event is eligible; a peer owner cannot
        # use its event ID to run the preview, and the analyzer is not invoked.
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertEqual(peer.get(detail_url).status_code, 200)
        with patch("enterprise_portal.customer_operations.analyze_owner_inquiry_excerpt") as analyzer:
            denied = self._post(peer, detail_url, {
                "operation": "preview_owner_inquiry_assessment", "event_id": event.pk,
                "excerpt_text": excerpt, "buyer_label": "Buyer", "seller_label": "Seller",
                "topic": "SKU-ALPHA",
            })
        self.assertEqual(denied.status_code, 404)
        analyzer.assert_not_called()

        invalid_labels = self._post(self.client, detail_url, {
            "operation": "preview_owner_inquiry_assessment", "event_id": event.pk,
            "excerpt_text": excerpt, "buyer_label": "卖家", "seller_label": "买家",
            "topic": "SKU-ALPHA",
        })
        self.assertEqual(invalid_labels.status_code, 400)
        self.assertNotContains(invalid_labels, excerpt, status_code=400)

        unverified = Client()
        unverified.force_login(self.owner)
        with patch("enterprise_portal.customer_operations.analyze_owner_inquiry_excerpt") as analyzer:
            unverified_response = unverified.post(detail_url, {
                "operation": "preview_owner_inquiry_assessment", "event_id": event.pk,
                "excerpt_text": excerpt, "buyer_label": "Buyer", "seller_label": "Seller",
                "topic": "SKU-ALPHA",
            })
        self.assertIn(unverified_response.status_code, (302, 403))
        self.assertNotContains(unverified_response, 'data-testid="owner-inquiry-assessment-preview"', status_code=unverified_response.status_code)
        self.assertNotContains(unverified_response, excerpt, status_code=unverified_response.status_code)
        analyzer.assert_not_called()

    def _inquiry_preview_confirmation(self, detail_url, event):
        response = self._post(self.client, detail_url, {
            "operation": "preview_owner_inquiry_assessment", "event_id": event.pk,
            "buyer_label": "Buyer", "seller_label": "Seller", "topic": "SKU-EVIDENCE",
            "excerpt_text": (
                "Buyer: SKU-EVIDENCE 用于礼盒包装，100 米定制样品下周要。\n"
                "Seller: SKU-EVIDENCE 最低起订量 500 米，我们可以定制。\n"
                "Observer: NOT-CITED-SYNTHETIC-LINE"
            ),
        })
        self.assertContains(response, "保存这份评估与引用行")
        self.assertNotContains(response, "NOT-CITED-SYNTHETIC-LINE")
        value = re.search(rb'name="confirmation" value="([^"]+)"', response.content)
        self.assertIsNotNone(value)
        return value.group(1).decode("ascii")

    def test_owner_can_save_signed_inquiry_findings_and_reopen_without_reposting_the_excerpt(self):
        customer, candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        confirmation = self._inquiry_preview_confirmation(detail_url, event)
        self.assertFalse(OwnerInquiryAssessment.objects.exists())
        counts = (OwnerCustomerEvidenceReview.objects.count(), OwnerCustomerInquiryFollowup.objects.count(),
                  BusinessQuoteDraft.objects.count(), BusinessQuoteRevision.objects.count())
        submission = {"operation": "save_owner_inquiry_assessment", "event_id": event.pk,
                      "confirmation": confirmation}
        self.assertRedirects(self._post(self.client, detail_url, submission), detail_url, fetch_redirect_response=False)
        self.assertRedirects(self._post(self.client, detail_url, submission), detail_url, fetch_redirect_response=False)
        saved = OwnerInquiryAssessment.objects.get()
        self.assertEqual((saved.owner_id, saved.event_id), (self.owner.pk, event.pk))
        self.assertEqual(saved.source_binding["candidate_id"], str(candidate.pk))
        self.assertEqual(saved.result["axes"]["fit"]["status"], "conflict")
        self.assertNotIn("NOT-CITED-SYNTHETIC-LINE", str(saved.result))
        self.assertNotIn("excerpt_text", saved.result)
        page = self.client.get(detail_url)
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertContains(page, 'data-testid="owner-inquiry-assessment-saved"')
        self.assertContains(page, '摘录第 2 行：“SKU-EVIDENCE 最低起订量 500 米')
        self.assertNotContains(page, "NOT-CITED-SYNTHETIC-LINE")
        self.assertEqual((OwnerCustomerEvidenceReview.objects.count(), OwnerCustomerInquiryFollowup.objects.count(),
                          BusinessQuoteDraft.objects.count(), BusinessQuoteRevision.objects.count()), counts)

    def test_rejects_tampered_or_reassigned_inquiry_confirmation_and_keeps_old_findings_private(self):
        customer, _candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        confirmation = self._inquiry_preview_confirmation(detail_url, event)
        submission = {"operation": "save_owner_inquiry_assessment", "event_id": event.pk,
                      "confirmation": confirmation}
        tampered = self._post(self.client, detail_url, {**submission, "confirmation": confirmation + "x"})
        self.assertContains(tampered, "请重新预览", status_code=400)
        wrong_event = self._post(self.client, detail_url, {**submission, "event_id": uuid4().hex})
        self.assertEqual(wrong_event.status_code, 404)
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertEqual(self._post(peer, detail_url, submission).status_code, 404)
        self.assertFalse(OwnerInquiryAssessment.objects.exists())
        self.assertEqual(self._post(self.client, detail_url, submission).status_code, 302)
        self.assertNotContains(peer.get(detail_url), 'data-testid="owner-inquiry-assessment-saved"')

        replacement = self._inquiry_preview_confirmation(detail_url, event)
        CustomerAlias.objects.filter(pk=event.alias_id).update(
            decision=CustomerAlias.Decision.SUGGESTED, customer=None,
        )
        stale = self._post(self.client, detail_url, {**submission, "confirmation": replacement})
        self.assertEqual(stale.status_code, 404)
        self.assertEqual(OwnerInquiryAssessment.objects.count(), 1)
        self.assertNotContains(self.client.get(detail_url), 'data-testid="owner-inquiry-assessment-saved"')

    def test_owner_inquiry_analysis_keeps_seller_proposals_separate_and_rejects_topic_collisions(self):
        proposal = analyze_owner_inquiry_excerpt(
            "Buyer: SKU-QA-10 用于礼盒。\nSeller: SKU-QA-10 建议先打样。",
            "Buyer", "Seller", "SKU-QA-10",
        )
        self.assertEqual(proposal["axes"]["progress"]["status"], "proposed")
        self.assertEqual(proposal["action"]["kind"], "clarify")
        self.assertEqual(proposal["axes"]["progress"]["findings"][0]["label"], "卖方提出的步骤")

        with self.assertRaisesRegex(ValueError, "inquiry_buyer_seller_topic_required"):
            analyze_owner_inquiry_excerpt(
                "Buyer: SKU-QA-10 用于礼盒。\nSeller: SKU-QA-10 起订 500 米。",
                "Buyer", "Seller", "SKU-QA-1",
            )

        for conditional in ("Buyer: SKU-QA-10 如果下周方便再联系。",
                            "Buyer: SKU-QA-10 不要下周联系。"):
            result = analyze_owner_inquiry_excerpt(
                conditional + "\nSeller: SKU-QA-10 可以生产。", "Buyer", "Seller", "SKU-QA-10",
            )
            self.assertNotEqual(result["action"]["kind"], "defer")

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

    def _owned_order(self, customer, occurred_on, order_ref):
        _local_customer, candidate, _inquiry = self._owned_inquiry(
            order_ref=order_ref, buyer=f"Synthetic buyer {order_ref or 'without-reference'} {uuid4().hex[:8]}",
        )
        alias = CustomerAlias.objects.get(source_candidate=candidate)
        CustomerAlias.objects.filter(pk=alias.pk).update(customer=customer)
        alias.refresh_from_db()
        refs = {
            "candidate_id": candidate.pk, "snapshot_id": candidate.mapping_revision.snapshot_id,
            "source_sha256": candidate.source_sha256, "provenance": candidate.provenance,
        }
        event = CustomerEvent.objects.create(
            customer=customer, alias=alias, source_candidate=candidate,
            event_type=CustomerEvent.Kind.ORDER, occurred_on=occurred_on,
            source_refs=refs, dedupe_key=sha256(uuid4().bytes).hexdigest(),
        )
        return candidate, event

    def test_owner_followup_uses_distinct_private_orders_is_idempotent_and_is_not_shared(self):
        detail_permission = Permission.objects.get(content_type__app_label="workbench", codename="change_customeraction")
        self.owner.user_permissions.remove(detail_permission)
        customer, _, _ = self._owned_inquiry(order_ref="SYNTHETIC-BASE")
        order_rows = [
            self._owned_order(customer, date(2026, 1, day), f"SYNTHETIC-ORDER-{day}")
            for day in (1, 11, 21)
        ]
        _future_candidate, future_event = self._owned_order(
            customer, timezone.localdate() + timedelta(days=1), "SYNTHETIC-FUTURE-ORDER",
        )
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        detail = self.client.get(detail_url)
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, 'id="owner-followup-refresh"')
        denied = self._post(self.client, detail_url, {"operation": "owner_auto_followup"})
        self.assertEqual(denied.status_code, 403)
        self.owner.user_permissions.add(detail_permission)
        detail = self.client.get(detail_url)
        self.assertContains(detail, 'id="owner-followup-refresh"')
        self.assertContains(detail, "owner-customer-followup.js")
        old_route = reverse("enterprise-workbench-customer-update-followup", args=[customer.pk, "a" * 32])
        self.assertEqual(self._post(self.client, old_route, {
            "expected_status": "suggested", "decision": "accept",
        }).status_code, 403)
        token = self.client.cookies.get("csrftoken").value
        trigger = self.client.post(detail_url, {"operation": "owner_auto_followup", "csrfmiddlewaretoken": token},
                                   HTTP_ACCEPT="application/json")
        self.assertEqual(trigger.status_code, 200)
        self.assertTrue(trigger.json()["ok"])
        prediction, action = evaluate_owner_silence_followup(self.owner, customer.pk, date(2026, 2, 10))
        self.assertEqual(prediction.result, "recommended")
        self.assertEqual(prediction.input_snapshot["order_count"], 3)
        self.assertEqual(len(prediction.input_snapshot["orders"]), 3)
        self.assertIsNotNone(action)
        again, same_action = evaluate_owner_silence_followup(self.owner, customer.pk, date(2026, 2, 10))
        self.assertEqual(again.pk, prediction.pk)
        self.assertEqual(same_action.pk, action.pk)
        self.assertEqual(OwnerCustomerFollowupPrediction.objects.count(), 2)
        self.assertEqual(OwnerCustomerFollowupAction.objects.count(), 2)
        self.assertEqual(prediction.input_snapshot["orders"][0]["source_sha256"], order_rows[0][0].source_sha256)
        self.assertTrue(prediction.input_snapshot["orders"][0]["row_refs"])
        self.assertNotIn(future_event.pk, [entry["event_id"] for entry in prediction.input_snapshot["orders"]])

        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        peer_page = peer.get(detail_url)
        self.assertNotContains(peer_page, "复核是否需要跟进")
        self.assertFalse(peer_page.context["predictions"])
        self.assertFalse(peer_page.context["actions"])

        # Revoking any frozen alias makes the suggested action ineligible for acceptance.
        CustomerAlias.objects.filter(pk=order_rows[-1][1].alias_id).update(
            decision=CustomerAlias.Decision.REJECTED, customer=None,
        )
        with self.assertRaises(Exception) as caught:
            transition_owner_followup_action(
                self.owner, customer.pk, action.pk, "suggested", "accept", uuid4().hex,
            )
        self.assertEqual(getattr(caught.exception, "code", None), "prediction_stale")
        self.assertFalse(OwnerCustomerFollowupActionDecision.objects.exists())

    def test_owner_backtest_replays_cutoff_orders_and_censors_unobserved_horizon(self):
        customer, _, _ = self._owned_inquiry(order_ref="SYNTHETIC-BASE")
        for day in (1, 11, 21):
            self._owned_order(customer, date(2026, 1, day), f"SYNTHETIC-ORDER-{day}")
        # Same reference appears later with a conflicting date; it must not erase the earlier cutoff input.
        self._owned_order(customer, date(2026, 2, 15), "SYNTHETIC-ORDER-1")
        self._owned_order(customer, date(2026, 3, 1), "SYNTHETIC-ORDER-NEW")
        replay = owner_followup_backtest(self.owner, customer.pk, date(2026, 2, 10), date(2026, 2, 10), 30)
        row = replay["rows"][0]
        self.assertEqual(row["order_count"], 3)
        self.assertEqual(row["result"], "recommended")
        self.assertEqual(row["outcome"], "order_placed")
        self.assertEqual(replay["analysis_boundary"], "descriptive_backtest_not_causal")

        later_cutoff = timezone.localdate() - timedelta(days=15)
        censored = owner_followup_backtest(self.owner, customer.pk, later_cutoff, later_cutoff, 30)
        self.assertEqual(censored["rows"][0]["outcome"], "censored")
        self.assertGreater(date.fromisoformat(censored["rows"][0]["horizon_end"]), timezone.localdate())

    def test_owner_followup_excludes_orders_without_a_verified_document_reference(self):
        customer, _, _ = self._owned_inquiry(order_ref="SYNTHETIC-BASE")
        _candidate, missing_reference = self._owned_order(customer, date(2026, 1, 5), "")
        prediction, action = evaluate_owner_silence_followup(self.owner, customer.pk, date(2026, 2, 10))
        self.assertEqual(prediction.result, "insufficient_data")
        self.assertEqual(prediction.input_snapshot["order_count"], 0)
        self.assertNotIn(missing_reference.pk, [entry["event_id"] for entry in prediction.input_snapshot["orders"]])
        self.assertIsNone(action)

    def test_owner_reconciliation_uses_frozen_owner_inputs_and_reports_observed_window(self):
        customer, _, _ = self._owned_inquiry(order_ref="SYNTHETIC-BASE")
        for day in (1, 11, 21):
            self._owned_order(customer, date(2026, 1, day), f"SYNTHETIC-RECON-{day}")
        self._owned_order(customer, date(2026, 3, 20), "SYNTHETIC-RECON-1")
        prediction, action = evaluate_owner_silence_followup(self.owner, customer.pk, date(2026, 2, 10))
        self.assertIsNotNone(action)
        result = reconcile_owner_followup_outcomes(self.owner, customer.pk, timezone.localdate())
        self.assertEqual(result["resolved_count"], 1)
        outcome = OwnerCustomerFollowupOutcome.objects.get(prediction=prediction)
        self.assertEqual(outcome.owner_id, self.owner.pk)
        self.assertEqual(outcome.customer_id, customer.pk)
        self.assertEqual(outcome.outcome, OwnerCustomerFollowupOutcome.Outcome.NO_ORDER)
        self.assertIsNone(outcome.event_id)
        self.assertContains(self.client.get(reverse("enterprise-workbench-customer-detail", args=[customer.pk])),
                            "观察窗内未发现已核实订单记录")

    def test_scheduled_followup_is_owner_scoped_idempotent_permission_checked_and_censored(self):
        permission = Permission.objects.get(content_type__app_label="workbench", codename="change_customeraction")
        self.owner.user_permissions.add(permission)
        self.peer.user_permissions.add(permission)
        self.peer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workbench",
            codename__in=("add_customerevent", "add_customeralias", "change_customeralias", "add_customer"),
        ))
        today = timezone.localdate()
        customer, _, _ = self._owned_inquiry(order_ref="OWNER-A-BASE", buyer="Owner A scheduler buyer")
        owner_a_refs = {f"OWNER-A-ORDER-{n}" for n in range(3)}
        for days, reference in zip((100, 80, 60), sorted(owner_a_refs)):
            self._owned_order(customer, today - timedelta(days=days), reference)

        peer_client = EmailVerifiedClient()
        peer_client.force_login(self.peer)
        original_client = self.client
        try:
            self.client = peer_client
            _peer_customer, _candidate, _peer_inquiry = self._owned_inquiry(
                order_ref="OWNER-B-BASE", buyer="Owner B scheduler buyer", customer=customer,
            )
            owner_b_refs = {f"OWNER-B-ORDER-{n}" for n in range(3)}
            for days, reference in zip((95, 75, 55), sorted(owner_b_refs)):
                self._owned_order(customer, today - timedelta(days=days), reference)

            inquiry_only_customer, _, _ = self._owned_inquiry(
                order_ref="INQUIRY-ONLY", buyer="Owner B inquiry only scheduler buyer",
            )
        finally:
            self.client = original_client

        first = run_due_followups(now=today)
        self.assertEqual(first["evaluated"], 2)
        self.assertEqual(first["candidate_count"], 2)
        predictions = list(OwnerCustomerFollowupPrediction.objects.filter(customer=customer).order_by("owner_id"))
        self.assertEqual({row.owner_id for row in predictions}, {self.owner.pk, self.peer.pk})
        self.assertEqual({row.result for row in predictions}, {"recommended"})
        owner_refs = {
            row.owner_id: {entry["order_reference"] for entry in row.input_snapshot["orders"]}
            for row in predictions
        }
        self.assertEqual(owner_refs[self.owner.pk], owner_a_refs)
        self.assertEqual(owner_refs[self.peer.pk], owner_b_refs)
        self.assertEqual(OwnerCustomerFollowupAction.objects.filter(customer=customer).count(), 2)
        self.assertFalse(OwnerCustomerFollowupOutcome.objects.filter(prediction__customer=customer).exists())
        self.assertFalse(OwnerCustomerFollowupPrediction.objects.filter(customer=inquiry_only_customer).exists())

        second = run_due_followups(now=today)
        self.assertEqual(second["evaluated"], 2)
        self.assertEqual(OwnerCustomerFollowupPrediction.objects.filter(customer=customer).count(), 2)
        self.assertEqual(OwnerCustomerFollowupAction.objects.filter(customer=customer).count(), 2)

        self.peer.user_permissions.remove(permission)
        with patch(
            "enterprise_portal.owner_customer_followup_scheduler.evaluate_owner_silence_followup",
            wraps=evaluate_owner_silence_followup,
        ) as evaluated:
            denied_peer = run_due_followups(now=today)
        self.assertEqual(denied_peer["permission_revoked"], 1)
        called_owners = {call.args[0].pk for call in evaluated.call_args_list}
        self.assertEqual(called_owners, {self.owner.pk})
