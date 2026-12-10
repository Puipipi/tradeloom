from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from enterprise_portal.models import OwnerCustomerEvidenceReview, WorkbookCustomerCandidate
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
    def _workbook():
        book = Workbook()
        sheet = book.active
        sheet.title = "private-sheet-title"
        sheet.append(["Synthetic buyer", "SYNTHETIC-ORDER-REF", 13.50, "CNY", "SYNTHETIC-PRIVATE-CELL"])
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    @staticmethod
    def _post(client, url, fields):
        token = client.cookies.get("csrftoken")
        if token:
            fields = {**fields, "csrfmiddlewaretoken": token.value}
        return client.post(url, fields)

    def _owned_inquiry(self):
        listing = reverse("enterprise-workbench-sources")
        self.assertEqual(self.client.get(listing).status_code, 200)
        response = self._post(self.client, listing, {
            "workbook": uploaded("synthetic-inquiry.xlsx", self._workbook()),
        })
        self.assertEqual(response.status_code, 302)
        mapping_url = response.url + "?tab=fields&type=commercial_source"
        self.assertEqual(self.client.get(mapping_url).status_code, 200)
        coordinates = {
            "party_text": "1:A1", "document_reference": "1:B1", "unit_price": "1:C1",
            "currency": "1:D1", "notes": "1:E1",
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
        candidate = WorkbookCustomerCandidate.objects.get().candidate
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
