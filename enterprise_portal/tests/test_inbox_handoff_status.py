"""PZ32. Synthetic internal dispatches and separate one-time workflow navigation."""
from datetime import datetime, timedelta, timezone as utc
import os
from secrets import token_hex
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import WorkflowHandoff
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import BusinessDispatch, EventLog, Task, WorkflowStep, WorkflowTask
from . import test_workflow_dispatch_receipts as existing


def actor(role):
    return dict(agent_id=role, session_id=f"synthetic-{role}", agent_preset=f"tradeloom-{role}")


@override_settings(ROOT_URLCONF="workbench.urls", MIDDLEWARE=[])
class InboxStatusTests(TestCase):
    post = existing.WorkflowDispatchReceiptTests.post
    inbox = existing.WorkflowDispatchReceiptTests.inbox

    def setUp(self):
        super().setUp()
        bridge = token_hex(32)
        self.enterContext(patch.dict(os.environ, TRADELOOM_NATIVE_BRIDGE_KEY=bridge))
        self.header = {"HTTP_X_TRADELOOM_NATIVE_BRIDGE": bridge}
        self.now = datetime(2028, 3, 15, 9, 0, tzinfo=utc.utc)
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        self.center, self.product, self.delivery = map(actor, ("center", "product", "delivery"))
        self.outgoing = self.create("request", self.center, self.product, "action", "scene-A")
        self.notice = self.create("notice", self.product, self.center, "notification", "scene-A")
        self.other = self.create("other", self.delivery, self.product, "action", "scene-B")

    def create(self, key, sender, recipient, kind, source):
        self.now += timedelta(seconds=1)
        body = dict(actor=sender, recipient=recipient, idempotency_key=key, kind=kind,
                    source=source, requirement="核对记录")
        row = self.post("dispatches", body, 202)["dispatch"]
        self.assertEqual((row["sender"], row["recipient"], row["source"]), (sender, recipient, source))
        self.assertEqual((row["status"], row["receipt"], row["claimed_at"]), ("queued", None, None))
        return row

    def claim(self, row, result):
        self.now += timedelta(seconds=1)
        data = self.post(f'dispatches/{row["id"]}/claim', {"actor": row["recipient"]})
        self.assertEqual(data["result"], result)
        return data["dispatch"]

    def boxes(self, actor, incoming, outgoing):
        with CaptureQueriesContext(connection) as queries:
            received = self.inbox(actor)
            sent = self.inbox(actor, "outbox")
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries))
        self.assertEqual(received, incoming)
        self.assertEqual(sent, outgoing)
        for row in received + sent:
            self.assertTrue({"read_at", "unread", "read", "is_read"}.isdisjoint(row))

    def test_same_caption_listing_does_not_claim_or_mark_read(self):
        rows = (self.outgoing, self.notice, self.other)
        self.assertEqual(len({r["id"] for r in rows}), 3)
        self.assertEqual({r["requirement"] for r in rows}, {"核对记录"})
        times = [datetime.fromisoformat(r["created_at"]) for r in rows]
        self.assertEqual([b-a for a, b in zip(times, times[1:])], [timedelta(seconds=1)] * 2)
        before = list(BusinessDispatch.objects.values())
        for _ in range(2):
            self.boxes(self.center, [self.notice], [self.outgoing])
            self.boxes(self.product, [self.other, self.outgoing], [self.notice])
            self.boxes(self.delivery, [], [self.other])
        self.assertEqual(list(BusinessDispatch.objects.values()), before)
        self.assertTrue({"read_at", "unread", "read", "is_read"}.isdisjoint(
            f.name for f in BusinessDispatch._meta.fields))

    def test_notice_acknowledgement_does_not_finish_an_action_or_clear_another_scene(self):
        claimed = self.claim(self.outgoing, "claimed")
        self.assertEqual((claimed["status"], claimed["closed_at"], claimed["receipt"]), ("claimed", None, None))
        self.assertTrue(claimed["claimed_at"])
        self.boxes(self.center, [self.notice], [claimed])
        self.boxes(self.product, [self.other, claimed], [self.notice])
        ack = self.claim(self.notice, "acknowledged")
        self.assertEqual(ack["receipt"], {"status": "acknowledged", "result": "Received"})
        self.assertEqual(ack["claimed_at"], ack["closed_at"])
        self.assertEqual(self.claim(self.notice, "already_acknowledged"), ack)
        self.assertEqual(self.claim(self.other, "busy"), self.other)
        self.boxes(self.center, [], [claimed])
        self.boxes(self.product, [self.other, claimed], [ack])
        self.boxes(self.delivery, [], [self.other])
        self.post(f'dispatches/{ack["id"]}/receipt', dict(actor=self.center, status="completed", result="done"),
                  409, "dispatch_kind_conflict")
        self.assertEqual(self.claim(self.outgoing, "already_claimed"), claimed)
        receipt = {"actor": self.product, "status": "completed", "result": "合成核对结果"}
        url = f'dispatches/{claimed["id"]}/receipt'
        closed = self.post(url, receipt)["dispatch"]
        self.assertEqual(closed["receipt"], {"status": "completed", "result": "合成核对结果"})
        self.assertEqual((closed["id"], closed["claimed_at"]), (claimed["id"], claimed["claimed_at"]))
        self.assertTrue(self.post(url, receipt)["replayed"])
        self.boxes(self.center, [], [closed])
        self.boxes(self.product, [self.other], [ack])
        self.boxes(self.delivery, [], [self.other])
        self.assertFalse(WorkflowTask.objects.exists())
        self.assertFalse(WorkflowStep.objects.exists())
        self.assertFalse(EventLog.objects.exists())

    def test_recipient_must_claim_first_and_failure_stays_on_its_record(self):
        url = f'dispatches/{self.outgoing["id"]}'
        failed = dict(actor=self.product, status="failed", result="资料待核对")
        self.post(url+"/receipt", failed, 409, "dispatch_not_claimed")
        self.post(url+"/claim", dict(actor=self.center), 403, "dispatch_recipient_forbidden")
        self.claim(self.outgoing, "claimed")
        closed = self.post(url+"/receipt", failed)["dispatch"]
        self.assertEqual((closed["status"], closed["receipt"]["result"]), ("failed", "资料待核对"))
        self.boxes(self.center, [self.notice], [closed])
        self.boxes(self.product, [self.other], [self.notice])
        self.boxes(self.delivery, [], [self.other])


class HandoffStatusTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        group, _ = Group.objects.get_or_create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner = User.objects.create_user("synthetic-reader")
        self.owner.groups.add(group)
        self.sender, self.receiver = EmailVerifiedClient(), EmailVerifiedClient()
        for client in (self.sender, self.receiver):
            client.force_login(self.owner)
        now = timezone.now()
        batch = Task.objects.create(title="核对记录", mode="test", status="confirmed", created_at=now, updated_at=now)
        self.first, self.second = [WorkflowTask.objects.create(batch=batch, user_goal="PRIVATE",
                                                               task_type="prepare_product_data") for _ in range(2)]
        self.receive = reverse("enterprise-workflow-handoff-receive")

    def issue(self, task):
        response = self.sender.post(reverse("enterprise-workflow-handoff-start", args=[task.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["workflow_id"], task.pk)
        self.assertIn("no-store", response["Cache-Control"])
        return response

    def test_sender_can_identify_the_exact_plan_without_claiming_a_read(self):
        for task, other in ((self.first, self.second), (self.second, self.first)):
            html = self.issue(task).content.decode()
            self.assertTrue(f"计划编号 <bdi>{task.pk}</bdi>" in html, "Missing visible plan identity")
            self.assertTrue(other.pk not in html and "PRIVATE" not in html)
            self.assertTrue("无法确认消息是否已读" in html, "No read evidence boundary")

    def test_replacement_is_disclosed_before_old_handoff_is_retried(self):
        old = self.issue(self.first)
        current = self.issue(self.second)
        self.assertEqual(WorkflowHandoff.objects.get(user=self.owner).workflow_id, self.second.pk)
        rejected = self.receiver.post(self.receive, {"code": old.context["code"]})
        self.assertEqual(rejected.status_code, 400)
        response = self.receiver.post(self.receive, {"code": current.context["code"]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("enterprise-workflow-detail", args=[self.second.pk]))
        self.assertTrue("上一个接力码随即失效" in old.content.decode(), "Missing replacement warning")
        self.assertTrue("被新码替换" in rejected.content.decode(), "Replacement not identified as possible")

    def test_opening_a_handoff_never_acknowledges_a_pending_dispatch(self):
        row = BusinessDispatch.objects.create(
            kind="action", sender_agent_id="center", sender_session_id="synthetic-center",
            sender_preset="tradeloom-center", recipient_agent_id="product", recipient_session_id="synthetic-product",
            recipient_preset="tradeloom-product", source=self.first.pk, requirement="核对记录",
            idempotency_key="one", request_fingerprint="a" * 64, delivery_result={"state": "queued"},
        )
        before = list(BusinessDispatch.objects.values())
        page = self.issue(self.first)
        form = {"code": page.context["code"]}
        self.assertEqual(self.receiver.get(self.receive).status_code, 200)
        self.assertEqual(self.receiver.post(self.receive, form).status_code, 302)
        self.assertEqual(self.receiver.post(self.receive, form).status_code, 400)
        self.assertEqual(list(BusinessDispatch.objects.values()), before)
        self.assertEqual(BusinessDispatch.objects.get(pk=row.pk).status, "queued")
        self.assertFalse(WorkflowStep.objects.exists())
        self.assertTrue("不会领取任务或提交回执" in page.content.decode(), "Missing distinction from dispatch claim")

    def test_invalid_readback_does_not_claim_to_know_why_or_disclose_a_plan(self):
        expired = self.issue(self.first)
        WorkflowHandoff.objects.filter(user=self.owner).update(expires_at=timezone.now()-timedelta(minutes=1))
        stale = self.receiver.post(self.receive, {"code": expired.context["code"]})
        current = self.issue(self.second)
        form = {"code": current.context["code"]}
        self.assertEqual(self.receiver.post(self.receive, form).status_code, 302)
        used = self.receiver.post(self.receive, form)
        for page in (stale, used):
            self.assertEqual(page.status_code, 400)
            html = page.content.decode()
            self.assertTrue(self.first.pk not in html and self.second.pk not in html)
            self.assertTrue("可能已使用、已过期或被新码替换" in html, "Missing qualified unavailable-code explanation")
        self.assertTrue("不会领取任务或提交回执" in self.receiver.get(self.receive).content.decode())
