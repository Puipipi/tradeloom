from datetime import date
from importlib import import_module

from django.apps import apps
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from workbench.customers import profile as archive
from workbench.customers.service import CustomerError, merge_customers
from workbench.intake.storage import INTAKE_MARKER, INTAKE_MARKER_CONTENT
from workbench.models import Customer, CustomerAction, CustomerEvent, CustomerObservationRevision
from workbench.tests.test_customer_knowledge import CustomerFixtureMixin


class EvidenceFixtureMixin(CustomerFixtureMixin):
    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        intake = root / "private" / "intake"
        intake.mkdir(parents=True)
        (intake / INTAKE_MARKER).write_text(INTAKE_MARKER_CONTENT, encoding="utf8")
        self.enterContext(override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=intake))
        self.company = self.create_customer_with_orders("Example A", ["2026-01-01", "2026-01-11", "2026-01-21"])
        self.contact = archive.add_contact(self.company, "Buyer", "contact-A")["id"]
        self.order = CustomerEvent.objects.filter(customer_id=self.company).first().pk
        self.source = self.upload()

    def upload(self):
        return archive.import_chat(self.company, SimpleUploadedFile("synthetic.txt",
            b"Buyer: Final landed price and a three-product comparison please.\n"
            b"Sales: I prefer a long PDF.\nBuyer: Quality was great, delivery late.\n"
            b"Sales: I will check back on 2026-02-06."))["source_id"]

    def observation(self, line=1, kind="explicit", aspect="price", **fields):
        citation = {"source_id": self.source, "start": line, "end": line, "speaker": "Buyer",
                    "role": "buyer", "contact_id": self.contact, "order_id": self.order}
        return {**{"citations": [citation], "kind": kind, "aspect": aspect, "statement": "Final landed price",
                "recommendation": "Prepare the requested comparison"}, **fields}

    def reviewed(self, data):
        row = archive.propose(self.company, self.source, data)
        return archive.review(self.company, row["id"], {**data, "status": "verified"})


class EvidenceTests(EvidenceFixtureMixin, TestCase):
    def test_review_traceability_and_retry(self):
        self.assertEqual(self.upload(), self.source)
        first = self.reviewed(self.observation())
        duplicate = archive.propose(self.company, self.source, self.observation(statement="Reworded"))
        self.assertEqual((first["id"], first["status"]), (duplicate["id"], "verified"))
        for aspect, mood in [("quality", "positive"), ("delivery", "negative")]:
            self.reviewed(self.observation(3, "order_feedback", aspect, sentiment=mood, outstanding=mood == "negative"))
        snapshot = archive.profile(self.company)
        self.assertEqual(len(snapshot["sources"]), 1)
        self.assertEqual({o["sentiment"] for o in snapshot["observations"]}, {"positive", "negative", "neutral"})
        feedback = next(t for t in snapshot["tasks"] if t["observation_id"])
        self.assertEqual(archive.excerpt(self.company, self.source, 3, 3)[0]["text"], "Buyer: Quality was great, delivery late.")
        archive.update_task(self.company, feedback["id"], {"owner": "Sales", "due_on": "2026-02-06", "status": "accepted"})
        task = archive.update_task(self.company, feedback["id"], {"status": "completed", "outcome": "Revised delivery plan"})
        self.assertEqual(task["owner"], "Sales")
        self.assertEqual(task["outcome"], "Revised delivery plan")
        archive.review(self.company, first["id"], {"status": "verified", "statement": "Corrected price wording"})
        self.assertEqual(CustomerObservationRevision.objects.filter(observation_id=first["id"]).count(), 3)

    def test_scope_attribution_and_pattern(self):
        other = Customer.objects.create(display_name="Example A")
        with self.assertRaises(CustomerError):
            archive.analysis_context(other.pk, self.source)
        with self.assertRaises(CustomerError):
            self.reviewed(self.observation(2))
        with self.assertRaises(CustomerError):
            self.reviewed(self.observation(kind="pattern"))
        with self.assertRaises(CustomerError):
            self.reviewed(self.observation(3, kind="order_feedback", citations=[{
                **self.observation(3)["citations"][0], "order_id": ""}]))
        row = self.reviewed(self.observation())
        merge_customers(self.company, other.pk, "Staff confirmed company merger")
        self.assertEqual(archive.propose(other.pk, self.source, self.observation())["id"], row["id"])
        self.assertEqual(archive.analysis_context(other.pk, self.source)["contacts"][0]["id"], self.contact)

    def test_commitment_and_strict_repeat_threshold(self):
        data = self.observation(4, "commitment", "followup", due_on="2026-02-06")
        data["citations"][0].update(speaker="Sales", role="staff", contact_id="")
        row = self.reviewed(data)
        self.reviewed(data)
        self.assertEqual(CustomerAction.objects.filter(observation_id=row["id"]).count(), 1)
        archive.auto_followup(self.company, date(2026, 2, 5))
        self.assertFalse(CustomerAction.objects.filter(episode__isnull=False).exists())
        archive.auto_followup(self.company, date(2026, 2, 6))
        episode = CustomerAction.objects.get(episode__isnull=False)
        archive.update_task(self.company, episode.pk, {"status": "dismissed", "outcome": "Handled offline"})
        archive.auto_followup(self.company, date(2026, 2, 7))
        self.assertEqual(CustomerAction.objects.filter(episode__isnull=False).count(), 1)

    @patch("workbench.customers.profile._client_from_settings")
    def test_confirmed_erp_identity_and_sales_order(self, factory):
        def get_record(kind, key):
            return SimpleNamespace(doctype=kind, data={"name": key, "customer": "CUST-17"},
                external_ref={"system": "erpnext", "instance_id": "test", "doctype": kind, "name": key})
        factory.return_value.get_record.side_effect = get_record
        refs = archive.bind_erp_order(self.company, self.order)
        self.assertEqual(refs["customer"]["name"], "CUST-17")
        self.assertEqual(refs["sales_order"]["doctype"], "Sales Order")
        self.assertEqual(archive.bind_erp_order(self.company, self.order), refs)
        other = self.create_customer_with_orders("Independent B", ["2026-01-01"])
        with self.assertRaises(CustomerError):
            archive.bind_erp_order(other, CustomerEvent.objects.get(customer_id=other).pk)


    def test_conflicting_order_contact_and_overlapping_pattern(self):
        orders = archive.analysis_context(self.company, self.source)["orders"]
        other_order = next(order for order in orders if order["id"] != self.order)
        buyer2 = archive.add_contact(self.company, "Second")["id"]
        text = f"[2026-01-04] Buyer: For {other_order['reference']}, please quote landed price.\n[2026-01-08] Buyer: Please quote landed price.\nSales: Please quote landed price."
        self.source = archive.import_chat(self.company, SimpleUploadedFile("more.txt", text.encode()))["source_id"]
        with self.assertRaisesMessage(CustomerError, "contradictory_order_reference"):
            self.reviewed(self.observation())
        anchor = {**self.observation()["citations"][0], "order_id": other_order["id"]}
        with self.assertRaisesMessage(CustomerError, "contradictory_contact"):
            self.reviewed(self.observation(citations=[{**anchor, "contact_id": buyer2}]))
        with self.assertRaisesMessage(CustomerError, "contradictory_contact"):
            self.reviewed(self.observation(citations=[{**anchor, "speaker": "Sales", "start": 3, "end": 3}]))
        with self.assertRaisesMessage(CustomerError, "multiple_interactions_required"):
            self.reviewed(self.observation(kind="pattern", citations=[anchor, anchor]))
        with self.assertRaisesMessage(CustomerError, "contradictory_interaction_date"):
            self.reviewed(self.observation(kind="pattern", citations=[anchor, {**anchor, "date": "2026-01-08"}]))
        valid = self.reviewed(self.observation(kind="pattern", citations=[anchor, {**anchor, "start": 2, "end": 2}]))
        self.assertEqual([c["date"] for c in valid["citations"]], ["2026-01-04", "2026-01-08"])

    def test_action_transition_routes_agree_and_legacy_episode_is_adopted(self):
        archive.auto_followup(self.company, date(2026, 2, 6))
        episode = CustomerAction.objects.get(episode__isnull=False)
        CustomerAction.objects.filter(pk=episode.pk).update(episode=None)
        migration = import_module("workbench.migrations.0021_customer_profile")
        migration.preserve_previous_followups(apps, None)
        archive.auto_followup(self.company, date(2026, 2, 7))
        self.assertEqual(CustomerAction.objects.count(), 1)
        old = f"/api/customer-actions/{episode.pk}/decision"
        new = f"/api/customers/{self.company}/profile/tasks/{episode.pk}"
        self.assertEqual(self.client.post(old, {"decision": "complete"}, content_type="application/json").status_code, 409)
        self.assertEqual(self.client.post(new, {"status": "completed"}, content_type="application/json").status_code, 409)
        task = self.client.post(new, {"status": "accepted"}, content_type="application/json").json()
        self.assertEqual(task["allowed_statuses"], ["accepted", "completed", "dismissed"])
        self.assertEqual(self.client.post(new, {"status": "suggested"}, content_type="application/json").status_code, 409)
        self.assertEqual(self.client.post(old, {"decision": "complete"}, content_type="application/json").status_code, 200)
        self.assertEqual(self.client.post(new, {"status": "accepted"}, content_type="application/json").status_code, 409)
