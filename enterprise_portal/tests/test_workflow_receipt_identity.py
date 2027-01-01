"""A saved receipt is evidence only for its own workflow, step and exact file versions."""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase, override_settings

from workbench.delivery.service import (
    DeliveryConflict,
    complete_workflow_with_deliverables,
    generate_deliverables,
    list_workflow_deliverables,
    review_delivery_bundle,
)
from workbench.models import ArtifactVersion, EventLog, WorkflowStep, WorkflowTask

from .test_workflow_delivery_review import prepare_delivery_review


class WorkflowReceiptIdentityTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root / "media", TRADELOOM_ARTIFACT_ROOT=root / "files"))
        self.flow, self.step = prepare_delivery_review("Same synthetic title")
        self.events = EventLog.objects.filter(task_id=self.flow)
        self.versions = ArtifactVersion.objects.filter(artifact__task_id=self.flow)
        self.ids = sorted(self.versions.values_list("pk", flat=True))
        self.assertEqual(len(self.ids), 5)

    def review(self, decision="approve"):
        return review_delivery_bundle(self.flow, self.step, reviewer="fixture", decision=decision)

    def complete(self):
        return complete_workflow_with_deliverables(self.flow)

    def replace_ids(self, event_type):
        other, _ = prepare_delivery_review("Same synthetic title")
        foreign = sorted(ArtifactVersion.objects.filter(artifact__task_id=other).values_list("pk", flat=True))
        self.assertTrue(set(foreign).isdisjoint(self.ids))
        event = self.events.get(event_type=event_type)
        event.payload_summary["refs"]["artifact_version_ids"] = foreign
        event.save(update_fields=["payload_summary"])

    def assert_blocked(self, action, expected_status):
        before = list(self.events.order_by("pk").values_list("pk", "payload_summary"))
        with self.assertRaises(DeliveryConflict):
            result = action()
            self.fail(f"unexpected success: {result['replayed']=}, events added={self.events.count() - len(before)}")
        self.assertEqual(list(self.events.order_by("pk").values_list("pk", "payload_summary")), before)
        self.assertEqual(WorkflowTask.objects.get(pk=self.flow).status, expected_status)

    def test_surplus_foreign_version_cannot_be_ignored_at_review(self):
        other, _ = prepare_delivery_review("Same synthetic title")
        step = WorkflowStep.objects.get(pk=self.step)
        step.output_refs["artifact_version_ids"].append(ArtifactVersion.objects.filter(artifact__task_id=other).first().pk)
        step.save(update_fields=["output_refs"])
        self.assert_blocked(self.review, "waiting_human")
        self.assertEqual(self.versions.filter(status="pending_review").count(), 5)

    def test_duplicate_generation_id_cannot_be_collapsed_at_completion(self):
        self.review()
        step = WorkflowStep.objects.get(pk=self.step)
        step.output_refs["artifact_version_ids"].append(self.ids[0])
        step.save(update_fields=["output_refs"])
        self.assert_blocked(self.complete, "running")

    def test_foreign_approval_cannot_complete(self):
        self.review()
        self.replace_ids("delivery_bundle_reviewed")
        self.assert_blocked(self.complete, "running")

    def test_foreign_approval_cannot_replay(self):
        self.review()
        self.replace_ids("delivery_bundle_reviewed")
        self.assert_blocked(self.review, "running")

    def test_foreign_approval_cannot_be_reported_as_current(self):
        self.review()
        self.replace_ids("delivery_bundle_reviewed")
        summary = list_workflow_deliverables(self.flow)["delivery_review_summary"]
        self.assertTrue(summary is None, "exposed an approval with five unrelated version IDs")

    def test_foreign_completion_cannot_replay(self):
        self.review()
        self.complete()
        self.replace_ids("workflow_delivery_completed")
        self.assert_blocked(self.complete, "completed")

    def test_exact_historical_replays_do_not_use_a_newer_generation(self):
        self.review("reject")
        new = generate_deliverables(self.flow, "synthetic-replacement")
        self.assertNotEqual(self.step, new["step_id"])
        self.assertTrue(set(self.ids).isdisjoint(new["artifact_version_ids"]))
        self.assertTrue(self.review("reject")["replayed"])
        self.assertIsNone(list_workflow_deliverables(self.flow)["delivery_review_summary"])
        self.step = new["step_id"]
        self.review()
        self.assertTrue(self.review()["replayed"])
        summary = list_workflow_deliverables(self.flow)["delivery_review_summary"]
        self.assertEqual(summary["artifact_version_ids"], sorted(new["artifact_version_ids"]))
        self.assertFalse(self.complete()["replayed"])
        self.assertTrue(self.complete()["replayed"])
        self.assertEqual(self.events.filter(event_type="delivery_bundle_reviewed").count(), 2)
        event = self.events.get(event_type="workflow_delivery_completed")
        self.assertCountEqual(event.payload_summary["refs"]["artifact_version_ids"], new["artifact_version_ids"])
