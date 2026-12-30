"""The enterprise plan can only show a recorded attempt of the exact subtask."""
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from enterprise_portal.models import PortableCanvas
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import AgentRun, CanvasWorkflowRun, EventLog, SubTask, Task, WorkflowStep, WorkflowTask


class WorkflowPlanAttemptTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owners = Group.objects.create(name="企业老板")
        self.owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner = User.objects.create_user("plan-owner")
        self.owner.groups.add(self.owners)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-workbench-workflow-plan")
        self.now = timezone.now()
        self.batch = Task.objects.create(
            title="合成同名批次", mode="test", status="confirmed", created_at=self.now, updated_at=self.now,
        )
        self.workflow = self.make_workflow()
        self.node = SubTask.objects.create(
            task=self.workflow, agent_role="product_profile", status="running", retry_count=2,
        )

    def make_workflow(self):
        return WorkflowTask.objects.create(batch=self.batch, task_type="prepare_product_data", user_goal="PRIVATE-goal")

    def record(self, node, **overrides):
        return WorkflowStep.objects.create(**{
            "task": node.task, "step_key": f"subtask:{node.pk}", "status": "failed", "started_at": self.now,
            "input_refs": {"source": "PRIVATE-source"}, "output_refs": {"snapshot": "PRIVATE-result"},
            "error_summary": "PRIVATE-error", "idempotency_key": f"PRIVATE-{uuid4()}", **overrides,
        })

    def plan_rows(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotContains(response, "PRIVATE-")
        rows = response.context["subtasks"]
        for row in rows:
            self.assertIn("latest_attempt", row)
            for private in ("PRIVATE-", "subtask:", self.node.pk):
                self.assertNotIn(private, str(row))
        return rows

    def test_retry_shows_saved_attempt_separately_from_current_state(self):
        self.record(self.node, attempt=1, started_at=self.now - timedelta(minutes=1))
        last = self.record(self.node, attempt=2, finished_at=self.now + timedelta(seconds=1))
        self.record(self.node, attempt=3, status="queued", started_at=None)
        row, = self.plan_rows()
        self.assertEqual((row["status"], row["retry_count"]), ("running", 2))
        self.assertEqual(row["latest_attempt"], {
            "attempt": 2, "status": "failed", "status_label": "失败",
            "started_at": last.started_at, "finished_at": last.finished_at,
        })
        run = self.client.get(reverse("enterprise-workbench-runs")).context["runs"][0]
        self.assertEqual(row["detail_url"], run["detail_url"])
        for key, value in row["latest_attempt"].items():
            self.assertEqual(value, run[key])

    def test_matching_state_still_identifies_timed_execution(self):
        before = self.client.get(self.url)
        self.assertNotContains(before, 'class="plan-attempt"')
        self.record(self.node, status="running", attempt=3)
        started = self.client.get(self.url)
        self.assertContains(started, "任务 1 · 产品资料")
        self.assertContains(started, "第 3 次尝试", count=1)
        self.assertNotContains(started, "最近运行记录")
        self.assertContains(started, "开始 <time", count=1)
        self.assertNotContains(started, "结束 <time")
        self.assertNotContains(started, "PRIVATE-")

    def test_finish_only_and_changed_state(self):
        self.record(self.node, started_at=None, finished_at=self.now)
        page = self.client.get(self.url)
        self.assertContains(page, "最近运行记录 · 第 1 次尝试 · 失败", count=1)
        self.assertNotContains(page, "开始 <time")
        self.assertContains(page, "结束 <time", count=1)
        self.assertContains(page, timezone.localtime(self.now).strftime("%Y-%m-%d %H:%M:%S"))

    def test_numbering_matches_runs_before_plan_limit_and_restarts_per_workflow(self):
        # Explicit ordering also covers databases with coarse timestamp precision.
        SubTask.objects.filter(pk=self.node.pk).update(created_at=self.now, updated_at=self.now)
        for _ in range(25):
            middle = SubTask.objects.create(task=self.workflow, agent_role="product_profile")
            stamp = self.now + timedelta(seconds=1)
            SubTask.objects.filter(pk=middle.pk).update(created_at=stamp, updated_at=stamp)
        last = SubTask.objects.create(task=self.workflow, agent_role="product_profile")
        peer = SubTask.objects.create(task=self.make_workflow(), agent_role="product_profile")
        stamp = self.now + timedelta(seconds=2)
        SubTask.objects.filter(pk__in=(last.pk, peer.pk)).update(created_at=stamp, updated_at=stamp)
        self.record(last)
        self.record(peer)
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["subtasks"]), 25)
        for label in ("任务 1 · 产品资料", "任务 27 · 产品资料"):
            self.assertContains(page, label, count=1)
            self.assertContains(self.client.get(reverse("enterprise-workbench-runs")), label)
        # Middle tasks share both timestamps; both queries break ties by ascending ID.
        self.assertContains(page, "任务 2 · 产品资料", count=1)
        self.assertNotContains(page, "任务 25 · 产品资料")
        self.assertNotContains(page, "任务 26 · 产品资料")

    def test_plan_displays_only_a_distinct_recorded_attempt(self):
        self.record(self.node, attempt=2)
        self.record(self.node, attempt=3, status="queued", started_at=None)
        peer = SubTask.objects.create(task=self.workflow, agent_role="product_profile", status="running")
        self.record(peer, status="running")
        SubTask.objects.create(task=self.workflow, agent_role="product_profile", status="queued")
        page = self.client.get(self.url)
        self.assertContains(page, "最近运行记录", count=1)
        self.assertContains(page, "最近运行记录 · 第 2 次尝试 · 失败")
        self.assertIn("当前 进行中 · 已用错误重试 2", strip_tags(page.content.decode()))

    def test_absent_receipt_ignores_queue_plan_canvas_agent_run_and_event(self):
        self.record(self.node, status="queued", started_at=None)
        self.record(self.node, step_key="center_plan", status="completed")
        self.record(self.node, step_key=f"subtask:{self.node.pk}:extra", status="completed")
        AgentRun.objects.create(task=self.batch, capability_id="product_profile", status="completed", started_at=self.now)
        EventLog.objects.create(task=self.workflow, event_type="subtask_started", actor="PRIVATE-actor")
        CanvasWorkflowRun.objects.create(
            id=uuid4(), workflow_id=self.workflow.pk, status="completed", execution_mode="local_mock",
            snapshot={"title": self.batch.title},
        )
        before = list(WorkflowStep.objects.order_by("pk").values())
        for _ in range(2):
            with CaptureQueriesContext(connection) as queries:
                row, = self.plan_rows()
            self.assertIsNone(row["latest_attempt"])
            self.assertFalse(any(q["sql"].lstrip().upper().startswith(
                ("INSERT", "UPDATE", "DELETE", "REPLACE")
            ) for q in queries))
        self.assertEqual(before, list(WorkflowStep.objects.order_by("pk").values()))

    def test_same_batch_same_role_and_crossed_step_keys_do_not_match(self):
        other = self.make_workflow()
        peer = SubTask.objects.create(task=other, agent_role=self.node.agent_role)
        self.record(peer, task=self.workflow, status="completed")
        self.record(self.node, task=other, status="completed")
        self.record(peer, status="running", started_at=self.now - timedelta(minutes=2))
        rows = {row["detail_url"]: row["latest_attempt"] for row in self.plan_rows()}
        self.assertIsNone(rows[reverse("enterprise-workflow-detail", args=[self.workflow.pk])])
        self.assertEqual(rows[reverse("enterprise-workflow-detail", args=[other.pk])]["status"], "running")

    def test_finish_only_tie_break_and_unknown_status_follow_history(self):
        self.record(self.node, id="b" * 32, attempt=5, finished_at=self.now + timedelta(hours=1))
        self.record(self.node, id="a" * 32, attempt=4, status="PRIVATE-status", started_at=None, finished_at=self.now)
        row, = self.plan_rows()
        expected = {
            "attempt": 4, "status": "unknown", "status_label": "未知状态",
            "started_at": None, "finished_at": self.now,
        }
        self.assertEqual(row["latest_attempt"], expected)
        run = self.client.get(reverse("enterprise-workbench-runs")).context["runs"][0]
        self.assertEqual({key: run[key] for key in expected}, expected)

    def test_wrong_account_and_unverified_owner_cannot_read_attempts(self):
        self.record(self.node)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(self.url).status_code, 302)
        wrong = User.objects.create_user("plan-wrong-account")
        for group in (None, "工厂登记员", "服务运维员"):
            if group:
                wrong.groups.set([self.owners, Group.objects.create(name=group)])
            self.client.force_login(wrong)
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 403)
            self.assertFalse(any(WorkflowStep._meta.db_table in q["sql"] for q in queries))

    def test_other_owner_can_read_shared_workflow_but_not_private_ticket(self):
        peer = User.objects.create_user("plan-other-owner")
        peer.groups.add(self.owners)
        canvas = PortableCanvas.objects.create(
            owner=peer, title=self.batch.title, graph={"nodes": [], "edges": []},
        )
        query = {"ticket": "1", "canvas": str(canvas.pk), "revision": str(canvas.revision)}
        self.assertEqual(self.client.get(reverse("enterprise-workbench-workflow-canvas"), query).status_code, 404)
        self.record(self.node, status="running")
        self.client.force_login(peer)
        row, = self.plan_rows()
        self.assertEqual(row["latest_attempt"]["status"], "running")
        self.assertNotIn(str(canvas.pk), str(row))

    def test_one_step_query_for_full_visible_page_and_history_beyond_page_one(self):
        nodes = [SubTask.objects.create(task=self.workflow, agent_role="quotation") for _ in range(25)]
        for index, node in enumerate(nodes):
            self.record(node, attempt=index + 1)
        for index in range(26):
            self.record(self.node, attempt=index + 1, started_at=self.now + timedelta(seconds=index + 1))
        SubTask.objects.filter(pk=self.node.pk).update(updated_at=self.now - timedelta(hours=1))
        with CaptureQueriesContext(connection) as queries:
            rows = self.plan_rows()
        self.assertEqual(len(rows), 25)
        self.assertEqual(sorted(row["latest_attempt"]["attempt"] for row in rows), list(range(1, 26)))
        self.assertEqual(sum(WorkflowStep._meta.db_table in q["sql"] for q in queries), 1)
