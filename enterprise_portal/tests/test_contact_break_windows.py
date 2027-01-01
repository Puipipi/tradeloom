"""Customer-local breaks apply both to the displayed windows and to ICS download."""
from datetime import datetime, timezone

from django.test import SimpleTestCase

from enterprise_portal.customer_outreach import calendar_file, contact_windows
from enterprise_portal.models import OwnerCustomerProfile


def profile(zone, at, days="12345", breaks=""):
    return OwnerCustomerProfile(
        pk=31, owner_id=7, customer_id="a" * 32,
        details={"timezone": zone, "local_time": at, "contact_days": days, "contact_breaks": breaks},
    )


class ContactBreakWindowTests(SimpleTestCase):
    def test_new_york_break_invalidates_previously_downloadable_slot(self):
        now = datetime(2026, 7, 4, 15, tzinfo=timezone.utc)
        customer = profile("America/New_York", "16:30", days="1234567")
        # Saturday is explicitly available. No public holidays are inferred.
        old = contact_windows(customer, None, now)["windows"][0]
        self.assertEqual((old["local"], old["cn"], old["utc"]),
                         ("2026-07-04 16:30", "2026-07-05 04:30", "20260704T203000Z"))
        self.assertEqual(calendar_file(customer, None, old["utc"], now).status_code, 200)

        customer.details["contact_breaks"] = "2026-07-04"
        stale = calendar_file(customer, None, old["utc"], now)
        self.assertEqual(stale.status_code, 409)
        self.assertNotIn(b"BEGIN:VCALENDAR", stale.content)
        fresh = contact_windows(customer, None, now)["windows"][0]
        self.assertEqual((fresh["local"], fresh["cn"], fresh["utc"]),
                         ("2026-07-05 16:30", "2026-07-06 04:30", "20260705T203000Z"))
        response = calendar_file(customer, None, fresh["utc"], now)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"DTSTART:20260705T203000Z\r\n", response.content)
        self.assertNotIn(b"ATTENDEE", response.content)

    def test_tokyo_break_ends_while_shanghai_is_still_on_the_excluded_date(self):
        now = datetime(2026, 7, 5, 14, 30, tzinfo=timezone.utc)
        customer = profile("Asia/Tokyo", "00:15", breaks="2026-07-06")
        first = contact_windows(customer, None, now)["windows"][0]
        self.assertEqual((first["local"], first["cn"], first["utc"]),
                         ("2026-07-07 00:15", "2026-07-06 23:15", "20260706T151500Z"))
        self.assertEqual(calendar_file(customer, None, "20260705T151500Z", now).status_code, 409)

    def test_long_summer_break_is_inclusive_and_preserves_weekday_and_single_day_rules(self):
        now = datetime(2026, 7, 1, 0, tzinfo=timezone.utc)
        customer = profile("Asia/Shanghai", "09:00", breaks="2026-07-01..2026-08-14\n2026-08-18")
        slots = contact_windows(customer, None, now)["windows"]
        self.assertEqual([slot["utc"] for slot in slots],
                         ["20260817T010000Z", "20260819T010000Z", "20260820T010000Z"])
        self.assertEqual(calendar_file(customer, None, slots[0]["utc"], now).status_code, 200)

    def test_new_york_spring_gap_and_both_fall_folds_remain_unavailable(self):
        cases = (
            (datetime(2026, 3, 7, 12, tzinfo=timezone.utc), "02:30", "20260315T063000Z",
             ("20260308T063000Z", "20260308T073000Z")),
            (datetime(2026, 10, 31, 12, tzinfo=timezone.utc), "01:30", "20261108T063000Z",
             ("20261101T053000Z", "20261101T063000Z")),
        )
        for now, at, expected, invalid in cases:
            with self.subTest(at=at):
                customer = profile("America/New_York", at, days="7")
                self.assertEqual(contact_windows(customer, None, now)["windows"][0]["utc"], expected)
                for stamp in invalid:
                    self.assertEqual(calendar_file(customer, None, stamp, now).status_code, 409)

    def test_full_reminder_must_fit_before_customer_local_closure(self):
        now = datetime(2027, 1, 12, 7, 40, tzinfo=timezone.utc)
        customer = profile("America/Los_Angeles", "23:55", days="1234567", breaks="2027-01-12")
        first = contact_windows(customer, None, now)["windows"][0]
        self.assertEqual(first["local"], "2027-01-13 23:55")
        self.assertEqual(calendar_file(customer, None, "20270112T075500Z", now).status_code, 409)
        customer.details["local_time"] = "23:45"
        before_midnight = calendar_file(customer, None, "20270112T074500Z", now)
        self.assertEqual(before_midnight.status_code, 200)
        self.assertIn(b"DURATION:PT15M", before_midnight.content)

    def test_pause_guards_override_an_otherwise_available_slot(self):
        now = datetime(2026, 7, 6, 0, tzinfo=timezone.utc)
        for reason in ("archived", "blacklist", "stop"):
            with self.subTest(reason=reason):
                customer = profile("Asia/Shanghai", "09:00", breaks="2026-07-07")
                slot = contact_windows(customer, None, now)["windows"][0]["utc"]
                self.assertEqual(slot, "20260706T010000Z")
                if reason == "archived":
                    customer.archived = True
                elif reason == "blacklist":
                    customer.status = OwnerCustomerProfile.Status.BLACKLIST
                else:
                    customer.details["outreach"] = "stop"
                self.assertIsNone(contact_windows(customer, None, now))
                self.assertEqual(calendar_file(customer, None, slot, now).status_code, 409)
