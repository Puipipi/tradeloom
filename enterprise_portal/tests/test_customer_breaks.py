from datetime import date, datetime, timezone
from itertools import islice
from unittest import TestCase

from django.core.exceptions import ValidationError

from enterprise_portal.customer_breaks import (
    break_periods, candidate_days, normalize_breaks, upcoming_break,
)


class CustomerBreakDates(TestCase):
    def test_merge_single_days_overlapping_and_adjacent_ranges_without_expanding(self):
        source = ("2028-03-02，2028-02-29 至 2028-03-01\r\n2028-03-01；"
                  "2028-02-28~2028-02-29、2028-03-04")
        saved = normalize_breaks(source)
        self.assertEqual(saved, "2028-02-28..2028-03-02\n2028-03-04")
        self.assertEqual(normalize_breaks(saved), saved)
        actual = candidate_days(date(2028, 2, 27), break_periods(saved))
        self.assertEqual(list(islice(actual, 3)), [date(2028, 2, 27), date(2028, 3, 3), date(2028, 3, 5)])
        self.assertEqual(normalize_breaks(""), "")

    def test_invalid_ranges_do_not_silently_shorten_a_break(self):
        for value in ("2027-02-29", "2026-03-04 至 2026-03-01", "2026-03-01..", "2026/03/02",
                      "2027-01-01, not a day", "2027-01-01," * 100, 42, None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                normalize_breaks(value)

    def test_seven_day_warning_tracks_the_confirmed_zone_and_retires_after_inclusive_end(self):
        profile = dict(timezone="Asia/Tokyo", contact_breaks="2026-12-28..2027-01-02")
        def at(stamp):
            return upcoming_break(profile, datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc))
        self.assertIsNone(at("2026-12-20T14:59"))
        self.assertEqual(at("2026-12-20T15:00"), {
            "start": "2026-12-28", "end": "2027-01-02", "remaining": 7,
        })
        self.assertEqual(at("2027-01-02T14:59")["remaining"], 0)
        self.assertIsNone(at("2027-01-02T15:00"))
        for zone in ("", "Tokyo", "CST", "../Asia/Tokyo"):
            profile["timezone"] = zone
            self.assertIsNone(at("2026-12-28T15:00"))

    def test_long_or_unbounded_end_does_not_loop_over_each_holiday_date(self):
        self.assertEqual(next(candidate_days(date(2026, 7, 1),
                                            break_periods("2026-06-25..2026-09-01"))), date(2026, 9, 2))
        self.assertEqual(list(candidate_days(date(2026, 7, 1),
                                             break_periods("2026-06-25..9999-12-31"))), [])
