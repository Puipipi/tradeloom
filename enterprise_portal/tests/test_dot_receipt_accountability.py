"""Fake local clock and synthetic rule events. No poller, notification or assistant starts."""
from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.dot_views import ACK_TIMEOUT, record_mail
from enterprise_portal.models import CompanyMilestone, DotRule, DotRun, EnterpriseOwnerMailboxMonitor
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import BusinessDispatch, EventLog, WorkflowTask

from . import test_owner_supplier_quotes as fixture


@override_settings(TIME_ZONE="Asia/Shanghai")
class DotReceiptAccountabilityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixture.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixture.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.now = datetime(2028, 3, 15, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        self.enterContext(patch("enterprise_portal.dot_views.check_mail", return_value=None))
        self.client, self.csrf = self.verified_client()
        self.desktop = reverse("enterprise-dot-desktop")
        self.ui = reverse("enterprise-dot")
        self.revision = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        self.token = self.client.get(self.desktop, **self.revision).json()["token"]

    def send(self, **form):
        return self.client.post(self.desktop, form, HTTP_X_CSRFTOKEN=self.token, **self.revision)

    def rule(self, role="center"):
        return DotRule.objects.create(owner=self.owner, kind="daily", role=role, clock=time(9),
                                      activated=self.now - timedelta(days=1), prompt="Fixture " + role)

    def claim(self):
        response = self.send(action="claim")
        self.assertEqual(response.status_code, 200)
        return response.json()["job"]

    def ack(self, job, status):
        return self.send(action="ack", id=job["id"], status=status).json()

    def inbox(self, role="center"):
        return self.client.get(reverse("enterprise-assistant-records"), {"kind":"inbox", "role":role},
                               **self.revision).json()

    def change(self, rule, action, **kwargs):
        return self.client.post(self.ui, {"csrfmiddlewaretoken":self.csrf, "id":rule.pk, "action":action, **kwargs})

    def watch(self):
        binding = "c" * 32
        EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id=binding)
        return DotRule.objects.create(owner=self.owner, kind="mail", sender="watch@example.invalid",
                                      binding_id=binding, activated=self.now - timedelta(days=1))

    def test_ambiguous_ack_cannot_turn_a_failure_into_a_queued_receipt(self):
        self.rule()
        job = self.claim()
        response = self.send(action="ack", id=job["id"], status=["not_sent", "queued"])
        self.assertEqual((response.status_code, DotRun.objects.get().status), (400, "sending"))
        self.assertTrue(self.ack(job, "not_sent")["ok"])

    def test_ambiguous_action_cannot_reserve_another_job(self):
        self.rule()
        response = self.send(action=["ack", "claim"])
        self.assertEqual((response.status_code, DotRun.objects.count()), (400, 0))
        self.assertEqual(self.claim()["role"], "center")

    def test_ambiguous_mail_result_cannot_report_a_local_notification(self):
        watch = self.watch()
        record_mail(self.owner, watch.binding_id, watch.sender, "delay", "e" * 64)
        job = self.claim()
        result = self.send(action="ack", id=job["id"], status=["unconfirmed", "notified"])
        self.assertEqual((result.status_code, DotRun.objects.get().status), (400, "sending"))
        self.assertTrue(self.ack(job, "unconfirmed")["ok"])

    def test_overdue_receipt_cannot_reopen_retry_before_the_next_poll(self):
        rule = self.rule()
        job = self.claim()
        self.now += ACK_TIMEOUT + timedelta(seconds=1)
        self.assertEqual(self.inbox()["needs_check"], 1)
        self.assertFalse(self.ack(job, "not_sent")["ok"], "late ack made an uncertain attempt retryable")
        self.assertContains(self.change(rule, "retry", run=job["id"]), "状态已变")
        self.assertIsNone(self.claim())
        self.assertEqual(DotRun.objects.get().status, "unconfirmed")

    def test_exact_timeout_boundary_and_retry_receipt_stay_distinct(self):
        rule = self.rule()
        job = self.claim()
        self.now += ACK_TIMEOUT
        self.assertTrue(self.ack(job, "not_sent")["ok"])
        self.assertEqual(self.change(rule, "retry", run=job["id"]).status_code, 302)
        retry = self.claim()
        self.assertNotEqual(retry["id"], job["id"])
        self.assertFalse(self.ack(job, "queued")["ok"])
        self.assertFalse(self.ack(retry, "notified")["ok"])
        self.assertTrue(self.ack(retry, "queued")["ok"])
        self.assertFalse(self.ack(retry, "queued")["ok"])
        self.assertIsNone(self.claim())
        self.assertEqual(DotRun.objects.count(), 1)

    def test_pending_work_waits_after_same_day_clock_rollback(self):
        self.rule()
        self.rule("delivery")
        first = self.claim()
        self.assertTrue(self.ack(first, "queued")["more"])
        self.now -= timedelta(minutes=1)
        self.assertTrue(self.claim() is None, "reserved the second role before the configured minute")
        self.assertEqual(DotRun.objects.filter(status="pending").count(), 1)
        self.now += timedelta(minutes=1)
        second = self.claim()
        self.assertNotEqual(first["role"], second["role"])
        self.assertTrue(self.ack(second, "queued")["ok"])
        self.assertIsNone(self.claim())

    def test_future_daily_run_waits_without_blocking_local_mail(self):
        self.rule()
        self.rule("product")
        # Neither daily rule was active on the previous local date.
        DotRule.objects.filter(owner=self.owner).update(activated=self.now - timedelta(hours=1))
        first = self.claim()
        self.assertTrue(self.ack(first, "queued")["ok"])
        waiting = DotRun.objects.get(status="pending")
        self.now += timedelta(seconds=1)
        watch = self.watch()
        record_mail(self.owner, watch.binding_id, watch.sender, "quotation", "f"*64)
        self.now -= timedelta(hours=10)
        job = self.claim()
        self.assertEqual(job["kind"], "mail")
        self.assertFalse(self.ack(job, "notified")["more"])
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.claimed), ("pending", None))
        self.now += timedelta(hours=10)
        self.assertEqual(self.claim()["id"], waiting.pk)

    def test_more_excludes_expired_and_disconnected_pending_rows(self):
        self.rule()
        first = self.claim()
        old = self.rule("delivery")
        DotRun.objects.create(rule=old, event="2028-03-14", summary="expired")
        watch = self.watch()
        record_mail(self.owner, watch.binding_id, watch.sender, "quotation", "a"*64)
        EnterpriseOwnerMailboxMonitor.objects.filter(owner=self.owner).update(binding_id="b"*32)
        self.assertEqual(self.ack(first, "queued"), {"ok":True, "more":False})
        self.assertEqual(DotRun.objects.filter(status="pending").count(), 2)

    def test_expired_backlog_settles_even_when_a_tied_active_row_sorts_first(self):
        rule = self.rule()
        active = DotRun.objects.create(rule=rule, id="1"*32, event="2028-03-15", summary="ready")
        expired = DotRun.objects.create(rule=rule, id="2"*32, event="2028-03-14", summary="expired")
        self.assertEqual(active.created, expired.created)
        self.assertEqual(self.claim()["id"], active.pk)
        expired.refresh_from_db()
        self.assertEqual(expired.status, "cancelled")
        self.assertFalse(self.ack({"id": active.pk}, "queued")["more"])

    def test_local_sender_event_is_not_scheduled_assistant_execution(self):
        watch = self.watch()
        for binding, sender in (("b"*32, watch.sender), (watch.binding_id, "different@example.invalid")):
            record_mail(self.owner, binding, sender, "quote", "0"*64)
        self.assertFalse(DotRun.objects.exists())
        for _ in range(2):
            record_mail(self.owner, watch.binding_id, watch.sender.upper(), "quote", "1"*64)
        job = self.claim()
        self.assertEqual((job["kind"], job["mail_id"]), ("mail", job["id"]))
        self.assertFalse(self.ack(job, "queued")["ok"])
        self.assertTrue(self.ack(job, "notified")["ok"])
        self.assertIsNone(self.claim())
        self.assertEqual(DotRun.objects.get().status, "notified")
        self.assertEqual(self.inbox()["recent"], [])

    def test_due_reminder_and_targeted_daily_queue_do_not_complete_work(self):
        CompanyMilestone.objects.create(owner=self.owner, title="Fixture due", category="展会", contact="Fixture",
                                        due=self.now.date(), remind_on=self.now.date())
        for _ in range(2):
            page = self.client.get(reverse("enterprise-trade-operations"), {"report":"risks"})
            self.assertContains(page, "Fixture due", count=1)
        self.assertIsNone(self.claim())
        self.assertFalse(DotRun.objects.exists())
        self.rule()
        self.rule("delivery")
        paused = self.rule("product")
        self.assertEqual(self.change(paused, "pause").status_code, 302)
        self.now -= timedelta(minutes=1)
        self.assertIsNone(self.claim())
        self.now += timedelta(hours=2)
        jobs = []
        for _ in range(2):
            job = self.claim()
            jobs.append(job["role"])
            self.assertEqual(job["text"], "Fixture " + job["role"])
            self.assertTrue(self.ack(job, "queued")["ok"])
            row = self.inbox(job["role"])
            self.assertEqual([x["status"] for x in row["recent"]], ["queued"])
            self.assertIn("执行结果未知", row["execution_status"])
        self.assertCountEqual(jobs, ["center", "delivery"])
        self.assertIsNone(self.claim())
        self.assertFalse(paused.runs.exists())
        self.assertFalse(BusinessDispatch.objects.exists())
        self.assertFalse(WorkflowTask.objects.exists())
        self.assertFalse(EventLog.objects.exists())
