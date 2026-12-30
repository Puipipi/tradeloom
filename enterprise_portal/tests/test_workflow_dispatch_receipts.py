"""Separate native message receipts, saved work, file QA and explicit completion."""
import os
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings

from workbench.delivery.service import (
    DeliveryConflict,
    DeliveryNotFound,
    complete_workflow_with_deliverables,
    generate_deliverables,
    read_verified_download,
    review_delivery_bundle,
)
from workbench.delivery.storage import DELIVERY_FILES
from workbench.intent.parser import preview_intent
from workbench.models import ArtifactVersion, BusinessDispatch, EventLog, SubTask, WorkflowStep
from workbench.workflows.prepare import create_prepared_workflow

from .test_workflow_delivery_review import prepare_delivery_batch, prepare_delivery_review


@override_settings(ROOT_URLCONF="workbench.urls", MIDDLEWARE=[])
class WorkflowDispatchReceiptTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root / "media", TRADELOOM_ARTIFACT_ROOT=root / "artifacts"))
        bridge = token_hex(32)
        self.enterContext(patch.dict(os.environ, TRADELOOM_NATIVE_BRIDGE_KEY=bridge))
        self.header = {"HTTP_X_TRADELOOM_NATIVE_BRIDGE": bridge}
        self.center = dict(agent_id="center", session_id="s1", agent_preset="tradeloom-center")
        self.worker = dict(agent_id="product", session_id="s2", agent_preset="tradeloom-product")
        self.batch = prepare_delivery_batch("Synthetic receipt check")
        self.flow = create_prepared_workflow(batch_id=self.batch.pk, user_goal="Prepare catalog and sample checklist")

    def post(self, path, payload, status=200, code=None, *, bridge=True):
        response = self.client.post("/api/" + path, payload, content_type="application/json",
                                    **(self.header if bridge else {}))
        self.assertEqual(response.status_code, status, response.content[:300])
        data = response.json()
        if code:
            self.assertEqual(data["code"], code)
        return data

    def message(self, key, kind="action"):
        return dict(actor=self.center, recipient=self.worker, idempotency_key=key, kind=kind,
                    source=self.flow.pk, requirement="Check the product")

    def send(self, key, kind="action"):
        data = self.post("dispatches", self.message(key, kind), 202)
        row = data["dispatch"]
        self.assertFalse(data["replayed"])
        self.assertEqual((row["status"], row["delivery_result"]), ("queued", {"state": "queued"}))
        self.assertIsNone(row["claimed_at"])
        self.assertIsNone(row["closed_at"])
        self.assertIsNone(row["receipt"])
        return row["id"]

    def claim(self, key, result):
        data = self.post(f"dispatches/{key}/claim", {"actor": self.worker})
        self.assertEqual(data["result"], result)
        return data

    def receipt(self, key, **changes):
        body = dict(actor=self.worker, status="completed", result="Done")
        return self.post(f"dispatches/{key}/receipt", {**body, **changes})

    def inbox(self, actor, view="inbox"):
        return self.post("dispatches/inbox", dict(actor=actor, view=view))["items"]

    def assert_unexecuted(self):
        self.flow.refresh_from_db()
        self.assertEqual(self.flow.status, "queued")
        self.assertEqual(self.flow.result_refs["subtasks"], {})
        self.assertCountEqual(self.flow.subtasks.values_list("status", flat=True), ["queued", "queued"])
        self.assertFalse(self.flow.subtasks.exclude(output_refs={}).exists())
        self.assertFalse(WorkflowStep.objects.filter(task=self.flow).exclude(step_key="center_plan").exists())
        self.assertFalse(ArtifactVersion.objects.filter(artifact__task=self.flow).exists())
        self.assertFalse(EventLog.objects.filter(task=self.flow, event_type="workflow_delivery_completed").exists())

    def test_only_recipient_can_claim_and_report_an_action(self):
        payload = self.message("same")
        self.post("dispatches", payload, 403, "native_bridge_forbidden", bridge=False)
        self.assertFalse(BusinessDispatch.objects.exists())
        key = self.send("same")
        replay = self.post("dispatches", payload)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["dispatch"]["id"], key)
        self.post("dispatches", dict(payload, requirement="Changed"), 409, "idempotency_conflict")
        self.assertEqual(BusinessDispatch.objects.count(), 1)
        route = f"dispatches/{key}"
        done = dict(actor=self.worker, status="completed", result="Done")
        self.post(route + "/receipt", done, 409, "dispatch_not_claimed")
        others = [self.center, dict(self.worker, agent_id="another"), dict(self.worker, session_id="another"),
                  dict(self.worker, agent_preset="tradeloom-delivery")]
        for actor in others:
            with self.subTest(claimant=actor):
                self.assertEqual(self.inbox(actor), [])
                self.post(route + "/claim", dict(actor=actor), 403, "dispatch_recipient_forbidden")
        self.claim(key, "claimed")
        for actor in others:
            with self.subTest(reporter=actor):
                self.post(route + "/receipt", dict(done, actor=actor), 403, "dispatch_recipient_forbidden")
        self.post(route + "/receipt", dict(done, result=""), 422, "invalid_receipt")
        self.assertIsNone(BusinessDispatch.objects.get(pk=key).receipt)
        first = self.receipt(key)
        self.assertFalse(first["replayed"])
        self.assertTrue(self.receipt(key)["replayed"])
        for change in (dict(status="failed"), dict(result="Changed")):
            self.post(route + "/receipt", {**done, **change}, 409, "receipt_conflict")
        self.assertEqual(self.inbox(self.center, "outbox"), [first["dispatch"]])
        self.assert_unexecuted()

    def test_notification_acknowledgement_does_not_release_busy_worker(self):
        key, other, note = self.send("first"), self.send("next"), self.send("note", "notification")
        self.assertCountEqual([item["id"] for item in self.inbox(self.worker)], [key, other, note])
        claimed = self.claim(key, "claimed")["dispatch"]
        self.assert_unexecuted()
        self.assertEqual(claimed["status"], "claimed")
        self.assertTrue(claimed["claimed_at"])
        self.assertIsNone(claimed["closed_at"])
        self.assertIsNone(claimed["receipt"])
        self.assertTrue(self.claim(key, "already_claimed")["replayed"])
        ack = self.claim(note, "acknowledged")["dispatch"]
        self.assertEqual(ack["receipt"], {"status": "acknowledged", "result": "Received"})
        self.assertTrue(ack["closed_at"])
        self.assert_unexecuted()
        self.assertTrue(self.claim(note, "already_acknowledged")["replayed"])
        self.post(f"dispatches/{note}/receipt", dict(actor=self.worker, status="completed", result="Done"),
                  409, "dispatch_kind_conflict")
        self.assertEqual(self.claim(other, "busy")["dispatch"]["status"], "queued")
        self.assertCountEqual([i["status"] for i in self.inbox(self.worker)], ["claimed", "queued"])
        self.receipt(key)
        self.claim(other, "claimed")
        self.receipt(other, status="failed", result="Unavailable")
        self.assertEqual(self.inbox(self.worker), [])
        self.assertEqual(self.inbox(self.worker, "outbox"), [])
        rows = self.inbox(self.center, "outbox")
        self.assertEqual({r["id"]: r["status"] for r in rows},
                         {note: "acknowledged", key: "completed", other: "failed"})
        for row in rows:
            self.assertEqual((row["sender"], row["recipient"], row["source"]), (self.center, self.worker, self.flow.pk))
            self.assertEqual(row["delivery_result"], {"state": row["status"]})
            self.assertEqual(row["receipt"]["status"], row["status"])
        self.assert_unexecuted()

    def run_role(self, role, status=200, code=None):
        sub = SubTask.objects.get(task=self.flow, agent_role=role)
        data = self.post(f"workflow-tasks/{self.flow.pk}/subtasks/{sub.pk}/dispatch",
                         {"idempotency_key": f"run:{sub.pk}"}, status, code)
        if status == 200:
            sub.refresh_from_db()
            self.assertEqual(data["execution_mode"], "local_mock")
            self.assertEqual((sub.status, data["current_subtask_status"], data["step"]["status"]), ("completed",) * 3)
            self.assertTrue(data["result_ref"])
        return data

    def test_action_receipt_cannot_substitute_for_native_assignment(self):
        intent = dict(user_goal="Prepare catalog", task_type="prepare_product_data", execution_mode="native_dsh")
        preview = preview_intent(batch=self.batch, **intent)
        self.flow = create_prepared_workflow(batch_id=self.batch.pk, confirmation_token=preview["confirmation_token"],
                                             **intent)
        key = self.send("native")
        self.claim(key, "claimed")
        self.receipt(key)
        self.run_role("product_profile", 409, "native_assignment_required")
        self.assert_unexecuted()

    def assert_blocked(self, message):
        with self.assertRaisesMessage(DeliveryConflict, message):
            complete_workflow_with_deliverables(self.flow.pk)
        self.flow.refresh_from_db()
        self.assertNotEqual(self.flow.status, "completed")
        self.assertFalse(EventLog.objects.filter(task=self.flow, event_type="workflow_delivery_completed").exists())

    def generate(self):
        self.run_role("product_profile")
        self.assert_blocked("仍有未完成的业务子任务")
        self.run_role("delivery_quality")
        self.assert_blocked("未实现真实交付文件生成与文件 QA")
        bundle = generate_deliverables(self.flow.pk, "generate")
        self.assertEqual(bundle["quality_status"], "passed")
        self.assertEqual(len(set(bundle["artifact_version_ids"])), len(DELIVERY_FILES))
        self.assert_blocked("waiting_human")
        return bundle

    def test_exact_file_approval_and_separate_completion_after_action_receipt(self):
        key = self.send("check")
        self.claim(key, "claimed")
        row = self.receipt(key)["dispatch"]
        self.assertEqual(row["receipt"], {"status": "completed", "result": "Done"})
        self.assert_unexecuted()
        bundle = self.generate()
        ids = bundle["artifact_version_ids"]
        review_delivery_bundle(self.flow.pk, bundle["step_id"], decision="approve", reviewer="fixture-reviewer")
        review = EventLog.objects.get(task=self.flow, event_type="delivery_bundle_reviewed")
        self.assertEqual(review.payload_summary["refs"]["artifact_version_ids"], sorted(ids))
        self.flow.refresh_from_db()
        self.assertEqual((self.flow.status, self.flow.current_step), ("running", "complete_workflow"))
        events = EventLog.objects.filter(task=self.flow, event_type="workflow_delivery_completed")
        self.assertFalse(events.exists())
        for replayed in (False, True):
            result = complete_workflow_with_deliverables(self.flow.pk)
            self.assertEqual(result, {"workflow_task_id": self.flow.pk, "status": "completed", "replayed": replayed})
        event = events.get()
        self.flow.refresh_from_db()
        self.assertEqual((self.flow.status, self.flow.current_step), ("completed", "completed"))
        self.assertEqual(event.actor, "orchestrator")
        self.assertEqual(event.payload_summary["refs"]["workflow_step_id"], bundle["step_id"])
        self.assertCountEqual(event.payload_summary["refs"]["artifact_version_ids"], ids)
        for version_id in ids:
            version, content, filename = read_verified_download(self.flow.pk, version_id)
            self.assertEqual(filename, DELIVERY_FILES[version.artifact.artifact_type])
            self.assertEqual((version.status, version.sha256), ("approved", sha256(content).hexdigest()))
        self.assertEqual(self.inbox(self.center, "outbox"), [row])

    def test_rejection_survives_late_success_receipt(self):
        key = self.send("pending")
        self.claim(key, "claimed")
        bundle = self.generate()
        review_delivery_bundle(self.flow.pk, bundle["step_id"], decision="reject", reviewer="fixture-reviewer")
        self.receipt(key)
        self.assert_blocked("交付包状态不符合当前操作")
        self.assertEqual(self.flow.current_step, "deliverables_rejected")

    def test_changed_file_blocks_completion_even_after_approval(self):
        bundle = self.generate()
        review_delivery_bundle(self.flow.pk, bundle["step_id"], decision="approve", reviewer="fixture-reviewer")
        version = ArtifactVersion.objects.get(pk__in=bundle["artifact_version_ids"], artifact__artifact_type="catalog_html")
        path = (settings.TRADELOOM_ARTIFACT_ROOT / version.file_path).resolve()
        self.assertTrue(path.is_relative_to(settings.TRADELOOM_ARTIFACT_ROOT.resolve()))
        path.write_bytes(b"Changed synthetic catalog")
        self.assert_blocked("交付文件缺失或内容哈希已变化")

    def test_same_title_does_not_share_approval_version_or_completion(self):
        bundle = self.generate()
        other, other_step = prepare_delivery_review(self.batch.title)
        with self.assertRaisesMessage(DeliveryConflict, "交付包已变化"):
            review_delivery_bundle(other, bundle["step_id"], decision="approve", reviewer="fixture-reviewer")
        with self.assertRaises(DeliveryNotFound):
            read_verified_download(other, bundle["artifact_version_ids"][0])
        review_delivery_bundle(other, other_step, decision="approve", reviewer="fixture-reviewer")
        complete_workflow_with_deliverables(other)
        self.assertTrue(EventLog.objects.filter(task_id=other, event_type="workflow_delivery_completed").exists())
        self.assertFalse(EventLog.objects.filter(task=self.flow, event_type="delivery_bundle_reviewed").exists())
        self.assert_blocked("waiting_human")
