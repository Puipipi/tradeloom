from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import HumanReview, SubTask, Task, WorkflowStep, WorkflowTask


class BusinessWorkflowPortalTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner_group, _ = Group.objects.get_or_create(name="企业老板")
        self.business, self.records = [
            Permission.objects.get(content_type__app_label="enterprise_portal", codename=codename)
            for codename in ("view_business_data", "view_all_enterpriseentry")
        ]
        self.owner_group.permissions.add(self.business, self.records)
        self.owner = self.make_user("workflow-owner", self.owner_group)
        self.list_url = reverse("enterprise-workflows")

    def make_user(self, name, *groups):
        user = User.objects.create_user(name, email=f"{name}@example.test", password="test-password")
        user.groups.add(*groups)
        return user

    def make_workflow(self, title):
        now = timezone.now()
        batch = Task.objects.create(
            title=title, mode="test", status="confirmed", created_at=now, updated_at=now,
        )
        return WorkflowTask.objects.create(
            batch=batch, user_goal="SECRET-GOAL", task_type="prepare_product_data",
            status="waiting_human", result_refs={"command": "SECRET-COMMAND"},
        )

    def detail_url(self, workflow):
        return reverse("enterprise-workflow-detail", args=[workflow.pk])

    def test_saved_dependencies_steps_and_projection(self):
        workflow = self.make_workflow("合成商品批次")
        other = self.make_workflow("其他批次")
        first = SubTask.objects.create(
            task=workflow, agent_role="product_profile", status="completed",
            input_refs={"directory": "SECRET-PATH"},
        )
        second = SubTask.objects.create(
            task=workflow, agent_role="UNKNOWN-PRIVATE-ROLE", status="UNKNOWN-PRIVATE-STATUS",
        )
        outside = SubTask.objects.create(task=other, agent_role="delivery_quality")
        SubTask.objects.filter(pk=first.pk).update(created_at=second.created_at - timedelta(seconds=1))
        second.depends_on.add(first, outside)
        WorkflowStep.objects.create(task=workflow, step_key="center_plan", status="completed")
        WorkflowStep.objects.create(task=workflow, step_key=f"subtask:{second.pk}", attempt=2)
        WorkflowStep.objects.create(
            task=workflow, step_key="UNKNOWN-PRIVATE-STEP", error_summary="SECRET-ERROR",
        )
        WorkflowStep.objects.create(task=other, step_key="complete_workflow")

        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("enterprise-home")), self.list_url)
        self.assertContains(self.client.get(self.list_url), self.detail_url(workflow))
        response = self.client.get(self.detail_url(workflow))
        self.assertContains(response, 'href="#task-1"')
        self.assertContains(response, 'id="task-1"')
        self.assertContains(response, "中心规划")
        self.assertContains(response, "其他任务")
        self.assertContains(response, "其他步骤")
        self.assertContains(response, "第 2 次")
        self.assertContains(response, "合成商品批次")
        self.assertContains(response, "等待人工处理")
        self.assertContains(response, 'name="viewport"')
        self.assertNotContains(response, "UNKNOWN-PRIVATE")
        self.assertNotContains(response, "SECRET-")
        self.assertNotContains(response, outside.pk)
        self.assertNotContains(response, "完成工作流")
        self.assertNotContains(response, "其他批次")
        self.assertIn("no-store", response["Cache-Control"])

    def test_requires_current_verified_owner_and_denies_direct_access(self):
        workflow = self.make_workflow("合成商品批次")
        operations, _ = Group.objects.get_or_create(name="服务运维员")
        factory, _ = Group.objects.get_or_create(name="工厂登记员")
        for url in (self.list_url, self.detail_url(workflow)):
            self.assertEqual(Client().get(url).status_code, 302)
            password_only = Client()
            password_only.force_login(self.owner)
            self.assertEqual(password_only.get(url).status_code, 302)
            for group in (operations, factory):
                user = self.make_user(f"mixed-{group.pk}-{len(url)}", self.owner_group, group)
                self.client.force_login(user)
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertNotContains(self.client.get(reverse("enterprise-home")), self.list_url)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.detail_url(workflow)).status_code, 200)
        self.owner_group.permissions.remove(self.records)
        self.assertEqual(self.client.get(self.detail_url(workflow)).status_code, 403)
        self.assertNotContains(self.client.get(reverse("enterprise-home")), self.list_url)

    def test_empty_states_and_deleted_record(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.list_url), "当前没有已保存的业务工作流")
        workflow = self.make_workflow("待处理批次")
        url = self.detail_url(workflow)
        response = self.client.get(url)
        self.assertContains(response, "当前没有已记录的任务")
        self.assertContains(response, "当前没有已记录的步骤")
        self.assertEqual(self.client.post(url).status_code, 405)
        workflow.delete()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(self.list_url), "待处理批次")

    def test_workbench_panes_render_safe_projections(self):
        workflow = self.make_workflow("合成桌面批次")
        SubTask.objects.create(
            task=workflow, agent_role="product_profile", status="completed",
            input_refs={"directory": "SECRET-PATH"}, error_summary="SECRET-SUBTASK",
        )
        HumanReview.objects.create(
            task=workflow, item_ref="SECRET-ITEM", question="SECRET-QUESTION",
        )
        WorkflowStep.objects.create(
            task=workflow, step_key="center_plan", status="completed",
            started_at=timezone.now(), error_summary="SECRET-RUN",
        )
        WorkflowStep.objects.create(task=workflow, step_key="PRIVATE-UNSTARTED")
        self.client.force_login(self.owner)

        plan_url = reverse("enterprise-workbench-workflow-plan")
        overview = self.client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, f'href="{plan_url}">查看工作流</a>')
        self.assertNotContains(overview, f'href="{self.list_url}">查看工作流</a>')
        plan = self.client.get(plan_url)
        self.assertTemplateUsed(plan, "workbench/agent_center.html")
        self.assertContains(plan, 'data-business-iframe="true"')
        self.assertContains(plan, reverse("enterprise-create-from-batch", args=[workflow.batch_id]))
        self.assertContains(plan, self.detail_url(workflow))
        self.assertContains(plan, "合成桌面批次")
        self.assertContains(plan, "查看人工确认")
        self.assertContains(plan, 'id="enterprise-workflow-batches"')
        self.assertContains(plan, 'data-testid="agent-subtask-count"')
        self.assertContains(plan, 'data-testid="agent-review-count"')
        self.assertTemplateUsed(self.client.get(self.list_url), "enterprise_portal/business_workflows.html")
        self.assertNotContains(plan, "/api/workflow-tasks")
        self.assertNotContains(plan, "SECRET-")

        runs = self.client.get(reverse("enterprise-workbench-runs"))
        self.assertTemplateUsed(runs, "workbench/runs.html")
        self.assertContains(runs, 'data-run-status="completed"')
        self.assertContains(runs, "中心规划")
        self.assertContains(runs, self.detail_url(workflow))
        self.assertContains(runs, "1 条运行记录")
        self.assertNotContains(runs, "SECRET-")
        self.assertNotContains(runs, "platform-status")
        self.assertNotContains(runs, "PRIVATE-UNSTARTED")

    def test_workbench_panes_require_verified_owner(self):
        registrar, _ = Group.objects.get_or_create(name="工厂登记员")
        for name in ("enterprise-workbench-workflow-plan", "enterprise-workbench-runs"):
            with self.subTest(pane=name):
                url = reverse(name)
                client = Client()
                self.assertEqual(client.get(url).status_code, 302)
                client.force_login(self.owner)
                self.assertEqual(client.get(url).status_code, 302)
                self.client.force_login(self.make_user(name, self.owner_group, registrar))
                self.assertEqual(self.client.get(url).status_code, 403)
                self.client.force_login(self.owner)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                expected = 400 if name == "enterprise-workbench-workflow-plan" else 405
                self.assertEqual(self.client.post(url).status_code, expected)

    def test_workbench_runs_paginate_persisted_workflow_steps(self):
        workflow = self.make_workflow("分页批次")
        now = timezone.now()
        WorkflowStep.objects.bulk_create([
            WorkflowStep(task=workflow, step_key="center_plan", started_at=now, attempt=attempt)
            for attempt in range(1, 27)
        ])
        self.client.force_login(self.owner)
        url = reverse("enterprise-workbench-runs")
        first = self.client.get(url)
        self.assertContains(first, "26 条运行记录")
        self.assertContains(first, 'href="?page=2"')
        self.assertContains(first, 'data-run-status="queued"', count=25)
        second = self.client.get(url, {"page": 2})
        self.assertContains(second, 'href="?page=1"')
        self.assertContains(second, 'data-run-status="queued"', count=1)
