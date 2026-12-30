import re
from io import BytesIO
from datetime import date
from html import escape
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
    def _workbook(unit="roll", order_ref="SYNTHETIC-ORDER-REF", buyer="Synthetic buyer", *, alternatives=False):
        book = Workbook()
        sheet = book.active
        sheet.title = "private-sheet-title"
        sheet.append([buyer, order_ref, 13.50, "CNY", "SYNTHETIC-PRIVATE-CELL",
                      "Synthetic ribbon", unit, 10])
        if alternatives:
            sheet.append([None, None, 9753.25, None, None, None, "m"])
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    @staticmethod
    def _post(client, url, fields):
        token = client.cookies.get("csrftoken")
        if token:
            fields = {**fields, "csrfmiddlewaretoken": token.value}
        return client.post(url, fields)

    def _owned_inquiry(self, unit="roll", order_ref="SYNTHETIC-ORDER-REF", buyer="Synthetic buyer", customer=None,
                       *, selections=None):
        existing_candidate_ids = set(WorkbookCustomerCandidate.objects.values_list("candidate_id", flat=True))
        listing = reverse("enterprise-workbench-sources")
        self.assertEqual(self.client.get(listing).status_code, 200)
        workbook = self._workbook(unit, order_ref, buyer, alternatives=bool(selections))
        response = self._post(self.client, listing, {
            "workbook": uploaded("synthetic-inquiry.xlsx", workbook),
        })
        self.assertEqual(response.status_code, 302)
        mapping_url = response.url + "?tab=fields&type=commercial_source"
        self.assertEqual(self.client.get(mapping_url).status_code, 200)
        coordinates = {
            "party_text": "1:A1", "document_reference": "1:B1", "unit_price": "1:C1",
            "currency": "1:D1", "notes": "1:E1", "item_description": "1:F1", "unit": "1:G1",
            "quantity": "1:H1",
        }
        coordinates.update(selections or {})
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

    def test_multicell_prices_keep_field_order_without_pairing_or_private_values_on_customer_page(self):
        customer, candidate, event = self._owned_inquiry(
            unit="yd", selections={"unit_price": "1:C2\n1:C1", "unit": "1:G1\n1:G2"},
        )
        self.assertEqual(event.payload, candidate.typed_payload)
        self.assertEqual(event.source_refs["provenance"], candidate.provenance)
        mapping = WorkbookCustomerCandidate.objects.get(candidate=candidate).source.mapping
        source = reverse("enterprise-workbench-source-detail", args=[mapping.workbook_id],
                         query={"tab": "fields", "type": "commercial_source", "mapping": mapping.revision})
        readback = self.client.get(source)
        self.assertEqual(readback.status_code, 200)
        by_field = {row["name"]: [(item["source"]["coordinate"], item["value"]) for item in row["values"]]
                    for row in readback.context["candidate_rows"]}
        self.assertEqual(by_field["单价"], [("C2", "9753.25"), ("C1", "13.5")])
        self.assertEqual(by_field["单位"], [("G1", "yd"), ("G2", "m")])
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(detail)
        for private in ("9753.25", "private-sheet-title", "SYNTHETIC-PRIVATE-CELL"):
            self.assertNotContains(page, private)
        self.assertContains(page, "单价：1:C2、1:C1")
        self.assertContains(page, "单位：1:G1、1:G2")
        self.assertContains(page, "单价与单位未逐项配对")
        self.assertContains(page, 'href="' + source.replace("&", "&amp;") + '"')
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        self.assertNotContains(peer.get(detail), str(mapping.workbook_id))
        self.assertEqual(peer.get(source).status_code, 404)
        CustomerAlias.objects.filter(pk=event.alias_id).update(customer=None, decision=CustomerAlias.Decision.REJECTED)
        self.assertNotContains(self.client.get(detail), "单价：1:C2、1:C1")
        self.assertNotContains(self.client.get(detail), str(mapping.workbook_id))

    def test_multicell_prices_never_seed_cost_or_choose_a_unit_from_alternatives(self):
        for prices, units, expected_unit, expected_quantity in (
            ("1:C2\n1:C1", "1:G1\n1:G2", "", ""),
            ("1:C2\n1:C1", "1:G1", "yd", "10"),
            ("1:C2", "1:G1\n1:G2", "", ""),
        ):
            with self.subTest(prices=prices, units=units):
                customer, _, event = self._owned_inquiry(
                    unit="yd", buyer=f"Synthetic buyer {len(prices)} {len(units)}",
                    selections={"unit_price": prices, "unit": units},
                )
                detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
                saved = self._post(self.client, detail, {
                    "operation": "save_customer_review", "event_id": event.pk,
                    "reviewed_fields": ["party_text", "unit", "unit_price", "quantity"],
                    "unsupported_fields": [], "assessment": "quote_ready", "note": "Synthetic review.",
                })
                self.assertEqual(saved.status_code, 302)
                review = OwnerCustomerEvidenceReview.objects.get(event=event)
                query = {"customer": customer.pk, "inquiry": event.pk, "review": review.pk}
                quote = self.client.get(reverse("enterprise-owner-quote-drafts"), query)
                sourcing = self.client.get(reverse("enterprise-owner-quote-sourcing"), query)
                self.assertEqual(quote.status_code, 200)
                self.assertEqual(sourcing.status_code, 200)
                self.assertEqual(quote.context["new_initial"].get("quote_unit", ""), expected_unit)
                self.assertEqual(quote.context["new_tier_rows"][0]["quantity"], expected_quantity)
                self.assertFalse(any(row["cost"] for row in quote.context["new_tier_rows"]))
                self.assertContains(quote, f'name="quote_unit" required maxlength="80" value="{expected_unit}"')
                self.assertEqual(sourcing.context["initial"]["quote_unit"], expected_unit)
                self.assertEqual(sourcing.context["tier_inputs"][0], expected_quantity)
                self.assertEqual(re.findall(r'name="quote_unit" value="(\w+)" required checked',
                                            sourcing.content.decode()), [expected_unit] if expected_unit else [])
                for page, key in ((quote, "inquiry_origin"), (sourcing, "source_origin")):
                    self.assertNotIn("unit_price", page.context[key]["field_sources"])
                    self.assertNotContains(page, "9753.25")
                self.assertContains(self.client.get(detail), "单价与单位未逐项配对")

    def test_owner_review_keeps_exact_private_source_and_blocks_other_owner_and_registrar(self):
        customer, candidate, event = self._owned_inquiry()
        detail_url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-testid="owner-customer-inquiry"')
        self.assertNotContains(page, "单价与单位未逐项配对")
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
                "Buyer: SKU-EVIDENCE 目标价 USD 1.25/米，9月8日到货。\n"
                "Observer: NOT-CITED-SYNTHETIC-LINE"
            ),
        })
        self.assertContains(response, "保存这份评估与引用行")
        save_form = response.content.decode().split('name="confirmation"', 1)[0].rsplit("<form", 1)[-1]
        self.assertIn(f'action="{escape(detail_url)}"', save_form)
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
        self.assertContains(page, "买方需求速览")
        self.assertContains(page, "目标价 USD 1.25/米（第 3 行）")
        self.assertContains(page, "9月8日到货（第 3 行）")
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

    def _reviewed_sourcing_form(self):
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
        self.assertContains(start, 'name="quote_unit" value="yd" required checked')
        return detail_url, event, route, start

    def test_sourcing_retry_retains_review_and_edited_fields_until_corrected(self):
        from html.parser import HTMLParser

        class SourcingInputs(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "input" and ("checked" in attrs or attrs.get("type") != "radio"):
                    self.fields[attrs["name"]] = attrs.get("value", "")
                elif tag == "option" and ("selected" in attrs or "mode" not in self.fields):
                    self.fields["mode"] = attrs["value"]

            def read(self, response):
                self.fields = {}
                self.feed(response.content.decode())
                return self.fields

        _, _, route, start = self._reviewed_sourcing_form()
        fields = SourcingInputs().read(start)
        self.assertEqual(fields["quantity_1"], "10")
        fields.update(customer_label="Synthetic A & B", item_label='Ribbon "A" <blue>',
                      specification="38 mm blue", mode="dye", quote_unit="m",
                      quantity_1="12.50", quantity_2="20", quantity_3="30", quantity_4="40", quantity_5="50")

        def submit(data):
            return self.client.post(route, urlencode(data), content_type="application/x-www-form-urlencoded")

        for field, mistake in (("quantity_2", "2O"), ("quantity_1", "0"), ("specification", "   ")):
            with self.subTest(field=field):
                attempted = {**fields, field: mistake}
                failed = submit(attempted)
                self.assertEqual(failed.status_code, 400)
                self.assertFalse(OwnerQuoteSourcing.objects.exists())
                retry = SourcingInputs().read(failed)
                self.assertTrue(retry.get("source_token") == start.context["source_token"])
                changed = [name for name, value in attempted.items()
                           if name != "csrfmiddlewaretoken" and retry.get(name) != value]
                self.assertEqual(changed, [])
                self.assertContains(failed, "来源：当前已复核", status_code=400)
                retry[field] = fields[field]
                fields = retry

        saved = submit(fields)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(submit(fields).url, saved.url)
        sourcing = OwnerQuoteSourcing.objects.get()
        self.assertEqual(sourcing.origin, start.context["source_origin"])
        self.assertEqual(sourcing.requirements["quantities"], ["12.50", "20", "30", "40", "50"])
        self.assertEqual(sourcing.requirements["quote_unit"], "m")
        self.assertEqual(sourcing.requirements["mode"], "dye")

    def test_sourcing_retry_never_reuses_invalid_or_foreign_evidence(self):
        _, _, route, start = self._reviewed_sourcing_form()
        peer = EmailVerifiedClient(enforce_csrf_checks=True)
        peer.force_login(self.peer)
        self.assertEqual(peer.get(route).status_code, 200)
        token = start.context["source_token"]
        for case, client, source, expected in (
            ("tampered", self.client, token + "x", 409), ("duplicate", self.client, [token, token], 400),
            ("foreign", peer, token, 400), ("empty", self.client, "", 409),
        ):
            with self.subTest(case=case):
                fields = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value,
                          "action": "create_sourcing", "request_key": uuid4().hex, "source_token": source,
                          "customer_label": "Synthetic buyer", "item_label": "Ribbon", "quote_unit": "yd",
                          "specification": "38 mm", "mode": "stock", "quantity_1": "10",
                          **{f"quantity_{i}": "" for i in range(2, 6)}}
                failed = client.post(route, urlencode(fields, doseq=True), content_type="application/x-www-form-urlencoded")
                self.assertEqual([row.origin["type"] for row in OwnerQuoteSourcing.objects.all()], [])
                self.assertEqual(failed.status_code, expected)
                self.assertFalse(b'name="source_token"' in failed.content)
                self.assertFalse(b'value="create_sourcing"' in failed.content)

    def test_latest_quote_ready_inquiry_opens_supplier_sourcing_and_stop_blocks_new_linked_quote(self):
        detail_url, event, route, start = self._reviewed_sourcing_form()
        amount = re.search(r'name="quantity_1"[^>]*value="([^"]*)"', start.content.decode())
        self.assertIsNotNone(amount)
        self.assertEqual(amount.group(1), "10")
        origin = start.context["source_origin"]
        source_token = start.context["source_token"]
        key = uuid4().hex
        fields = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
            "action": "create_sourcing", "request_key": key, "source_token": source_token,
            "customer_label": "Synthetic buyer", "item_label": "Synthetic ribbon", "quote_unit": "yd",
            "specification": "38mm synthetic", "mode": "stock", "quantity_1": amount.group(1),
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
        self.assertFalse(b'name="source_token"' in blocked.content)
        self.assertFalse(b'value="create_sourcing"' in blocked.content)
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

    def test_owner_evidence_query_growth_and_binding_guards(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from enterprise_portal.customer_evidence import owner_customer_evidence_context, owner_customer_profile_context
        from enterprise_portal.models import WorkbookFieldMapping

        customer, candidate, first = self._owned_inquiry()
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        saved = self._post(self.client, detail, {
            "operation": "save_owner_customer_profile_evidence", "event_id": first.pk,
            "dimension": "price", "signal": "single_quote", "basis": "customer_stated",
            "status": "confirmed", "stance": "supports", "source_fields": ["unit_price"],
            "request_key": uuid4().hex, "expected_revision": "0", "note": "Synthetic.",
        })
        self.assertEqual(saved.status_code, 302)
        # A current workbook alone cannot validate an order with broken event references.
        CustomerEvent.objects.create(
            customer=customer, alias=first.alias, source_candidate=candidate, event_type=CustomerEvent.Kind.ORDER,
            occurred_on=timezone.localdate(), source_refs={}, dedupe_key=sha256(uuid4().bytes).hexdigest(),
        )
        ids = [first.pk]

        def read():
            with CaptureQueriesContext(connection) as queries:
                profile = owner_customer_profile_context(self.owner, customer.pk)
                evidence = owner_customer_evidence_context(self.owner, customer.pk)
            self.assertEqual([row["id"] for row in profile["owner_profile_events"]], ids)
            self.assertEqual([row["id"] for row in evidence["owner_inquiries"]], ids)
            self.assertEqual(evidence["owner_inquiry_page"].paginator.count, len(ids))
            return len(queries), profile

        read()  # Warm permission checks.
        for number in range(1, 5):
            _, _, event = self._owned_inquiry(customer=customer, order_ref=f"Ref {number}", buyer=f"Buyer {number}")
            ids.insert(0, event.pk)
            if number == 1:
                small, _ = read()
        larger, profile = read()
        self.assertEqual([row.event_id for row in profile["owner_profile_active"]], [first.pk])
        self.assertLessEqual(larger, small)

        mapping = candidate.workbook_customer_handoff.source.mapping
        WorkbookFieldMapping.objects.create(
            workbook=mapping.workbook, snapshot=mapping.snapshot, candidate_type=mapping.candidate_type,
            revision=mapping.revision + 1, mapping=mapping.mapping, mapping_sha256=mapping.mapping_sha256,
        )
        ids.remove(first.pk)
        CustomerAlias.objects.filter(pk=event.alias_id).update(customer=None, decision=CustomerAlias.Decision.REJECTED)
        ids.remove(event.pk)
        _, profile = read()
        self.assertFalse(profile["owner_profile_active"])
        self.assertTrue(profile["owner_profile_history"][0].profile_stale)

    def test_private_inquiry_page_scopes_before_count_and_keeps_older_actions(self):
        from enterprise_portal.customer_evidence import _owned_inquiry_source

        customer, candidate, oldest = self._owned_inquiry(order_ref="Oldest", buyer="First")
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        for number in range(99):
            self._owned_inquiry(customer=customer, order_ref=f"Ref {number}", buyer=f"Source {number}")
        self.peer.user_permissions.add(*self.owner.user_permissions.all())
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        with patch.object(self, "client", peer):
            _, foreign, other = self._owned_inquiry(customer=customer, order_ref="Foreign", buyer="Other owner")
        boundary = self.client.get(detail)
        with self.subTest(scope="100 own and one other"):
            self.assertEqual(len(boundary.context["owner_inquiries"]), 100)
            self.assertNotContains(boundary, 'data-testid="owner-inquiry-pagination"')
            self.assertEqual(self.client.get(detail + "?inquiry_page=2").status_code, 404)
        _, _, latest = self._owned_inquiry(customer=customer, order_ref="Newest", buyer="Latest")
        filters = urlencode({"q": "A & B", "page": 3, "sort": "-created", "tab": "overview", "events": 2})
        first = detail + "?" + filters
        second = first + "&inquiry_page=2"
        page = self.client.get(first)
        with self.subTest(scope="newest first"):
            ids = [item["id"] for item in page.context["owner_inquiries"]]
            self.assertEqual(len(ids), 100)
            self.assertEqual(ids[0], latest.pk)
            self.assertNotIn(oldest.pk, ids)
            self.assertNotIn(other.pk, ids)
            self.assertContains(page, 'data-testid="owner-inquiry-pagination"')
            self.assertContains(page, f'href="?{escape(filters)}&amp;inquiry_page=2#owner-customer-evidence-heading"')
        with self.subTest(scope="peer"):
            own = peer.get(detail)
            self.assertEqual([i["id"] for i in own.context["owner_inquiries"]], [other.pk])
            self.assertNotContains(own, 'data-testid="owner-inquiry-pagination"')
            self.assertEqual(peer.get(detail + "?inquiry_page=2").status_code, 404)
        with patch("enterprise_portal.customer_evidence._owned_inquiry_source", wraps=_owned_inquiry_source) as source:
            page = self.client.get(second)
        self.assertEqual(page.status_code, 200)
        self.assertEqual([item["id"] for item in page.context["owner_inquiries"]], [oldest.pk])
        self.assertEqual(source.call_count, 1)
        self.assertContains(page, f'href="?{escape(filters)}&amp;inquiry_page=1#owner-customer-evidence-heading"')
        self.assertContains(page, f'action="{escape(second)}"', count=2)
        self.assertNotIn("inquiry_page", page.context["directory_url"])
        self.assertEqual(page.context["event_page"].number, 2)
        self.assertIn("inquiry_page=2", page.context["tab_urls"]["analysis"])
        self.assertIn("events=2", page.context["tab_urls"]["analysis"])
        origin = detail + f"?from_candidate={candidate.pk}&inquiry_page=2"
        page = self.client.get(origin)
        self.assertContains(page, "返回商业候选")
        self.assertContains(page, f'action="{escape(origin)}"', count=2)
        self.assertNotContains(self.client.get(origin.replace(candidate.pk, foreign.pk)), foreign.pk)
        confirmation = self._inquiry_preview_confirmation(origin, oldest)
        post = {"operation": "save_owner_inquiry_assessment", "event_id": oldest.pk, "confirmation": confirmation}
        self.assertRedirects(self._post(self.client, origin, post), origin, fetch_redirect_response=False)
        self.assertContains(self.client.get(origin), 'data-testid="owner-inquiry-assessment-saved"')
        self.assertEqual(OwnerInquiryAssessment.objects.get().event_id, oldest.pk)
        fields = {"operation": "save_customer_review", "assessment": "needs_information",
                  "event_id": oldest.pk, "reviewed_fields": ["party_text"], "note": "Synthetic oldest"}
        self.assertRedirects(self._post(self.client, second, fields), second, fetch_redirect_response=False)
        review = OwnerCustomerEvidenceReview.objects.get()
        self.assertEqual(review.event_id, oldest.pk)
        reminder = {"operation": "create_owner_inquiry_followup", "review_id": review.pk,
                    "reminder_text": "Synthetic reminder", "due_on": ""}
        self.assertRedirects(self._post(self.client, second, reminder), second, fetch_redirect_response=False)
        self.assertEqual(OwnerCustomerInquiryFollowup.objects.get().review_id, review.pk)
        self.assertEqual(self._post(self.client, second, {**fields, "event_id": other.pk}).status_code, 404)
        self.assertEqual(OwnerCustomerEvidenceReview.objects.count(), 1)

    def test_inquiry_page_rejects_invalid_queries_before_saving(self):
        customer, _, event = self._owned_inquiry()
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        fields = {"operation": "save_customer_review", "assessment": "needs_information",
                  "event_id": event.pk, "reviewed_fields": ["party_text"], "note": "Invalid page"}
        for value in ("", "0", "-1", "2.1", "x", "1&inquiry_page=2", "1000000000", "2"):
            with self.subTest(value=value):
                url = detail + "?inquiry_page=" + value
                expected = 404 if value == "2" else 400
                self.assertEqual(self.client.get(url).status_code, expected)
                self.assertEqual(self._post(self.client, url, fields).status_code, expected)
        self.assertFalse(OwnerCustomerEvidenceReview.objects.exists())

    def test_off_page_reviews_and_reminders_batch_without_expanding_actions(self):
        from django.core.paginator import Paginator
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from enterprise_portal.customer_evidence import (
            create_owner_customer_inquiry_followup, owner_customer_evidence_context, save_owner_customer_review,
        )

        customer = Customer.objects.create(display_name="Synthetic deep history")
        events = [self._owned_inquiry(customer=customer, buyer=f"Buyer {i}", order_ref=f"Ref {i}")[2]
                  for i in range(6)]

        def review(event, assessment):
            return save_owner_customer_review(
                self.owner, customer.pk, event.pk, reviewed_fields=["party_text"], unsupported_fields=[],
                assessment=assessment, note="",
            )

        def read():
            # Use a smaller real paginator so the fixture can reach page two with six workbooks.
            with patch("enterprise_portal.customer_evidence.Paginator", side_effect=lambda rows, size: Paginator(rows, 1)):
                with CaptureQueriesContext(connection) as queries:
                    result = owner_customer_evidence_context(self.owner, customer.pk, inquiry_page=2)
            self.assertEqual([row["id"] for row in result["owner_inquiries"]], [events[4].pk])
            return len(queries), result

        reminder = review(events[0], "needs_information")
        task = create_owner_customer_inquiry_followup(self.owner, customer.pk, reminder.pk, "Synthetic reminder")
        small, result = read()
        self.assertEqual([row.pk for row in result["owner_inquiry_followups"]], [task.pk])
        for event in events[1:4]:
            review(event, "quote_ready")
        large, result = read()
        self.assertEqual([row.event_id for row in result["owner_quote_ready_inquiry_reviews"]],
                         [event.pk for event in reversed(events[1:4])])
        self.assertLessEqual(large, small)

        # A reminder can outlive its review window. It must not reopen an off-page quote.
        review(events[0], "quote_ready")
        for _ in range(50):
            review(events[1], "stop_quote")
        _, result = read()
        self.assertTrue(result["owner_inquiry_followups"][0].is_stale)
        self.assertFalse(result["owner_quote_ready_inquiry_reviews"])
        CustomerAlias.objects.filter(pk=events[0].alias_id).update(customer=None, decision=CustomerAlias.Decision.REJECTED)
        _, result = read()
        self.assertFalse(result["owner_inquiry_followups"])
        self.assertEqual(result["owner_inquiry_page"].paginator.count, 5)

    def test_history_window_does_not_hide_current_actions_or_reuse_a_stopped_review(self):
        from enterprise_portal.customer_evidence import (
            create_owner_customer_inquiry_followup, owner_customer_inquiry_followups, save_owner_customer_review,
        )

        customer = Customer.objects.create(display_name="Synthetic long history")
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])

        def inquiry(key):
            return self._owned_inquiry(customer=customer, buyer=f"Buyer {key}", order_ref=key, unit="yd")[2]

        def review(event, assessment, note=""):
            return save_owner_customer_review(
                self.owner, customer.pk, event.pk, reviewed_fields=["party_text", "unit", "quantity"],
                unsupported_fields=[], assessment=assessment, note=note,
            )

        ready = review(inquiry("Ready"), "quote_ready", "Earlier active evidence")
        needs = review(inquiry("Missing"), "needs_information")
        open_review = review(inquiry("Pending"), "needs_information")
        active = create_owner_customer_inquiry_followup(self.owner, customer.pk, open_review.pk, "Open synthetic task")
        with self.subTest(choice="current reminder readback"):
            self.assertFalse(owner_customer_inquiry_followups(self.owner, customer.pk)[0].is_stale)
        stopped = review(inquiry("Stopped"), "quote_ready")
        review(stopped.event, "stop_quote")
        for index in range(5):
            event = inquiry(f"Rework {index}")
            for version in range(10):
                row = review(event, "needs_information")
                create_owner_customer_inquiry_followup(self.owner, customer.pk, row.pk, f"Revision {version}")
            review(event, "stop_quote")

        page = self.client.get(detail)
        history = page.context["owner_evidence_reviews"]
        self.assertEqual(len(history), 50)
        self.assertNotIn(ready, history)
        query = {"customer": customer.pk, "inquiry": ready.event_id, "review": ready.pk}
        links = {route: reverse(route, query=query) for route in (
            "enterprise-owner-quote-drafts", "enterprise-owner-quote-sourcing",
        )}
        for route, url in links.items():
            opened = self.client.get(url)
            self.assertEqual(opened.status_code, 200)
            origin = opened.context["inquiry_origin" if route.endswith("drafts") else "source_origin"]
            self.assertEqual(origin["source_candidate_id"], str(ready.source_candidate_id))
            with self.subTest(route=route):
                self.assertContains(page, 'href="' + url.replace("&", "&amp;") + '"', count=1)
        with self.subTest(choice="reminder"):
            self.assertEqual(page.context["owner_inquiry_followup_reviews"], [needs])
            self.assertContains(page, f'<option value="{needs.pk}">', count=1)
        with self.subTest(choice="open"):
            self.assertContains(page, f'name="followup_id" value="{active.pk}"', count=1)
        with self.subTest(choice="older current evidence"):
            self.assertContains(page, "Earlier active evidence", count=1)
            self.assertContains(page, "复核字段：客户称呼、数量、单位")
        self.assertNotContains(page, f"review={stopped.pk}")
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        other = peer.get(detail)
        for marker in ("Earlier active evidence", "Open synthetic task", str(ready.pk), str(needs.pk)):
            self.assertNotContains(other, marker)
        for url in links.values():
            self.assertEqual(peer.get(url).status_code, 404)
        CustomerAlias.objects.filter(pk=ready.event.alias_id).update(customer=None, decision=CustomerAlias.Decision.REJECTED)
        revoked = self.client.get(detail)
        self.assertNotContains(revoked, "Earlier active evidence")
        self.assertNotContains(revoked, f"review={ready.pk}")
        for url in links.values():
            self.assertEqual(self.client.get(url).status_code, 404)
        completed = self._post(self.client, detail, {
            "operation": "complete_owner_inquiry_followup", "followup_id": active.pk, "expected_status": "open",
        })
        self.assertEqual(completed.status_code, 302)
        self.assertNotContains(self.client.get(detail), f'name="followup_id" value="{active.pk}"')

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

    def test_reorder_review_does_not_create_or_replay_stale_suggestions(self):
        from enterprise_portal.customer_followups import reorder_review, evaluate_owner_silence_followup
        from enterprise_portal.models import OwnerCustomerProfile, OwnerCustomerFollowupPrediction
        today=timezone.localdate()
        customer,_,_=self._owned_inquiry(order_ref="SOURCE")
        for i in (60,50,40):
            self._owned_order(customer,today-timedelta(days=i),f"PRIVATE-REORDER-{i}")
        _,action=evaluate_owner_silence_followup(self.owner,customer.pk,today-timedelta(days=1))
        self.assertIsNotNone(action)
        target=reverse("enterprise-trade-operations")+"?report=risks"
        self.assertContains(self.client.get(target),"待复查建议 1 条")
        count=OwnerCustomerFollowupPrediction.objects.count()
        page=self.client.get(target+"&review=1")
        self.assertContains(page,"距最近一单 40 天")
        self.assertNotContains(page,"PRIVATE-REORDER")
        self.assertEqual(reorder_review(self.peer,today)["total"],0)
        profile,_=OwnerCustomerProfile.objects.get_or_create(owner=self.owner,customer=customer)
        profile.archived=True
        profile.save()
        self.assertEqual(reorder_review(self.owner,today)["total"],0)
        profile.archived=False
        profile.details={"outreach":"stop"}
        profile.save()
        self.assertEqual(reorder_review(self.owner,today)["total"],0)
        self.assertIsNone(evaluate_owner_silence_followup(self.owner,customer.pk,today-timedelta(days=1))[1])
        from enterprise_portal.customer_followups import transition_owner_followup_action
        from workbench.customers.service import CustomerError
        with self.assertRaises(CustomerError) as exc:
            transition_owner_followup_action(self.owner,customer.pk,action.pk,"suggested","accept","stop-test")
        self.assertEqual(exc.exception.code,"followup_paused")
        profile.details={}
        profile.save()
        from workbench.models import Customer
        old=Customer.objects.create(display_name="旧客户",merged_into=customer)
        stop=OwnerCustomerProfile.objects.create(owner=self.owner,customer=old,details={"outreach":"stop"})
        self.assertEqual(reorder_review(self.owner,today)["total"],0)
        self.assertIsNone(evaluate_owner_silence_followup(self.owner,customer.pk,today-timedelta(days=1))[1])
        with self.assertRaises(CustomerError) as exc:
            transition_owner_followup_action(self.owner,customer.pk,action.pk,"suggested","accept","merge-test")
        self.assertEqual(exc.exception.code,"followup_paused")
        profile.details={"reviewed_stops":[stop.pk]}
        profile.save()
        self._owned_order(customer,today,"PRIVATE-REORDER-NEW")
        result=reorder_review(self.owner,today,"1")
        self.assertEqual(result["skipped"],1)
        self.assertFalse(result["rows"])
        self.assertEqual(OwnerCustomerFollowupPrediction.objects.count(),count)
        evaluate_owner_silence_followup(self.owner,customer.pk,today)
        self.assertEqual(reorder_review(self.owner,today)["total"],0)

    def test_new_inquiry_refreshes_reorder_suggestion_without_doubling_directory_count(self):
        from enterprise_portal.customer_followups import (
            evaluate_owner_silence_followup, owner_open_followup_counts, reorder_review,
        )
        from enterprise_portal.models import OwnerCustomerFollowupAction, OwnerCustomerProfile

        today = timezone.localdate()
        buyer, _, _ = self._owned_inquiry(order_ref="REPEAT", buyer="Repeat synthetic")
        for age in (37, 27, 17):
            self._owned_order(buyer, today-timedelta(days=age), f"ORD-{age}")
        old, first = evaluate_owner_silence_followup(self.owner, buyer.pk, today-timedelta(days=1))
        new, current = evaluate_owner_silence_followup(self.owner, buyer.pk, today)
        self.assertEqual(old.input_snapshot["orders"], new.input_snapshot["orders"])
        self.assertNotEqual(first.pk, current.pk)
        self.assertEqual(owner_open_followup_counts(self.owner, [buyer.pk])[buyer.pk], 1)
        self.assertEqual(reorder_review(self.owner, today)["total"], 1)
        profile, _ = OwnerCustomerProfile.objects.get_or_create(owner=self.owner, customer=buyer)
        profile.details = {"outreach": "stop"}
        profile.save()
        self.assertEqual(owner_open_followup_counts(self.owner, [buyer.pk])[buyer.pk], 0)
        self.assertEqual(reorder_review(self.owner, today)["total"], 0)
        self.assertEqual(OwnerCustomerFollowupAction.objects.filter(owner=self.owner, customer=buyer).count(), 2)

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

    def test_saved_prediction_labels_follow_stored_rule_and_hide_unknown_values(self):
        customer, _, _ = self._owned_inquiry(order_ref="HISTORY-BASE")
        self._owned_order(customer, date(2026, 1, 1), "HISTORY-ONE")
        prediction, _ = evaluate_owner_silence_followup(self.owner, customer.pk, date(2026, 1, 1))
        OwnerCustomerFollowupPrediction.objects.create(
            owner=self.owner, customer=customer, predicted_on=date(2026, 1, 2),
            rule_id=prediction.rule_id, rule_version="private-version", inputs_hash="b" * 64,
            result=prediction.result, input_snapshot={"rule": {"threshold_days": "private-threshold"}},
        )
        url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        page = self.client.get(url, {"tab": "analysis"})
        self.assertContains(page, "订单沉默期 · v1")
        self.assertContains(page, "0 / —")
        self.assertNotContains(page, prediction.rule_id)
        self.assertNotContains(page, "private-version")
        self.assertNotContains(page, "private-threshold")
        self.assertEqual([row.rule_label for row in page.context["predictions"]], ["—", "订单沉默期 · v1"])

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

    def test_owner_backtest_uncertain_order_does_not_become_missed_sale(self):
        customer, _, _ = self._owned_inquiry(order_ref="BASE-REVIEW")
        for day in (1, 11, 21):
            self._owned_order(customer, date(2026, 1, day), f"REVIEW-{day}")
        cutoff = date(2026, 2, 10)
        prediction, _ = evaluate_owner_silence_followup(self.owner, customer.pk, cutoff)
        self._owned_order(customer, date(2026, 2, 18), "REVIEW-1")
        self._owned_order(customer, date(2026, 4, 1), "AFTER-WINDOW")
        replay = owner_followup_backtest(self.owner, customer.pk, cutoff, cutoff)
        self.assertEqual(replay["rows"][0]["order_count"], 3)
        self.assertTrue(replay["rows"][0]["needs_review"])
        self.assertEqual(replay["rows"][0]["outcome"], "censored")
        self.assertIsNone(replay["summary"]["hit_rate"])
        self.assertEqual(reconcile_owner_followup_outcomes(self.owner, customer.pk)["resolved_count"], 0)
        self.assertFalse(OwnerCustomerFollowupOutcome.objects.filter(prediction=prediction).exists())
        self._owned_order(customer, date(2026, 3, 1), "ACTUAL")
        self.assertEqual(reconcile_owner_followup_outcomes(self.owner, customer.pk)["resolved_count"], 1)
        self.assertEqual(OwnerCustomerFollowupOutcome.objects.get(prediction=prediction).outcome,
                         OwnerCustomerFollowupOutcome.Outcome.ORDER_PLACED)

    def test_owner_backtest_limit_counts_endpoints_and_missing_references(self):
        from workbench.customers.service import CustomerError
        customer, _, _ = self._owned_inquiry(order_ref="BASE-MISSING")
        cutoff = date(2026, 1, 1)
        self._owned_order(customer, date(2026, 1, 5), "")
        self._owned_order(customer, date(2026, 3, 1), "AFTER-WINDOW")
        replay = owner_followup_backtest(self.owner, customer.pk, cutoff, cutoff + timedelta(days=99), 1)
        self.assertEqual(len(replay["rows"]), 100)
        self.assertTrue(replay["rows"][0]["needs_review"])
        self.assertFalse(replay["rows"][6]["needs_review"])
        with self.assertRaises(CustomerError):
            owner_followup_backtest(self.owner, customer.pk, cutoff, cutoff + timedelta(days=100), 1)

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
