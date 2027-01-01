"""Read-only plan, record and receipt surfaces use only the verified projection."""
from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import SubTask, Task, WorkflowStep, WorkflowTask


class WorkflowRunSurfaceTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        owner = User.objects.create_user("surface-owner")
        group, _ = Group.objects.get_or_create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner.groups.add(group)
        self.client.force_login(owner)
        self.now = timezone.now()
        batch = Task.objects.create(title="同名批次", mode="test", status="confirmed",
                                    created_at=self.now, updated_at=self.now)
        self.flow = WorkflowTask.objects.create(batch=batch, task_type="prepare_product_data",
                                               user_goal="PRIVATE-goal", status="queued")
        self.task = SubTask.objects.create(task=self.flow, agent_role="product_profile", status="queued")
        self.plan = reverse("enterprise-workbench-workflow-plan")
        self.runs = reverse("enterprise-workbench-runs")
        self.detail = reverse("enterprise-workflow-detail", args=[self.flow.pk])

    def read(self, url, **query):
        with CaptureQueriesContext(connection) as captured:
            page = self.client.get(url, query)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(any(row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                             for row in captured))
        self.assertIn("no-store", page["Cache-Control"])
        self.assertNotContains(page, "PRIVATE-")
        return page

    def attempt(self, status, attempt=1, *, end=True, start=True):
        return WorkflowStep.objects.create(
            task=self.flow, step_key=f"subtask:{self.task.pk}", attempt=attempt, status=status,
            started_at=self.now if start else None, finished_at=self.now if end else None,
            error_summary="PRIVATE-error", output_refs={"detail": "PRIVATE-result"},
        )

    def test_plan_draft_queue_and_empty_history_are_distinct(self):
        plan = self.read(self.plan)
        self.assertContains(plan, '草稿未保存')
        self.assertContains(plan, '排队中')
        self.assertContains(plan, '排队不代表已经开始')
        self.assertContains(plan, '暂无带时间的运行记录')
        self.assertContains(plan, f'href="{self.runs}">运行记录</a>')
        self.assertContains(plan, 'id="plan-subtasks"')
        self.assertContains(plan, 'id="plan-reviews"')
        self.assertNotContains(plan, '查看本次记录')
        # The host owns the only child of the canvas return row.
        nav = plan.content.decode().split('aria-label="业务计划导航">', 1)[1].split('</nav>', 1)[0]
        self.assertEqual(nav.count('<a '), 1)
        history = self.read(self.runs)
        self.assertContains(history, '暂无运行记录')
        self.assertContains(history, f'href="{self.plan}">查看业务计划</a>')
        self.assertNotContains(history, 'data-run-status=')

    def test_failed_attempt_has_scoped_route_without_private_error_or_execution(self):
        row = self.attempt("failed")
        plan = self.read(self.plan)
        self.assertContains(plan, f'?task_id={self.flow.pk}&amp;step_id={row.pk}#run-{row.pk}')
        focused = self.read(self.runs, task_id=self.flow.pk, step_id=row.pk)
        self.assertContains(focused, 'data-run-status="failed"')
        self.assertContains(focused, '本次尝试失败')
        self.assertContains(focused, f'{self.detail}?history=pane#step-{row.pk}')
        self.assertNotContains(focused, 'method="post"')
        detail = self.read(self.detail, history="pane")
        self.assertContains(detail, 'href="#workflow-steps"')
        self.assertContains(detail, f'{self.runs}?task_id={self.flow.pk}&amp;step_id={row.pk}#run-{row.pk}')
        other = WorkflowTask.objects.create(batch=self.flow.batch, task_type="prepare_product_data",
                                            user_goal="PRIVATE-other")
        missing = self.read(self.runs, task_id=other.pk, step_id=row.pk)
        self.assertContains(missing, '未找到对应的运行记录')
        self.assertNotContains(missing, str(row.pk))

    def test_incomplete_and_unknown_are_never_a_verified_delivery(self):
        self.attempt("completed", end=False)
        self.attempt("PRIVATE-unknown", 2)
        self.attempt("queued", 3, start=False)
        self.attempt("running", 4, end=False)
        records = self.read(self.runs)
        self.assertContains(records, 'data-run-status="unknown"')
        self.assertContains(records, '无法判断本次结果')
        self.assertContains(records, '排队状态与时间记录并存')
        self.assertContains(records, 'data-run-check="incomplete"', count=1)
        self.assertContains(records, '记录状态，当前进度请查看原计划。')
        self.assertNotContains(records, '已核实')
        self.assertNotContains(records, '客户已签收')

    def test_saved_completion_without_receipt_shows_verification_boundary(self):
        self.flow.status = "completed"
        self.flow.save(update_fields=["status"])
        detail = self.read(self.detail)
        self.assertContains(detail, 'data-receipt="unverified"')
        self.assertContains(detail, '尚未核实本版的内部交付完成回执')
        self.assertNotContains(detail, 'data-receipt="verified"')
        self.assertContains(detail, '本页无法确认客户签收或验收')
        self.assertNotContains(detail, '>完成工作流</button>')

    def test_review_is_separate_from_completion_and_history_never_has_current_receipt(self):
        context = dict(workflow={"id": self.flow.pk}, delivery_review={"result": "已批准", "approved": True},
                       show_delivery_receipt=True, history_route="enterprise-workflow-runs")
        template = "enterprise_portal/business_workflows.html"
        pending = render_to_string(template, context)
        self.assertIn('data-receipt="pending"', pending)
        self.assertIn('内部审核已通过，工作流尚未完成', pending)
        match = render_to_string(template, dict(context, delivery_receipt_matches=True, delivery_completed=True))
        self.assertIn('data-receipt="verified"', match)
        history = render_to_string(template, dict(context, delivery_review={"result": "已批准", "historical": True},
                                                    show_delivery_receipt=False))
        self.assertIn("历史审核", history)
        self.assertNotIn('href="#delivery-receipt"', history)
        self.assertNotIn('data-receipt=', history)

    def test_permission_loss_blocks_all_review_links(self):
        row = self.attempt("failed")
        self.client.force_login(User.objects.create_user("surface-other"))
        for url in (self.plan, self.runs, self.detail, reverse("enterprise-workflow-runs")):
            page = self.client.get(url, {"task_id": self.flow.pk, "step_id": row.pk})
            self.assertEqual(page.status_code, 403)
            self.assertNotContains(page, "同名批次", status_code=403)
            self.assertNotContains(page, "PRIVATE-", status_code=403)
