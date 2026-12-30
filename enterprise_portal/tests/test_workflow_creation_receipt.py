"""Creation replays must identify the original workflow, plan and assigned steps."""
from copy import deepcopy

from django.test import TestCase, override_settings
from django.utils import timezone

from workbench.models import EventLog, SubTask, Task, WorkflowStep, WorkflowTask
from workbench.workflows.execution import dispatch_saved_subtask


@override_settings(ROOT_URLCONF="workbench.urls", MIDDLEWARE=[])
class WorkflowCreationReceiptTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.batch = Task.objects.create(title="Synthetic", mode="demo", status="confirmed",
                                         created_at=now, updated_at=now)
        self.body = dict(batch_id=self.batch.pk, user_goal="Prepare product data", idempotency_key="original")
        self.first = self.create()
        self.other = self.create(idempotency_key="same-batch-peer")
        self.flow = WorkflowTask.objects.get(pk=self.first["id"])

    def post(self, **changes):
        return self.client.post("/api/workflow-tasks", dict(self.body, **changes), content_type="application/json")

    def create(self, **changes):
        response = self.post(**changes)
        self.assertEqual(response.status_code, 201)
        return response.json()

    def ledger(self):
        return [list(model.objects.order_by("pk").values()) for model in (WorkflowTask, WorkflowStep, SubTask, EventLog)]

    def conflicting(self, receipt):
        # Intentionally inconsistent historical fixture. No ordinary writer is assumed to produce this.
        WorkflowTask.objects.filter(pk=self.flow.pk).update(creation_receipt=receipt)
        before = self.ledger()
        response = self.post()
        self.assertEqual(self.ledger(), before)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "idempotency_conflict")
        self.assertNotIn("id", response.json())
        self.assertEqual(self.create(idempotency_key="same-batch-peer"), self.other)

    def test_same_batch_peer_receipt_is_not_the_requested_workflow(self):
        self.conflicting(self.other)

    def test_wrong_batch_id_cannot_be_replayed(self):
        self.conflicting(dict(self.first, batch_id="another-batch"))

    def test_foreign_plan_cannot_hide_under_correct_workflow_id(self):
        receipt = deepcopy(self.first)
        for field in ("plan", "steps", "result_refs", "subtasks"):
            receipt[field] = self.other[field]
        self.conflicting(receipt)

    def test_replay_rejects_foreign_subtask_even_with_same_role(self):
        receipt = deepcopy(self.first)
        row = next(x for x in receipt["subtasks"] if x["agent_role"] == "delivery_quality")
        row["id"] = next(x["id"] for x in self.other["subtasks"] if x["agent_role"] == "delivery_quality")
        self.conflicting(receipt)

    def test_duplicate_assignment_cannot_replace_a_role(self):
        receipt = deepcopy(self.first)
        receipt["subtasks"][1] = receipt["subtasks"][0]
        self.conflicting(receipt)

    def test_dependency_must_refer_to_the_saved_assignment(self):
        receipt = deepcopy(self.first)
        row = next(x for x in receipt["subtasks"] if x["agent_role"] == "delivery_quality")
        row["depends_on"] = self.other["steps"][0]["output_refs"]["subtask_ids"][:1]
        self.conflicting(receipt)

    def test_subtask_input_must_refer_to_the_saved_task(self):
        receipt = deepcopy(self.first)
        receipt["subtasks"][0]["input_refs"]["workflow_task_id"] = self.other["id"]
        self.conflicting(receipt)

    def test_plan_receipt_must_keep_original_subtask_ids(self):
        receipt = deepcopy(self.first)
        receipt["steps"][0]["output_refs"]["subtask_ids"] = self.other["steps"][0]["output_refs"]["subtask_ids"]
        self.conflicting(receipt)

    def test_plan_id_must_match_the_recorded_step(self):
        self.conflicting(dict(self.first, result_refs=self.other["result_refs"]))

    def test_missing_assignment_identity_cannot_replay(self):
        receipt = deepcopy(self.first)
        del receipt["subtasks"][0]["id"]
        self.conflicting(receipt)

    def test_replay_after_execution_and_batch_rename_is_still_the_frozen_receipt(self):
        node = self.flow.subtasks.get(agent_role="product_profile")
        dispatch_saved_subtask(self.flow.pk, node.pk, "work")
        self.batch.title = "Later title"
        self.batch.save(update_fields=["title"])
        before = self.ledger()
        self.assertEqual(self.create(), self.first)
        self.assertEqual(self.post(user_goal="Different request").status_code, 409)
        self.assertEqual(self.ledger(), before)
