"""The two enterprise history lists must identify the same attempts as workflow detail."""
from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import SubTask, WorkflowStep

from . import test_business_workflows as fixtures


class WorkflowAttemptLabelTests(EmailVerifiedTestCase):
    make_workflow = fixtures.BusinessWorkflowPortalTests.make_workflow
    histories = ("enterprise-workflow-runs", "enterprise-workbench-runs")

    def setUp(self):
        super().setUp()
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        owner = User.objects.create_user("attempt-owner")
        owner.groups.add(owners)
        self.client.force_login(owner)
        self.workflow = self.make_workflow("合成核对批次")
        self.now = timezone.now()

    def record(self, node, attempt, status, offset):
        return WorkflowStep.objects.create(
            task=self.workflow, step_key=f"subtask:{node.pk}", attempt=attempt, status=status,
            started_at=self.now + timedelta(seconds=offset), error_summary="PRIVATE-error",
            output_refs={"result_snapshot": {"marker": "PRIVATE-output"}},
        )

    def test_retry_and_distinct_first_attempts_match_detail_on_both_surfaces(self):
        profile = SubTask.objects.create(task=self.workflow, agent_role="product_profile", status="completed", retry_count=1)
        check = SubTask.objects.create(task=self.workflow, agent_role="delivery_quality", status="completed")
        SubTask.objects.filter(pk=profile.pk).update(created_at=check.created_at - timedelta(seconds=1))
        self.record(profile, 1, "failed", 0)
        self.record(profile, 2, "completed", 1)
        self.record(check, 1, "completed", 2)
        detail = self.client.get(reverse("enterprise-workflow-detail", args=[self.workflow.pk]))
        self.assertContains(detail, "任务 1 · 产品资料 · 失败 · 第 1 次")
        expected = [("任务 2 · 交付质检", "已完成", 1), ("任务 1 · 产品资料", "已完成", 2), ("任务 1 · 产品资料", "失败", 1)]
        for name in self.histories:
            with self.subTest(name=name):
                with CaptureQueriesContext(connection) as queries:
                    page = self.client.get(reverse(name))
                actual = [(row.get("label", row.get("capability_label")), row.get("status_label", row["status"]),
                           row["attempt"]) for row in page.context["runs"]]
                self.assertEqual(actual, expected)
                self.assertContains(page, "任务 1 · 产品资料", count=2)
                self.assertContains(page, "任务 2 · 交付质检", count=1)
                for private in (profile.pk, check.pk, "PRIVATE-", "subtask:"):
                    self.assertNotContains(page, private)
                self.assertEqual(sum(SubTask._meta.db_table in q["sql"] for q in queries), 1)

    def test_key_is_scoped_to_its_workflow_and_page_two_keeps_full_task_number(self):
        other = self.make_workflow("合成另一批次")
        foreign = SubTask.objects.create(task=other, agent_role="quotation")
        target = SubTask.objects.create(id="b" * 32, task=self.workflow, agent_role="product_profile")
        unknown = SubTask.objects.create(id="a" * 32, task=self.workflow, agent_role="PRIVATE-role")
        SubTask.objects.filter(pk=unknown.pk).update(created_at=target.created_at)
        self.record(target, 1, "failed", -1)
        self.record(foreign, 1, "failed", 0)
        self.record(unknown, 1, "completed", 1)
        WorkflowStep.objects.create(task=other, step_key=f"subtask:{foreign.pk}", status="completed",
                                    started_at=self.now + timedelta(seconds=2))
        WorkflowStep.objects.bulk_create([
            WorkflowStep(task=self.workflow, step_key="center_plan", status="completed", started_at=self.now,
                         attempt=index) for index in range(1, 23)
        ])
        for name in self.histories:
            with self.subTest(name=name):
                first = self.client.get(reverse(name))
                self.assertContains(first, "其他业务步骤", count=1)
                self.assertContains(first, "任务 1 · 询报价", count=1)
                self.assertContains(first, "任务 1 · 其他任务", count=1)
                self.assertNotContains(first, "PRIVATE-")
                self.assertNotContains(first, foreign.pk)
                second = self.client.get(reverse(name), {"page": 2})
                self.assertContains(second, "任务 2 · 产品资料", count=1)
                self.assertNotContains(second, "询报价")
