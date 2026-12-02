from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import AgentRun, EventLog, Task, WorkflowTask


class EnterpriseWorkflowCreationTests(EmailVerifiedTestCase):
    def test_preview_confirm_and_replay_use_desktop_plan(self):
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        owner, peer, factory = [User.objects.create_user(username=role) for role in ("owner", "peer", "factory")]
        for user in (owner, peer, factory):
            user.groups.add(owners)
        factory.groups.add(Group.objects.create(name="工厂登记员"))
        now = timezone.now()
        batch, other = [
            Task.objects.create(title=title, mode="demo", status="confirmed", created_at=now, updated_at=now)
            for title in ("业务创建批次", "另一批次")
        ]
        target = reverse("enterprise-create-from-batch", args=[batch.pk])
        self.client.force_login(owner)
        self.assertContains(self.client.get(reverse("enterprise-products")), target)
        preview = self.client.post(target, {"action": "preview", "goal": "整理本批产品资料"})
        self.assertContains(preview, "确认创建工作流")
        token = preview.context["confirmation"]
        self.assertFalse(WorkflowTask.objects.exists())
        unsupported = self.client.post(target, {"action": "preview", "goal": "给客户发邮件"})
        self.assertNotContains(unsupported, "确认创建工作流")

        confirm = {"action": "confirm", "confirmation": token}
        self.assertEqual(self.client.post(target, {"action": "confirm", "confirmation": "invalid"}).status_code, 400)
        self.assertEqual(self.client.post(reverse("enterprise-create-from-batch", args=[other.pk]), confirm).status_code, 404)
        self.client.force_login(peer)
        self.assertEqual(self.client.post(target, confirm).status_code, 404)
        self.client.force_login(factory)
        self.assertEqual(self.client.get(target).status_code, 403)
        self.assertEqual(self.client.post(target, confirm).status_code, 403)
        self.client.force_login(owner)
        created = self.client.post(target, confirm)
        self.assertEqual(created.status_code, 303)
        self.assertEqual(self.client.post(target, confirm)["Location"], created["Location"])
        self.assertContains(self.client.get(created["Location"]), batch.title)
        self.assertContains(self.client.get(created["Location"]), "中心规划")
        workflow = WorkflowTask.objects.get()
        self.assertEqual((workflow.batch_id, workflow.task_type, workflow.status), (batch.pk, "prepare_product_data", "queued"))
        self.assertEqual(list(workflow.subtasks.order_by("agent_role").values_list("status", flat=True)), ["queued", "queued"])
        self.assertEqual(workflow.steps.get(step_key="center_plan").input_refs["execution_mode"], "local_mock")
        self.assertEqual(EventLog.objects.filter(task=workflow, event_type="workflow_plan_completed").count(), 1)
        self.assertFalse(AgentRun.objects.exists())

    def test_overview_plan_parses_selected_batch_and_confirms_via_existing_route(self):
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner = User.objects.create_user(username="plan-owner")
        owner.groups.add(owners)
        factory = User.objects.create_user(username="plan-factory")
        factory.groups.add(owners, Group.objects.create(name="工厂登记员"))

        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(owner)
        plan = reverse("enterprise-workbench-workflow-plan")
        empty = client.get(plan)
        self.assertContains(empty, "还没有可选产品批次")
        self.assertNotContains(empty, 'data-testid="enterprise-workflow-goal-form"')

        now = timezone.now()
        chosen = Task.objects.create(
            id="legacy-workflow_batch", title="第二页孤立批次", mode="upload", status="confirmed",
            created_at=now - timedelta(days=1), updated_at=now,
        )
        Task.objects.bulk_create([
            Task(title=f"第一页产品批次 {index}", mode="upload", status="confirmed", created_at=now, updated_at=now)
            for index in range(25)
        ])
        first = client.get(plan + "?batches=1")
        self.assertContains(first, 'href="?batches=2#enterprise-workflow-batches"')
        self.assertNotContains(first, f'<option value="{chosen.pk}">')
        second = client.get(plan + "?batches=2")
        self.assertContains(second, f'method="post" action="{plan}"')
        self.assertContains(second, 'data-testid="enterprise-workflow-goal-form"')
        self.assertContains(second, f'<option value="{chosen.pk}">{chosen.title}</option>', html=True)
        self.assertContains(second, 'href="?batches=1#enterprise-workflow-batches"')
        self.assertContains(second, 'id="workflow-create-disclosure" open')
        self.assertNotContains(second, "/api/workflow-intent/preview")

        payload = {"batch_id": chosen.pk, "goal": "整理本批产品资料"}
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.post(plan, payload).status_code, 403)
        for extra in (
            {"batch_id": "../outside"}, {"batch_id": [chosen.pk, chosen.pk]}, {"goal": ""}, {"goal": "x" * 4001},
            {"execution_mode": "native_dsh"}, {"action": "confirm"},
        ):
            self.assertEqual(client.post(plan, payload | extra | {"csrfmiddlewaretoken": csrf}).status_code, 400)
        self.assertEqual(client.post(plan, payload | {"batch_id": "missing-batch", "csrfmiddlewaretoken": csrf}).status_code, 404)
        self.assertEqual(client.post(plan + "?goal=forbidden", payload | {"csrfmiddlewaretoken": csrf}).status_code, 400)
        self.assertFalse(WorkflowTask.objects.exists())

        # Guard before looking up the posted batch, including for a password-only session.
        unverified = Client(enforce_csrf_checks=True)
        unverified.get(reverse("login"))
        unverified.force_login(owner)
        factory_client = EmailVerifiedClient(enforce_csrf_checks=True)
        factory_client.get(reverse("login"))
        factory_client.force_login(factory)
        with patch("enterprise_portal.workflow_creation.Task.objects.only", side_effect=AssertionError("Batch queried")):
            self.assertEqual(unverified.post(plan, payload | {"csrfmiddlewaretoken": unverified.cookies["csrftoken"].value}).status_code, 302)
            self.assertEqual(factory_client.post(plan, payload | {"csrfmiddlewaretoken": factory_client.cookies["csrftoken"].value}).status_code, 403)

        target = reverse("enterprise-create-from-batch", args=[chosen.pk])
        preview = client.post(plan, payload | {"csrfmiddlewaretoken": csrf})
        self.assertContains(preview, chosen.title)
        self.assertContains(preview, 'data-business-iframe="true"')
        self.assertContains(preview, '返回工作流计划')
        self.assertContains(preview, f'href="{plan}?batches=1#enterprise-workflow-batches"')
        self.assertContains(preview, f'method="post" action="{target}"')
        self.assertContains(preview, "确认创建工作流")
        self.assertFalse(WorkflowTask.objects.exists())
        confirm = {"action": "confirm", "confirmation": preview.context["confirmation"]}
        self.assertEqual(client.post(target, confirm).status_code, 403)
        confirm["csrfmiddlewaretoken"] = csrf
        created = client.post(target, confirm)
        self.assertEqual(created.status_code, 303)
        self.assertEqual(client.post(target, confirm)["Location"], created["Location"])
        self.assertContains(client.get(created["Location"]), chosen.title)
        workflow = WorkflowTask.objects.get()
        self.assertEqual(workflow.batch_id, chosen.pk)
        self.assertEqual(workflow.user_goal, payload["goal"])
        self.assertEqual(workflow.steps.get(step_key="center_plan").input_refs["execution_mode"], "local_mock")
        self.assertFalse(AgentRun.objects.exists())
