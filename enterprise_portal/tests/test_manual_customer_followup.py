from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html.parser import HTMLParser
from threading import Barrier
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import close_old_connections, connections
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    OwnerCustomerCommunication, OwnerCustomerFollowupAction, OwnerCustomerFollowupActionDecision,
    OwnerCustomerFollowupPrediction, OwnerCustomerProfile,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Customer


class FollowupControls(HTMLParser):
    """Read only the manual follow-up form, not adjacent status and reminder forms."""
    def __init__(self, response):
        super().__init__()
        self.inside = False
        self.controls = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form":
            self.inside = fields.get("data-testid") == "followup-form"
        elif self.inside and fields.get("name"):
            self.controls.setdefault(fields["name"], []).append((tag, fields))

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False

    def field(self, name):
        (field,) = self.controls[name]
        return field[1]


class ManualFollowupTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("manual-owner")
        self.customer = Customer.objects.create(display_name="合成客户·手工跟进")
        self.url = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        controls = FollowupControls(self.client.get(self.url))
        self.today = timezone.localdate()
        self.token = controls.field("csrfmiddlewaretoken")["value"]
        self.payload = {
            "operation": controls.field("operation")["value"],
            "revision": controls.field("revision")["value"],
            "csrfmiddlewaretoken": self.token,
            "happened_on": str(self.today), "channel": "phone", "summary": "合成跟进 <甲> & 确认",
            "next_follow_up_on": str(self.today + timedelta(days=6)), "resolves": "",
        }
        self.assertEqual(self.payload["operation"], "log_communication")
        self.assertEqual(controls.field("revision")["type"], "hidden")

    def contact(self, revision):
        response = self.client.post(self.url, dict(operation="save_contact", name="合成联系人",
                                                   csrfmiddlewaretoken=self.token, revision=revision))
        self.assertEqual(response.status_code, 302)

    def test_receipt_persistence_and_late_post_after_another_change(self):
        response = self.client.post(self.url + "?tab=overview", self.payload)
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response.url)
        self.assertContains(page, "沟通记录已保存。", count=1)
        self.assertContains(page, "合成跟进 &lt;甲&gt; &amp; 确认")
        self.assertNotContains(self.client.get(self.url), "沟通记录已保存。")
        self.contact(1)
        for _ in range(2):
            delayed = self.client.post(self.url, self.payload)
            self.assertEqual(delayed.status_code, 409)
            self.assertNotIn("checked", FollowupControls(delayed).field("revision"))
        log = OwnerCustomerCommunication.objects.get()
        self.assertEqual((log.profile.owner, log.profile.customer), (self.owner, self.customer))
        self.assertEqual((log.happened_on, log.channel, log.summary), (self.today, "phone", self.payload["summary"]))
        self.assertEqual(str(log.next_follow_up_on), self.payload["next_follow_up_on"])
        self.assertEqual(log.profile.revision, 2)
        self.assertEqual(log.profile.contacts[0]["name"], "合成联系人")
        other = User.objects.create_superuser("separate-owner")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(self.url), "合成跟进")
        reader = EmailVerifiedClient()
        reader.force_login(User.objects.create_user("manual-reader"))
        self.assertEqual(reader.post(self.url, self.payload).status_code, 403)
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 1)

    def test_stale_draft_survives_and_cannot_submit_without_review(self):
        self.contact(0)
        page = self.client.post(self.url, self.payload)
        self.assertEqual(page.status_code, 409)
        form = page.context["communication_form"]
        self.assertTrue(form.is_bound)
        for name in ("summary", "channel", "happened_on", "next_follow_up_on"):
            self.assertEqual(form[name].value(), self.payload[name])
        self.assertContains(page, "合成跟进 &lt;甲&gt; &amp; 确认", status_code=409)
        self.assertContains(page, "本次未新增", status_code=409)
        controls = FollowupControls(page)
        revision = controls.field("revision")
        self.assertEqual(revision["type"], "checkbox")
        self.assertIn("required", revision)
        self.assertNotIn("checked", revision)
        self.assertEqual(revision["value"], "1")
        unchecked = self.payload.copy()
        del unchecked["revision"]
        self.assertEqual(self.client.post(self.url, unchecked).status_code, 409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        reviewed = dict(self.payload, revision=revision["value"])
        self.assertEqual(self.client.post(self.url, reviewed).status_code, 302)
        self.assertEqual(self.client.post(self.url, reviewed).status_code, 409)
        self.assertEqual(OwnerCustomerCommunication.objects.get().profile.revision, 2)
        self.assertEqual(OwnerCustomerProfile.objects.get().contacts[0]["name"], "合成联系人")

    def test_invalid_date_is_editable_and_repeated_revision_keys_do_not_write(self):
        bad = dict(self.payload, next_follow_up_on=str(self.today - timedelta(days=1)))
        page = self.client.post(self.url, bad)
        self.assertContains(page, "下次跟进不能早于本次沟通", status_code=400)
        self.assertEqual(page.context["communication_form"]["summary"].value(), self.payload["summary"])
        self.assertEqual(self.client.post(self.url, dict(self.payload, revision=["0", "0"])).status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 302)

    def test_no_longer_available_suggestion_can_be_explicitly_unlinked(self):
        prediction = OwnerCustomerFollowupPrediction.objects.create(
            owner=self.owner, customer=self.customer, predicted_on=self.today,
            rule_id="test", rule_version="synthetic", result="recommended", inputs_hash=uuid4().hex,
        )
        action = OwnerCustomerFollowupAction.objects.create(
            owner=self.owner, customer=self.customer, prediction=prediction, suggestion="合成建议待处理",
            status="accepted", request_key=uuid4().hex, payload_digest=uuid4().hex,
        )
        self.assertContains(self.client.get(self.url), f'value="{action.pk}"')
        OwnerCustomerFollowupActionDecision.objects.create(
            owner=self.owner, action=action, expected_status="accepted", status="dismissed", request_key=uuid4().hex,
        )
        page = self.client.post(self.url, dict(self.payload, resolves=str(action.pk)))
        self.assertEqual(page.status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(FollowupControls(page).controls["resolves"][0][0], "select")
        self.assertContains(page, "原关联建议已不可用", status_code=400)
        self.assertEqual(page.context["communication_form"]["summary"].value(), self.payload["summary"])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 302)
        self.assertIsNone(OwnerCustomerCommunication.objects.get().resolves_id)
        self.assertEqual(action.decisions.get().status, "dismissed")

    def test_recovery_respects_new_stop_and_archive_and_does_not_write_on_missing_csrf(self):
        self.assertEqual(self.client.post(self.url, dict(self.payload, csrfmiddlewaretoken="")).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(operation="save_profile", status="active",
            revision=0, outreach="stop", csrfmiddlewaretoken=self.token)).status_code, 302)
        stale = self.client.post(self.url, self.payload)
        self.assertEqual(stale.status_code, 409)
        revision = FollowupControls(stale).field("revision")["value"]
        blocked = self.client.post(self.url, dict(self.payload, revision=revision))
        self.assertContains(blocked, "请清空下次跟进日期", status_code=400)
        self.assertEqual(blocked.context["communication_form"]["summary"].value(), self.payload["summary"])
        self.assertEqual(self.client.post(self.url, dict(operation="archive_profile", revision=revision,
            confirm="yes", csrfmiddlewaretoken=self.token)).status_code, 302)
        archived = self.client.post(self.url, self.payload)
        self.assertNotContains(archived, 'data-testid="followup-form"', status_code=409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertTrue(OwnerCustomerProfile.objects.get().archived)


class ConcurrentManualFollowupTests(TransactionTestCase):
    def test_two_concurrent_submits_append_once(self):
        owner = User.objects.create_superuser("manual-concurrent")
        customer = Customer.objects.create(display_name="合成客户·并发")
        url = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        payload = dict(operation="log_communication", revision="0", happened_on=str(timezone.localdate()),
                       channel="email", summary="合成并发提交")
        barrier = Barrier(2)
        clients = [EmailVerifiedClient(), EmailVerifiedClient()]
        for client in clients:
            client.force_login(owner)

        def submit(client):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return client.post(url, payload).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, clients)), [302, 409])
        self.assertEqual(OwnerCustomerCommunication.objects.get().profile.revision, 1)
