"""Read-only projection of synthetic persisted receipts. No engine or delivery actions."""
from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.delivery.storage import DELIVERY_FILES
from workbench.models import Artifact, ArtifactVersion, EventLog, SubTask, Task, WorkflowStep, WorkflowTask
from workbench.workflows.prepare import (
    WorkflowCreationIdempotencyConflict, _replay_creation, serialize_prepared_workflow,
)


class HandoffReceiptTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner = User.objects.create_user("receipt-reader")
        owner.groups.add(owners)
        self.client.force_login(owner)
        self.now = timezone.now()
        self.batch = Task.objects.create(title="同名批次", mode="test", status="confirmed",
                                         created_at=self.now, updated_at=self.now)
        self.flow = self.workflow()

    def workflow(self):
        return WorkflowTask.objects.create(batch=self.batch, user_goal="PRIVATE-goal",
                                           task_type="prepare_product_data", creation_request_fingerprint="d" * 64)

    def read(self, route, query=None):
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(route, query or {})
        self.assertEqual(page.status_code, 200)
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
                             for q in queries))
        self.assertNotContains(page, "PRIVATE-")
        return page

    def detail(self):
        return self.read(reverse("enterprise-workflow-detail", args=[self.flow.pk]))

    def test_frozen_creation_and_queued_roles_are_not_execution(self):
        first = SubTask.objects.create(id="a" * 32, task=self.flow, agent_role="product_profile")
        second = SubTask.objects.create(id="b" * 32, task=self.flow, agent_role="delivery_quality")
        second.depends_on.add(first)
        plan = {"subtasks": [{"key": first.agent_role, "input_refs": {}},
                             {"key": second.agent_role, "input_refs": {}, "depends_on": [first.agent_role]}]}
        center = WorkflowStep.objects.create(task=self.flow, step_key="center_plan", status="completed",
                                             output_refs={"plan": plan, "subtask_ids": [first.pk, second.pk]})
        self.flow.result_refs = {"plan_step_id": center.pk}
        frozen = self.flow.creation_receipt = serialize_prepared_workflow(self.flow)
        self.flow.save(update_fields=["result_refs", "creation_receipt"])
        nodes = self.detail().context["nodes"]
        self.assertEqual([(n["status"], n["dependencies"]) for n in nodes], [("排队中", []), ("排队中", [1])])
        self.assertEqual(self.read(reverse("enterprise-workbench-runs")).context["runs"], [])
        WorkflowTask.objects.filter(pk=self.flow.pk).update(status="running")
        self.flow.refresh_from_db()
        with CaptureQueriesContext(connection) as queries:
            _, original = _replay_creation(self.flow, "d" * 64)
        self.assertTrue(all(q["sql"].lstrip().startswith("SELECT") for q in queries))
        self.assertEqual(original, frozen)
        self.assertEqual((original["status"], self.flow.status), ("queued", "running"))
        self.assertEqual(original["result_refs"]["plan_step_id"], center.pk)
        self.flow.creation_receipt = {**original, "id": self.workflow().pk}
        with self.assertRaises(WorkflowCreationIdempotencyConflict):
            _replay_creation(self.flow, "d" * 64)

    def test_same_label_selection_and_late_history_leave_branch_unresolved(self):
        left = SubTask.objects.create(id="a" * 32, task=self.flow, agent_role="product_profile", status="completed")
        right = SubTask.objects.create(id="b" * 32, task=self.flow, agent_role="product_profile", status="running")
        branch = SubTask.objects.create(id="c" * 32, task=self.flow, agent_role="delivery_quality")
        branch.depends_on.add(left, right)
        current = WorkflowStep.objects.create(task=self.flow, step_key=f"subtask:{right.pk}",
                                               status="running", started_at=self.now)
        # A late historical record arrives after the current row, with an earlier start.
        late = WorkflowStep.objects.create(task=self.flow, step_key=f"subtask:{left.pk}", status="completed",
                                         started_at=self.now - timedelta(minutes=2),
                                         finished_at=self.now + timedelta(minutes=1))
        for name in ("enterprise-workbench-runs", "enterprise-workflow-runs"):
            for step, number, state in ((late, 1, "已完成"), (current, 2, "进行中")):
                page = self.read(reverse(name), {"task_id": self.flow.pk, "step_id": step.pk})
                row, = page.context["runs"]
                self.assertEqual((row["task_id"], row["id"], row["attempt"]), (self.flow.pk, step.pk, 1))
                self.assertEqual(row.get("label", row.get("capability_label")), f"任务 {number} · 产品资料")
                self.assertContains(page, f"任务 {number} · 产品资料")
                self.assertContains(page, state)
        nodes = self.detail().context["nodes"]
        self.assertEqual((nodes[2]["dependencies"], nodes[2]["status"]), ([1, 2], "排队中"))
        rows = self.read(reverse("enterprise-workbench-workflow-plan")).context["subtasks"]
        by_number = {r["task_number"]: r for r in rows}
        self.assertEqual(by_number[1]["latest_step_id"], late.pk)
        self.assertEqual(by_number[2]["latest_step_id"], current.pk)
        self.assertIsNone(by_number[3]["latest_attempt"])

    def bundle(self, *, completed=True):
        versions = []
        for kind in sorted(DELIVERY_FILES):
            item = Artifact.objects.create(task=self.flow, artifact_type=kind, status="approved",
                                           current_version=2, storage_key="PRIVATE-" + kind)
            versions.append(ArtifactVersion.objects.create(
                artifact=item, version=2, status="approved", file_path="PRIVATE-unused", sha256="d" * 64,
            ).pk)
        self.ids = sorted(versions)
        self.step = WorkflowStep.objects.create(
            task=self.flow, step_key="generate_deliverables", attempt=2, status="completed",
            output_refs={"quality_status": "passed", "artifact_version_ids": self.ids},
        )
        self.event("delivery_bundle_reviewed", generation_step_id=self.step.pk,
                   artifact_version_ids=self.ids, decision="approve", reviewer="PRIVATE-reviewed")
        WorkflowTask.objects.filter(pk=self.flow.pk).update(
            status="completed" if completed else "running",
            current_step="completed" if completed else "complete_workflow",
        )

    def event(self, kind, **refs):
        return EventLog.objects.create(task=self.flow, event_type=kind, actor="PRIVATE-actor",
                                       payload_summary={"refs": refs})

    def completion(self, **changes):
        refs = {"workflow_step_id": self.step.pk, "artifact_version_ids": self.ids[::-1]}
        self.event("workflow_delivery_completed", **{**refs, **changes})

    def unverified(self):
        page = self.detail()
        self.assertTrue(page.context["delivery_review"]["approved"])
        self.assertTrue(page.context["delivery_completed"])
        self.assertFalse(page.context["can_complete_delivery"])
        self.assertFalse("<p>工作流已完成</p>" in page.content.decode(), "Unqualified completion despite receipt gap")
        self.assertContains(page, "尚未核实本版的内部交付完成回执")
        self.assertNotContains(page, "内部交付完成回执与本版审核记录一致")
        self.assertContains(page, "本页无法确认客户签收或验收")

    def test_internal_approval_alone_still_requires_completion(self):
        self.bundle(completed=False)
        page = self.detail()
        self.assertTrue(page.context["can_complete_delivery"])
        self.assertContains(page, "已批准")
        self.assertNotContains(page, "工作流已完成")
        self.assertTrue("内部审核已通过，工作流尚未完成" in page.content.decode(), "Approval needs separate completion label")
        self.assertContains(page, "本页无法确认客户签收或验收")

    def test_exact_completion_does_not_establish_customer_acceptance(self):
        self.bundle()
        self.completion()
        page = self.detail()
        self.assertContains(page, "工作流已完成")
        self.assertFalse(page.context["can_complete_delivery"])
        self.assertTrue("内部交付完成回执与本版审核记录一致" in page.content.decode(), "Missing exact receipt evidence")
        self.assertContains(page, "本页无法确认客户签收或验收")
        self.assertEqual(EventLog.objects.count(), 2)

    def test_missing_completion_preserves_approval_only(self):
        self.bundle()
        self.unverified()

    def test_late_previous_generation_cannot_confirm_current_version(self):
        self.bundle()
        earlier = WorkflowStep.objects.create(task=self.flow, step_key="generate_deliverables", attempt=1,
                                               status="completed", finished_at=self.now)
        self.completion(workflow_step_id=earlier.pk)
        self.unverified()

    def test_foreign_version_cannot_confirm_current_approval(self):
        self.bundle()
        peer = Artifact.objects.create(task=self.workflow(), artifact_type=next(iter(DELIVERY_FILES)),
                                       current_version=2, status="approved", storage_key="PRIVATE-peer")
        foreign = ArtifactVersion.objects.create(artifact=peer, version=2, status="approved",
                                                 file_path="PRIVATE-other", sha256="e" * 64)
        self.completion(artifact_version_ids=self.ids[1:] + [foreign.pk])
        self.unverified()

    def test_duplicate_version_reference_is_not_exact(self):
        self.bundle()
        self.completion(artifact_version_ids=self.ids + [self.ids[0]])
        self.unverified()

    def test_multiple_completion_records_are_ambiguous(self):
        self.bundle()
        self.completion()
        self.completion(workflow_step_id="previous")
        self.unverified()

    def test_non_string_version_reference_is_not_evidence(self):
        self.bundle()
        self.completion(artifact_version_ids=self.ids[1:] + [None])
        self.unverified()

    def test_completion_cannot_replace_an_unmatched_review(self):
        self.bundle()
        self.completion()
        EventLog.objects.filter(event_type="delivery_bundle_reviewed").update(payload_summary={
            "refs": {"generation_step_id": self.step.pk, "artifact_version_ids": self.ids[:-1],
                     "decision": "approve", "reviewer": "PRIVATE-reviewed"},
        })
        page = self.detail()
        self.assertFalse(page.context["delivery_review"]["approved"])
        self.assertContains(page, "审核记录与当前交付版本不一致")
        self.assertFalse("<p>工作流已完成</p>" in page.content.decode(), "Unqualified completion despite receipt gap")
        self.assertContains(page, "尚未核实本版的内部交付完成回执")
        self.assertContains(page, "本页无法确认客户签收或验收")
