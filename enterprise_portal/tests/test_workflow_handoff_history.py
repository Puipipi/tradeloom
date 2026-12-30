"""Synthetic handoffs must only navigate to the current server workflow."""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from django.urls import reverse

from enterprise_portal.models import WorkflowHandoff
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_workflow_handoff as handoff
from enterprise_portal.tests.test_workflow_delivery_review import prepare_delivery_review
from workbench.models import ArtifactVersion, EventLog, WorkflowTask


class HandoffHistoryTests(EmailVerifiedTestCase):
    make_owner = handoff.WorkflowHandoffTests.make_owner
    verified_client = handoff.WorkflowHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=Path(tmp.name) / "media",
                                            TRADELOOM_ARTIFACT_ROOT=Path(tmp.name) / "artifacts"))
        self.owner_group, _ = Group.objects.get_or_create(name="企业老板")
        self.owner_group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        self.owner = self.make_owner("handoff-primary")
        self.sender = self.verified_client(self.owner)
        self.receiver = self.verified_client(self.owner)
        self.receive = reverse("enterprise-workflow-handoff-receive")

    def issue(self, sender, workflow):
        response = sender.post(reverse("enterprise-workflow-handoff-start", args=[workflow]))
        self.assertEqual(response.status_code, 200)
        return response.context["code"]

    def history(self, workflow):
        return list(EventLog.objects.filter(task_id=workflow).order_by("created_at", "pk").values_list(
            "pk", "event_type", "actor", "payload_summary",
        ))

    def test_receiving_after_refusal_keeps_rejection_and_event_order(self):
        workflow, step = prepare_delivery_review("合成交接待审核")
        review = reverse("enterprise-review-workflow-delivery", args=[workflow, step])
        complete = reverse("enterprise-complete-workflow-delivery", args=[workflow])
        detail = reverse("enterprise-workflow-detail", args=[workflow])
        pending = self.history(workflow)
        code = self.issue(self.sender, workflow)
        self.assertEqual(self.receiver.post(review, {"decision": ["approve", "reject"]}).status_code, 400)
        self.assertEqual(self.history(workflow), pending)
        self.assertEqual(WorkflowTask.objects.get(pk=workflow).status, "waiting_human")

        rejected = self.sender.post(review, {"decision": "reject"})
        self.assertEqual(rejected.status_code, 303)
        history = self.history(workflow)
        self.assertEqual(history[:len(pending)], pending)
        decisions = [payload["refs"]["decision"] for _, kind, _, payload in history if kind == "delivery_bundle_reviewed"]
        self.assertEqual(decisions, ["reject"])
        page = self.receiver.post(self.receive, {"code": code}, follow=True)
        self.assertRedirects(page, detail)
        self.assertContains(page, "重新生成交付草稿")
        self.assertNotContains(page, "批准交付包")
        self.assertEqual(self.receiver.post(self.receive, {"code": code}).status_code, 400)
        self.assertEqual(self.receiver.post(review, {"decision": "reject"}).status_code, 303)
        self.assertEqual(self.receiver.post(review, {"decision": "approve"}).status_code, 409)
        self.assertEqual(self.receiver.post(complete).status_code, 409)
        self.assertEqual(self.history(workflow), history)
        self.assertEqual(WorkflowTask.objects.get(pk=workflow).current_step, "deliverables_rejected")
        versions = ArtifactVersion.objects.filter(artifact__task_id=workflow)
        self.assertEqual(versions.filter(status="rejected").count(), 5)
        self.assertFalse(versions.filter(status="approved").exists())

    def test_replacement_is_per_user_and_cannot_replay_an_older_task(self):
        first, _ = prepare_delivery_review("合成历史交接甲")
        second, _ = prepare_delivery_review("合成历史交接乙")
        before = [self.history(task) for task in (first, second)]
        other = self.make_owner("handoff-peer")
        peer_sender, peer_receiver = self.verified_client(other), self.verified_client(other)
        old = self.issue(self.sender, first)
        independent = self.issue(peer_sender, first)
        replacement = self.issue(self.sender, second)
        self.assertEqual(WorkflowHandoff.objects.count(), 2)
        for client, code in ((self.receiver, old), (peer_receiver, replacement), (self.receiver, independent)):
            self.assertEqual(client.post(self.receive, {"code": code}).status_code, 400)
        for client, code, task in ((self.receiver, replacement, second), (peer_receiver, independent, first)):
            response = client.post(self.receive, {"code": code})
            self.assertRedirects(response, reverse("enterprise-workflow-detail", args=[task]))
            self.assertEqual(client.post(self.receive, {"code": code}).status_code, 400)
            self.assertEqual(WorkflowTask.objects.get(pk=task).status, "waiting_human")
        self.assertEqual([self.history(task) for task in (first, second)], before)
