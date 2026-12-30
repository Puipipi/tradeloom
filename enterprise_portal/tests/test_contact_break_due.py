"""A dated review remains due while the customer's local calendar is closed."""
from datetime import date, datetime, timezone
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer


@override_settings(TIME_ZONE="Asia/Shanghai")
class ContactBreakDueTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = User.objects.create_user("review-owner")
        cls.peer = User.objects.create_user("review-peer")
        Group.objects.get(name="企业老板").user_set.add(cls.owner, cls.peer)
        cls.customer = Customer.objects.create(display_name="合成西岸客户")
        cls.home = reverse("enterprise-workbench-overview")
        cls.detail = reverse("enterprise-workbench-customer-detail", args=[cls.customer.pk])
        cls.link = cls.detail + "?tab=overview#followups"

    def setUp(self):
        super().setUp()
        self.clock = self.enterContext(patch("django.utils.timezone.now",
            return_value=datetime(2027, 1, 13, 9, tzinfo=timezone.utc)))
        self.client.force_login(self.owner)
        self.settings_data = dict(operation="save_profile", revision=0, status="active",
                                  timezone="America/Los_Angeles", contact_days="12345", local_time="09:00",
                                  contact_gap=2, contact_breaks="2027-01-11..2027-01-13")
        self.assertEqual(self.client.post(self.detail, self.settings_data).status_code, 302)
        self.entry = dict(operation="log_communication", revision=1, channel="phone", happened_on="2027-01-11",
                          summary="合成样品进度核对", next_follow_up_on="2027-01-13")

    def review_row(self, html):
        target = f'href="{self.link}"'
        self.assertEqual(html.count(target), 1)
        row = strip_tags(html.split(target, 1)[1].split(">", 1)[1].split("</a>", 1)[0])
        self.assertIn(self.customer.display_name, row)
        self.assertIn("2027-01-13", row)
        return row

    def test_too_early_error_describes_only_the_minimum_gap(self):
        result = self.client.post(self.detail, dict(self.entry, next_follow_up_on="2027-01-12"))
        self.assertContains(result, "客户正在休假", status_code=400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(OwnerCustomerProfile.objects.get(owner=self.owner).revision, 1)
        # The hidden profile tab already labels the gap. Check the rejected field itself.
        error = result.context["communication_form"].errors["next_follow_up_on"][0]
        self.assertContains(result, error, status_code=400)
        self.assertIn("2027-01-13", error)
        self.assertIn("最短联系间隔", error)
        self.assertNotIn("最早可在 2027-01-13 跟进", error)

    def test_due_review_keeps_link_and_count_through_local_midnight(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        # Beijing is already on Jan 14 for both requests around the Los Angeles midnight.
        for moment, closed in ((datetime(2027, 1, 13, 9, tzinfo=timezone.utc), True),
                               (datetime(2027, 1, 14, 7, 59, tzinfo=timezone.utc), True),
                               (datetime(2027, 1, 14, 8, tzinfo=timezone.utc), False)):
            with self.subTest(utc=moment):
                self.clock.return_value = moment
                page = self.client.get(self.home)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.context["journey"]["customer_due_count"], 1)
                self.assertContains(page, "客户档案 1 · 名录 0")
                row = self.review_row(page.content.decode())
                if closed:
                    self.assertIn("客户正在休假", row)
                    self.assertIn("原计划回访", row)
                else:
                    self.assertIn("客户回访", row)
                    self.assertNotIn("客户正在休假", row)
                    self.assertNotIn("原计划回访", row)

    def test_agenda_and_detail_distinguish_due_review_from_active_contact(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        agenda = reverse("enterprise-trade-operations") + "?report=risks"
        self.assertContains(self.client.get(agenda), "原计划回访 · 客户正在休假")
        self.assertContains(self.client.get(self.detail), "原计划回访 2027-01-13")
        self.clock.return_value = datetime(2027, 1, 14, 8, tzinfo=timezone.utc)
        self.assertContains(self.client.get(agenda), "客户回访 · 合成西岸客户")
        self.assertContains(self.client.get(self.detail), "下次跟进 2027-01-13")

    def test_panel_refresh_replaces_closed_label_after_local_end(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        self.clock.return_value = datetime(2027, 1, 14, 7, 59, tzinfo=timezone.utc)
        prior = self.client.get(self.home)
        self.clock.return_value = datetime(2027, 1, 14, 8, tzinfo=timezone.utc)
        refresh = self.client.get(self.home, HTTP_X_TRADELOOM_PANEL=ui_policy_snapshot(self.owner)["ui_revision"],
                                  HTTP_X_TRADELOOM_VERSION=prior.context["snapshot_version"])
        self.assertEqual(refresh.status_code, 200)
        row = self.review_row(refresh.json()["html"])
        self.assertIn("客户回访", row)
        self.assertNotIn("客户正在休假", row)
        self.assertNotIn("原计划回访", row)

    def test_manual_review_is_saved_but_closed_calendar_slot_is_rejected(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        log = OwnerCustomerCommunication.objects.get()
        self.assertEqual(log.next_follow_up_on, date(2027, 1, 13))
        detail = self.client.get(self.link)
        self.assertContains(detail, "客户正在休假")
        first = detail.context["contact_windows"]["windows"][0]
        self.assertEqual(first["utc"], "20270114T170000Z")
        payload = dict(operation="calendar_followup", revision=detail.context["crm_revision"])
        rejected = self.client.post(self.detail, dict(payload, slot="20270113T170000Z"))
        self.assertNotContains(rejected, "BEGIN:VCALENDAR", status_code=409)
        allowed = self.client.post(self.detail, dict(payload, slot=first["utc"]))
        self.assertContains(allowed, "DTSTART:20270114T170000Z")
        self.assertNotContains(allowed, "ATTENDEE")
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 1)
        self.assertFalse(mail.outbox)

    def test_stop_suppresses_review_without_erasing_the_plan(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        stop = dict(self.settings_data, revision=2, outreach="stop")
        self.assertEqual(self.client.post(self.detail, stop).status_code, 302)
        page = self.client.get(self.home)
        self.assertEqual(page.context["journey"]["customer_due_count"], 0)
        self.assertNotContains(page, self.link)
        self.assertNotContains(page, "客户正在休假")
        self.assertEqual(OwnerCustomerCommunication.objects.get().next_follow_up_on, date(2027, 1, 13))

    def test_revoked_owner_cannot_refresh_private_due_row(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        page = self.client.get(self.home)
        self.assertContains(page, self.link)
        revision = ui_policy_snapshot(self.owner)["ui_revision"]
        self.owner.groups.remove(Group.objects.get(name="企业老板"))
        refresh = self.client.get(self.home, HTTP_X_TRADELOOM_PANEL=revision,
                                  HTTP_X_TRADELOOM_VERSION=page.context["snapshot_version"])
        self.assertIn(refresh.status_code, (200, 403))
        for response in (refresh, self.client.get(self.home)):
            self.assertNotIn(self.link, response.content.decode())
            self.assertNotIn(self.customer.display_name, response.content.decode())
            self.assertNotIn("客户正在休假", response.content.decode())

    def test_another_owner_with_same_customer_and_upcoming_break_has_ordinary_review(self):
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        self.client.force_login(self.peer)
        empty = self.client.get(self.home)
        self.assertEqual(empty.context["journey"]["customer_due_count"], 0)
        self.assertNotContains(empty, self.link)
        peer = dict(self.settings_data, contact_breaks="2027-01-15")
        self.assertEqual(self.client.post(self.detail, peer).status_code, 302)
        self.assertEqual(self.client.post(self.detail, self.entry).status_code, 302)
        page = self.client.get(self.home)
        self.assertEqual(page.context["journey"]["customer_due_count"], 1)
        row = self.review_row(page.content.decode())
        self.assertIn("客户回访", row)
        self.assertNotIn("客户正在休假", row)
        self.assertNotIn("原计划回访", row)
