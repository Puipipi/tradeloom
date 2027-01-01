from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_calendar import ShiftCalendar, share_shift
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as workflow


class CalendarWindowTests(SimpleTestCase):
    def test_shift_explicit_working_day_is_required_for_a_shared_weekend(self):
        saturday = date(2028, 1, 1)
        legacy = SimpleNamespace(begin=saturday, finish=saturday, calendar=ShiftCalendar({}))
        regular = SimpleNamespace(begin=saturday, finish=saturday, calendar=ShiftCalendar({"week": "双休"}))
        self.assertEqual(legacy.calendar.nth(saturday, 2, -1), date(2027, 12, 31))
        self.assertFalse(share_shift(legacy, regular))
        regular.calendar = ShiftCalendar({"week": "双休", "extra_days": "2028-01-01"})
        self.assertTrue(share_shift(legacy, regular))
        legacy.calendar = ShiftCalendar({"rest_days": "2028-01-01"})
        self.assertFalse(share_shift(legacy, regular))

    def test_shift_full_supported_span_across_century(self):
        first = date(2096, 2, 29)
        for week in ("", "周日休", "双休"):
            calendar = ShiftCalendar({"week": week})
            last = calendar.nth(first, 3650)
            self.assertEqual(calendar.nth(last, 3650, -1), calendar.nth(first, 1))
            self.assertGreater(last.year, 2100)


class CalendarFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    @patch("django.utils.timezone.localdate", return_value=date(2028, 2, 27))
    def test_shift_plan_february_closures_saturday_and_limits(self, _today):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        first, = self.prepare_reports()
        plan = dict(item="A", process="复核", station="工位二", operator="乙", start="2028-02-27",
                    machines=1, workers=1, rate=25, sequence=2, week="双休",
                    rest_days="2028-02-28，2028-03-01；2028-02-28", extra_days="2028-03-04")
        self.step("plan", "请核对日期", **dict(plan, rest_days="2100-02-29"))
        self.step("plan", "不能既休息又补班", **dict(plan, extra_days="2028-03-01"))
        self.step("plan", "排期跨度过大", **dict(plan, rate="0.01"))
        self.step("plan", "errorlist", **dict(plan, start="2101-01-01"))
        second = self.step("plan", **plan)
        stages = state(self.order)["plans"]
        self.assertEqual(stages[str(first.pk)].finish, date(2028, 2, 27))
        row = stages[str(second.pk)]
        self.assertEqual((row.begin, row.finish, row.latest),
                         (date(2028, 2, 29), date(2028, 3, 4), date(2028, 3, 4)))
        self.assertEqual((row.days, row.next_count), (4, 0))
        self.assertEqual(len(stages), 2)
