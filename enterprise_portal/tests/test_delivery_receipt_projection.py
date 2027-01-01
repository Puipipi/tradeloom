"""A workflow receipt, a file decision and an order release have different identities."""
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import trade_practice
from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from workbench.delivery.service import (
    DeliveryConflict, complete_workflow_with_deliverables, list_workflow_deliverables, review_delivery_bundle,
)
from workbench.models import ArtifactVersion, EventLog, WorkflowStep

from . import test_home_overview as overview
from .delivery_fixtures import copy_order_steps
from .test_workflow_delivery_review import prepare_delivery_review


class DeliveryReceiptProjectionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(overview.HomeOverviewTests.setUpTestData.__func__)
    order = overview.HomeOverviewTests.order

    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root / "media", TRADELOOM_ARTIFACT_ROOT=root / "files"))
        self.today = timezone.localdate()
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-delivery-versions")
        self.a, self.sa = prepare_delivery_review("同名批次")
        self.b, self.sb = prepare_delivery_review("同名批次")

    def approve(self, flow, step):
        review_delivery_bundle(flow, step, decision="approve", reviewer="synthetic-review")
        ids = list(ArtifactVersion.objects.filter(artifact__task_id=flow, status="approved")
                   .order_by("pk").values_list("pk", flat=True))
        self.assertEqual(len(ids), 5)
        return ids

    def catalog(self, approved, *, message="Unexpected approved download"):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        rows = page.context["rows"]
        self.assertEqual(len(rows), 10)
        self.assertEqual({r["version_id"] for r in rows if r["approved"]}, set(approved), message)
        self.assertEqual(page.content.decode().count("下载已批准版本"), len(approved))
        for text in ("客户已验收", "客户已签收", "已发给客户", "已放单", "已收款"):
            self.assertNotContains(page, text)
        return rows

    def switch_receipt(self, kind, ids):
        event = EventLog.objects.get(task_id=self.a, event_type=kind)
        event.payload_summary["refs"]["artifact_version_ids"] = ids
        event.save(update_fields=["payload_summary"])

    def test_switched_review_receipt_suppresses_only_the_wrong_batch_approval(self):
        first = self.approve(self.a, self.sa)
        second = self.approve(self.b, self.sb)
        self.catalog(first + second)
        self.switch_receipt("delivery_bundle_reviewed", second)
        self.assertIsNone(list_workflow_deliverables(self.a)["delivery_review_summary"])
        with self.assertRaises(DeliveryConflict):
            complete_workflow_with_deliverables(self.a)
        detail = self.client.get(reverse("enterprise-workflow-detail", args=[self.a]))
        self.assertContains(detail, "审核记录与当前交付版本不一致")
        before = list(EventLog.objects.order_by("pk").values_list("pk", "payload_summary"))
        rows = self.catalog(second, message="Foreign receipt still advertised as approved")
        flagged = [r for r in rows if r["workflow_id"] == self.a]
        self.assertCountEqual([r["version_id"] for r in flagged], first)
        for row in flagged:
            self.assertEqual(row["status_label"], "版本待核对")
            self.assertEqual(self.client.get(row["download_url"]).status_code, 200)
            swapped = reverse("enterprise-delivery-download", args=[self.b, row["version_id"]])
            self.assertEqual(self.client.get(swapped).status_code, 404)
        self.assertEqual(list(EventLog.objects.order_by("pk").values_list("pk", "payload_summary")), before)
        self.switch_receipt("delivery_bundle_reviewed", first)
        self.catalog(first + second)

    def test_generation_with_surplus_reference_cannot_label_an_approved_catalog(self):
        first = self.approve(self.a, self.sa)
        step = WorkflowStep.objects.get(pk=self.sa)
        step.output_refs["artifact_version_ids"].append(first[0])
        step.save(update_fields=["output_refs"])
        self.assertIsNone(list_workflow_deliverables(self.a)["delivery_review_summary"])
        self.catalog([], message="Repeated generation ID still advertised as approved")

    def test_completion_receipt_is_separate_from_exact_file_approval(self):
        first = self.approve(self.a, self.sa)
        complete_workflow_with_deliverables(self.a)
        second = self.approve(self.b, self.sb)
        self.switch_receipt("workflow_delivery_completed", second)
        with self.assertRaises(DeliveryConflict):
            complete_workflow_with_deliverables(self.a)
        self.assertEqual(list_workflow_deliverables(self.a)["delivery_review_summary"]["artifact_version_ids"], first)
        self.catalog(first + second)
        self.assertEqual(EventLog.objects.filter(event_type="workflow_delivery_completed").count(), 1)

    @override_settings(ROOT_URLCONF="workbench.urls", MIDDLEWARE=[])
    def dispatch(self):
        client = Client()
        key = token_hex(32)
        recipient = {"agent_id": "product", "session_id": "s2", "agent_preset": "tradeloom-product"}

        def post(route, body, status=200):
            response = client.post("/api/dispatches" + route, body, content_type="application/json",
                                   HTTP_X_TRADELOOM_NATIVE_BRIDGE=key)
            self.assertEqual(response.status_code, status)
            return response.json()["dispatch"]

        with patch.dict(os.environ, TRADELOOM_NATIVE_BRIDGE_KEY=key):
            row = post("", {"actor": {"agent_id": "center", "session_id": "s1", "agent_preset": "tradeloom-center"},
                            "idempotency_key": "read-a", "kind": "action", "recipient": recipient,
                            "source": self.a, "requirement": "Check this batch"}, 202)
            route = "/" + row["id"]
            post(route + "/claim", {"actor": recipient})
            result = post(route + "/receipt", {"actor": recipient, "status": "completed", "result": "Done"})
            self.assertEqual(result["receipt"]["status"], "completed")

    def test_receipt_approval_payment_shipping_and_release_leave_distinct_counts(self):
        demo = trade_practice._Example()
        with patch.object(trade_practice, "_Example", return_value=demo):
            trade_practice.calculation({"qty": "120", "vendor": "2", "margin": "20"}, stage="paid")
        order = TradeOrder.objects.create(owner=self.owner, number="LOCAL", customer="模拟", currency="CNY",
                                          due=self.today)
        steps = demo.steps.all()
        ship = next(i for i, row in enumerate(steps) if row.kind == "ship")
        # Practice uses per-example IDs. Allocate a peer step first so even an
        # isolated test cannot accidentally rely on the database sequence.
        self.order("PEER-PRIVATE", 0, owner=self.peer)
        copy_order_steps(order, steps[:ship], self.owner)
        self.assertNotEqual(order.steps.get(kind="report").details["plan"],
                            next(s.details["plan"] for s in steps[:ship] if s.kind == "report"))
        self.assertEqual(order.steps.get(kind="report").details["plan"], str(order.steps.get(kind="plan").pk))
        self.order("UPCOMING", 4)
        old = self.order("SUPERSEDED", 0)
        old.steps.create(actor=self.owner, kind="contract", details=[])

        def counts(reached, approved):
            home = self.client.get(self.home)
            self.assertNotContains(home, "PEER-PRIVATE")
            self.assertEqual(home.context["workflow_count"], 2)
            self.assertEqual(home.context["journey"]["delivery"], {"reached": reached, "upcoming": 1})
            self.catalog(approved)

        self.dispatch()
        counts(1, [])
        first = self.approve(self.a, self.sa)
        counts(1, first)
        complete_workflow_with_deliverables(self.a)
        counts(1, first)
        for row in steps[ship:-1]:
            order.steps.create(actor=self.owner, kind=row.kind, details=row.details)
        self.assertTrue(state(order)["copy_record"])
        self.assertFalse(state(order)["can_release"])
        counts(0, first)
        self.assertEqual(steps[-1].kind, "payment")
        order.steps.create(actor=self.owner, kind="payment", details=steps[-1].details)
        self.assertTrue(state(order)["can_release"])
        self.assertFalse(state(order)["released"])
        counts(0, first)
        route = reverse("enterprise-trade-shipping") + f"?order={order.pk}&tab=release"
        pending = self.client.post(route, {"revision": 0, "channel": "电放", "proof": "模拟", "confirm": "on"})
        self.assertEqual(pending.status_code, 200)
        self.assertFalse(order.steps.filter(kind="release").exists())
        counts(0, first)
        self.csrf = self.client.cookies["csrftoken"].value
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, order)
        response = self.client.post(route, {"revision": order.revision, "channel": "电放", "proof": "模拟", "confirm": "on"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(state(order)["released"])
        self.assertEqual(order.steps.filter(kind="release").count(), 1)
        counts(0, first)
        self.owner.groups.add(Group.objects.get(name="工厂登记员"))
        self.assertNotContains(self.client.get(self.home), "stat-workflows")
        for url in (self.url, reverse("enterprise-workflow-detail", args=[self.a]),
                    reverse("enterprise-delivery-download", args=[self.a, first[0]])):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 403)
            self.assertNotIn(first[0], page.content.decode())
