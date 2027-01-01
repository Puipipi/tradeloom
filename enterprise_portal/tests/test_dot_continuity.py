"""Synthetic one-request-at-a-time automation controls. No poller, mailbox or assistant."""
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.dot_mail import publish
from enterprise_portal.dot_views import ACK_TIMEOUT
from enterprise_portal.models import DotRun
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import BusinessDispatch, EventLog, SubTask, Task, WorkflowStep, WorkflowTask
from . import test_dot_receipt_accountability as fixture


@override_settings(TIME_ZONE="Asia/Shanghai")
class AutomationContinuityTests(EmailVerifiedTestCase):
    base = fixture.DotReceiptAccountabilityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    rule, watch, change = base.rule, base.watch, base.change
    claim, ack, send, inbox = base.claim, base.ack, base.send, base.inbox

    def setUp(self):
        super().setUp()
        self.now = datetime(2028, 3, 15, 8, 59, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        self.enterContext(patch("enterprise_portal.dot_views.check_mail", return_value=None))
        self.client, self.csrf = self.verified_client()
        self.desktop, self.ui = reverse("enterprise-dot-desktop"), reverse("enterprise-dot")
        self.revision = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        self.token = self.client.get(self.desktop, **self.revision).json()["token"]
        self.day = self.now.date().isoformat()

    def history(self, url=None):
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(url or self.ui)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(any(q["sql"].lstrip().startswith(("UPDATE", "DELETE", "INSERT")) for q in queries))
        return page

    def event(self, watch, code, subject="同名核对"):
        publish(self.owner, watch.binding_id, [(watch.sender, subject, code * 64)])
        return watch.runs.get(event=code * 64)

    def row(self, page, run):
        html = page.content.decode()
        marker = f'id="dot-run-{run.pk}"'
        self.assertTrue(marker in html, "No stable event identity on the owner history row")
        block = html.split(marker, 1)[1].split("</article>", 1)[0]
        self.assertIn(f"规则编号 <bdi>{run.rule_id}</bdi>", block)
        self.assertIn(f"事件编号 <bdi>{run.pk}</bdi>", block)
        return block

    def test_preview_skip_today_then_next_day_is_a_distinct_event(self):
        rule = self.rule()
        preview = self.history()
        self.assertContains(preview, "每天 09:00")
        self.assertContains(preview, "跳过今天")
        self.assertIsNone(self.claim())
        self.assertFalse(rule.runs.exists())
        response = self.change(rule, "skip_today", day=self.day)
        self.assertEqual(response.status_code, 302)
        skipped = rule.runs.get(event=self.day)
        self.now += timedelta(minutes=1)
        self.assertIsNone(self.claim())
        self.now += timedelta(days=1)
        job = self.claim()
        self.assertNotEqual(job["id"], skipped.pk)
        self.assertTrue(self.ack(job, "queued")["ok"])
        page = self.history()
        self.assertEqual(rule.runs.count(), 2)
        self.assertTrue(f"规则编号 <bdi>{rule.pk}</bdi>" in preview.content.decode(), "Preview lacks rule reference")
        old = self.row(page, skipped)
        self.assertIn("已取消", old)
        self.assertIn("计划日期 2028-03-15", old)
        self.assertNotIn("本次投递编号", old)
        current = self.row(page, rule.runs.get(event="2028-03-16"))
        self.assertIn("计划日期 2028-03-16", current)
        self.assertIn(f'本次投递编号 <bdi>{job["id"]}</bdi>', current)

    def test_same_named_daily_pending_cancellation_and_queued_readback(self):
        left, right = self.rule(), self.rule("delivery")
        for rule in (left, right):
            rule.prompt = "同名核对"
            rule.save(update_fields=["prompt"])
        self.now += timedelta(minutes=1)
        job = self.claim()
        waiting = DotRun.objects.get(status="pending")
        self.assertNotEqual(waiting.pk, job["id"])
        self.assertEqual(self.inbox(waiting.rule.role)["pending"], 1)
        self.assertContains(self.history(), "等待工作台")
        self.assertEqual(self.change(waiting.rule, "cancel_once", run=waiting.pk).status_code, 302)
        self.assertTrue(self.ack(job, "queued")["ok"])
        self.assertFalse(self.ack(job, "not_sent")["ok"])
        self.assertIsNone(self.claim())
        self.assertEqual(self.inbox(waiting.rule.role)["pending"], 0)
        page = self.history()
        self.assertIn("已取消", self.row(page, waiting))
        queued = self.row(page, DotRun.objects.get(status="queued"))
        self.assertIn("<strong>已加入助手队列</strong>", queued)
        self.assertIn("执行结果未知", queued)
        self.assertNotIn("已交给助手", queued)
        self.assertIn(f'本次投递编号 <bdi>{job["id"]}</bdi>', queued)
        self.assertNotIn(waiting.pk, queued)

    def test_local_header_duplicate_cancel_and_same_subject_new_event(self):
        watch = self.watch()
        self.assertContains(self.history(), watch.sender)
        first = self.event(watch, "a", "同名核对 <样本>")
        self.assertEqual(self.event(watch, "a", "changed").pk, first.pk)
        preview = self.history()
        self.assertContains(preview, "同名核对 &lt;样本&gt;")
        self.assertContains(preview, "仅为本机提醒")
        self.assertEqual(self.change(watch, "cancel_once", run=first.pk).status_code, 302)
        self.event(watch, "a")
        second = self.event(watch, "b", "同名核对 <样本>")
        job = self.claim()
        self.assertEqual((job["mail_id"], job["id"]), (second.pk, second.pk))
        self.assertTrue(self.ack(job, "notified")["ok"])
        self.assertFalse(self.ack(job, "notified")["ok"])
        self.event(watch, "b")
        self.assertIsNone(self.claim())
        self.assertEqual(watch.runs.count(), 2)
        self.assertEqual(self.inbox()["recent"], [])
        page = self.history()
        for hidden in ("a" * 64, "b" * 64, watch.binding_id):
            self.assertNotContains(page, hidden)
        self.assertIn("已取消", self.row(page, first))
        self.assertIn("已提醒", self.row(page, second))

    def test_retry_preserves_mail_source_and_rejects_delayed_old_result(self):
        watch = self.watch()
        event = self.event(watch, "d")
        first = self.claim()
        self.assertTrue(self.ack(first, "not_sent")["ok"])
        self.assertEqual(self.change(watch, "retry", run=event.pk).status_code, 302)
        second = self.claim()
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["mail_id"], second["mail_id"])
        self.assertFalse(self.ack(first, "notified")["ok"])
        self.assertTrue(self.ack(second, "notified")["ok"])
        self.assertFalse(self.ack(first, "unconfirmed")["ok"])
        event.refresh_from_db()
        self.assertEqual((event.pk, event.event, event.retry_receipt, event.status),
                         (first["mail_id"], "d" * 64, second["id"], "notified"))
        block = self.row(self.history(), event)
        self.assertIn(f'本次投递编号 <bdi>{second["id"]}</bdi>', block)
        self.assertIn("重试", block)
        self.assertNotIn("d" * 64, block)

    def test_page_two_retry_and_cancel_return_to_the_exact_row(self):
        watch = self.watch()
        target = self.event(watch, "e")
        job = self.claim()
        self.assertTrue(self.ack(job, "not_sent")["ok"])
        self.now += timedelta(seconds=1)
        DotRun.objects.bulk_create([DotRun(rule=watch, event=str(i), summary="同名核对") for i in range(30)])
        page = self.history(self.ui + "?runs_page=2")
        self.assertContains(page, "重试系统提醒")
        response = self.change(watch, "retry", run=target.pk)
        target.refresh_from_db()
        self.assertEqual(target.status, "pending")
        expected = f"{self.ui}?runs_page=2#dot-run-{target.pk}"
        self.assertEqual(response["Location"], expected, "Retry loses the second-page event")
        self.assertIn("等待工作台", self.row(self.history(expected), target))
        stale = self.change(watch, "cancel_once", run=target.pk)
        self.assertContains(stale, "未撤回")
        self.assertIn("等待工作台", self.row(stale, target))
        cancel = self.change(watch, "cancel_once", run=target.pk, attempt=target.retry_receipt)
        self.assertEqual(cancel["Location"], expected)
        self.assertIn("已取消", self.row(self.history(expected), target))

    def test_delayed_daily_result_and_wrong_ui_revision_stay_unconfirmed(self):
        rule = self.rule()
        self.now += timedelta(minutes=1)
        job = self.claim()
        self.assertEqual(self.client.post(self.desktop, {"action": "ack", "id": job["id"], "status": "queued"},
                                         HTTP_X_CSRFTOKEN=self.token, HTTP_X_TRADELOOM_REVISION="outdated").status_code, 403)
        self.now += ACK_TIMEOUT + timedelta(seconds=1)
        self.assertFalse(self.ack(job, "queued")["ok"])
        self.assertContains(self.history(), "结果不确定")
        self.assertEqual(rule.runs.get().status, "sending")
        self.assertEqual(self.inbox()["recent"][0]["status"], "unconfirmed")
        self.assertIsNone(self.claim())
        self.assertEqual(rule.runs.get().status, "unconfirmed")
        self.assertFalse(BusinessDispatch.objects.exists())
        self.assertFalse(WorkflowTask.objects.exists())
        self.assertFalse(EventLog.objects.exists())

    def test_same_step_names_in_two_workflows_never_bind_a_queued_prompt(self):
        rule = self.rule()
        rule.prompt = "产品资料"
        rule.save(update_fields=["prompt"])
        self.now += timedelta(minutes=1)
        job = self.claim()
        self.assertTrue(self.ack(job, "queued")["ok"])
        batch = Task.objects.create(title="同名核对", mode="test", status="confirmed",
                                    created_at=self.now, updated_at=self.now)
        pairs = []
        for state in ("running", "completed"):
            flow = WorkflowTask.objects.create(batch=batch, user_goal="产品资料", task_type="prepare_product_data")
            node = SubTask.objects.create(task=flow, agent_role="product_profile", status=state)
            step = WorkflowStep.objects.create(task=flow, step_key=f"subtask:{node.pk}", attempt=1,
                                               status=state, started_at=self.now)
            pairs.append((flow.pk, step.pk))
        for task, step in pairs:
            page = self.client.get(reverse("enterprise-workbench-runs"), {"task_id": task, "step_id": step})
            row, = page.context["runs"]
            self.assertEqual((row["task_id"], row["id"], row["capability_label"]), (task, step, "任务 1 · 产品资料"))
        wrong = self.client.get(reverse("enterprise-workbench-runs"), {"task_id": pairs[0][0], "step_id": pairs[1][1]})
        self.assertEqual(wrong.context["runs"], [])
        inbox = self.inbox()
        self.assertEqual(set(inbox["recent"][0]), {"created", "status"})
        self.assertEqual(inbox["recent"][0]["status"], "queued")
        self.assertIn("执行结果未知", inbox["execution_status"])
        self.assertNotIn(job["id"], str(inbox))
        history = self.history()
        for task, step in pairs:
            self.assertNotContains(history, task)
            self.assertNotContains(history, step)

    def test_new_tied_row_moves_pending_cancel_to_page_two(self):
        watch = self.watch()
        target = DotRun.objects.create(rule=watch, id="0" * 32, event="source-a", summary="同名核对")
        DotRun.objects.bulk_create([DotRun(id=f"{i:032x}", rule=watch, event=str(i), summary="同名核对")
                                    for i in range(1, 30)])
        self.assertContains(self.history(), f'name="run" value="{target.pk}"')
        DotRun.objects.create(rule=watch, id="f" * 32, event="source-b", summary="同名核对")
        response = self.change(watch, "cancel_once", run=target.pk)
        self.assertEqual(watch.runs.filter(status="pending").count(), 30)
        self.assertEqual(watch.runs.get(status="cancelled").pk, target.pk)
        self.assertEqual(response["Location"], f"{self.ui}?runs_page=2#dot-run-{target.pk}")
        self.assertIn("已取消", self.row(self.history(response["Location"]), target))

    def test_daily_retry_pending_is_not_a_claim_or_receipt(self):
        rule = self.rule()
        self.now += timedelta(minutes=1)
        first = self.claim()
        self.assertTrue(self.ack(first, "not_sent")["ok"])
        self.assertEqual(self.change(rule, "retry", run=first["id"]).status_code, 302)
        event = rule.runs.get()
        pending = self.history()
        self.assertIsNone(event.claimed)
        self.assertFalse(self.ack(first, "queued")["ok"])
        self.assertContains(self.change(rule, "skip_today", day=self.day), "未撤回")
        job = self.claim()
        self.assertEqual(event.retry_receipt, job["id"])
        self.assertFalse(self.ack(first, "queued")["ok"])
        self.assertTrue(self.ack(job, "queued")["ok"])
        self.assertEqual(self.inbox()["recent"][0]["status"], "queued")
        prior = self.row(pending, event)
        self.assertIn(f'重试编号 <bdi>{job["id"]}</bdi>', prior)
        self.assertIn("本次重试未领取", prior)
        self.assertNotIn("本次投递编号", prior)
        self.assertIn(f'本次投递编号 <bdi>{job["id"]}</bdi>', self.row(self.history(), event))

    def test_foreign_or_mismatched_rule_cannot_choose_the_return_record(self):
        own = self.rule()
        other = self.rule("delivery")
        foreign = self.rule("product")
        foreign.owner = self.other_owner
        foreign.save(update_fields=["owner"])
        private = DotRun.objects.create(rule=foreign, event=self.day, summary="PRIVATE-RECORD")
        peer = DotRun.objects.create(rule=other, event=self.day, summary="other")
        for run in (private, peer):
            response = self.change(own, "cancel_once", run=run.pk)
            self.assertContains(response, "未撤回")
            self.assertNotContains(response, "PRIVATE-RECORD")
            self.assertNotContains(response, private.pk)
            run.refresh_from_db()
            self.assertEqual(run.status, "pending")
