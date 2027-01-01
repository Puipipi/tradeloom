"""Customer-local contact days apply to the whole reminder, including after midnight."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import SimpleTestCase, override_settings

from enterprise_portal.customer_outreach import calendar_file, contact_windows
from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_contact_break_due as due
from .test_contact_break_windows import profile


class WeekdayBoundaryTests(SimpleTestCase):
    def test_weekday_limit_uses_last_included_instant_not_end_or_beijing_day(self):
        now = datetime(2027, 1, 9, 7, 40, tzinfo=timezone.utc)  # Friday 23:40 in Los Angeles.
        buyer = profile("America/Los_Angeles", "23:45")
        self.assertEqual(calendar_file(buyer, None, "20270109T074500Z", now).status_code, 200)
        buyer.details["local_time"] = "23:46"
        for breaks in ("", "2027-02-01"):
            with self.subTest(breaks=breaks):
                buyer.details["contact_breaks"] = breaks
                self.assertEqual(calendar_file(buyer, None, "20270109T074600Z", now).status_code, 409)
                first = contact_windows(buyer, None, now)["windows"][0]
                self.assertEqual(first["local"], "2027-01-11 23:46")
        buyer.details["contact_days"] = "56"  # Friday and Saturday are explicitly allowed.
        self.assertEqual(calendar_file(buyer, None, "20270109T074600Z", now).status_code, 200)
        buyer.details["contact_days"] = "5"
        self.assertEqual(contact_windows(buyer, None, now)["windows"], [])

    def test_tokyo_saturday_and_new_york_clock_changes_export_the_same_real_instant(self):
        for name, at, days, now, local, cn, utc, end in (
            ("Asia/Tokyo", "00:15", "6", "2027-01-08T15:00", "2027-01-09 00:15",
             "2027-01-08 23:15", "20270108T151500Z", "00:30"),
            ("America/New_York", "01:55", "7", "2027-03-14T06:40", "2027-03-14 01:55",
             "2027-03-14 14:55", "20270314T065500Z", "03:10"),
            ("America/New_York", "01:30", "7", "2027-11-07T05:00", "2027-11-14 01:30",
             "2027-11-14 14:30", "20271114T063000Z", "01:45"),
        ):
            with self.subTest(zone=name, now=now):
                instant = datetime.fromisoformat(now).replace(tzinfo=timezone.utc)
                buyer = profile(name, at, days)
                first = contact_windows(buyer, None, instant)["windows"][0]
                self.assertEqual((first["local"], first["cn"], first["utc"]), (local, cn, utc))
                event = calendar_file(buyer, None, first["utc"], instant).content.decode().split("\r\n")
                self.assertIn("DURATION:PT15M", event)
                self.assertIn("DTSTART:" + utc, event)
                start = datetime.strptime(utc, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                self.assertEqual((start + timedelta(minutes=15)).astimezone(ZoneInfo(name)).strftime("%H:%M"), end)


@override_settings(TIME_ZONE="Asia/Shanghai")
class FollowupCalendarTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(due.ContactBreakDueTests.setUpTestData.__func__)

    @patch("django.utils.timezone.now", return_value=datetime(2027, 1, 9, 7, 40, tzinfo=timezone.utc))
    def test_form_skips_weekend_spills_and_multiple_closures_and_rechecks_old_selection(self, clock):
        self.client.force_login(self.owner)
        settings = dict(operation="save_profile", revision=0, status="active", timezone="America/Los_Angeles",
                        contact_days="123456", local_time="23:55",
                        contact_breaks="2027-01-11..2027-01-12，2027-01-14\n2027-01-18..2027-01-19")
        self.assertEqual(self.client.post(self.detail, settings).status_code, 302)
        old = self.client.get(self.detail)
        stamp = "20270109T075500Z"
        self.assertContains(old, f'name="slot" value="{stamp}"')
        data = dict(operation="calendar_followup", revision=old.context["crm_revision"], slot=stamp)
        self.assertContains(self.client.post(self.detail, data), "DTSTART:" + stamp)
        self.assertEqual(self.client.post(self.detail, dict(settings, contact_days="12345",
                                                            revision=data["revision"])).status_code, 302)
        current = self.client.get(self.detail)
        revision = current.context["crm_revision"]
        self.assertNotContains(self.client.post(self.detail, data), "BEGIN:VCALENDAR", status_code=409)
        with self.subTest(path="download with current revision"):
            self.assertNotContains(self.client.post(self.detail, dict(data, revision=revision)),
                                   "BEGIN:VCALENDAR", status_code=409)
        with self.subTest(path="rendered times"):
            self.assertNotContains(current, f'name="slot" value="{stamp}"')
        windows = current.context["contact_windows"]["windows"]
        self.assertEqual([w["local"] for w in windows], ["2027-01-20 23:55", "2027-01-21 23:55", "2027-01-25 23:55"])
        for w in windows:
            self.assertContains(current, "客户当地 " + w["local"])
            self.assertContains(current, "北京 " + w["cn"])
            self.assertContains(current, f'name="slot" value="{w["utc"]}"')
            result = self.client.post(self.detail, dict(data, revision=revision, slot=w["utc"]))
            self.assertEqual(result.status_code, 200)
            self.assertIn("text/calendar", result["Content-Type"])
            lines = result.content.decode().split("\r\n")
            self.assertIn("DURATION:PT15M", lines)
            self.assertIn("CLASS:PRIVATE", lines)
            stamps = [s[8:] for s in lines if s.startswith("DTSTART:")]
            self.assertEqual(stamps, [w["utc"]])
            start = datetime.strptime(stamps[0], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            for key, name in (("local", settings["timezone"]), ("cn", "Asia/Shanghai")):
                self.assertEqual(start.astimezone(ZoneInfo(name)).strftime("%Y-%m-%d %H:%M"), w[key])
            self.assertNotContains(result, self.customer.display_name)
            self.assertNotContains(result, "ATTENDEE")
        self.assertEqual(OwnerCustomerProfile.objects.get().revision, revision)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)
