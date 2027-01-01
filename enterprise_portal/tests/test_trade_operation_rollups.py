"""Production summaries distinguish scheduled operations even when their names match."""
from datetime import timedelta

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class OperationRollupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    prepare_reports = flow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.first, = self.prepare_reports()

    def repeat(self):
        return self.step("plan", item="A", process="卷带", station="乙机", operator="班", start=flow.day(),
                         task_sample="样", machines=1, workers=1, rate=100, sequence=2)

    def report(self, plan, good, hours, bad=0, day=None):
        self.step("report", plan=str(plan.pk), day=day or flow.day(), operator="甲班",
                  hours=hours, good=good, bad=bad, used=good if plan == self.first else 0, waste=0)

    def test_same_name_and_team_reopen_as_two_operations_in_both_tables(self):
        second = self.repeat()
        self.report(self.first, 8, "0.25")
        self.report(self.first, 12, "0.75", bad=1)
        self.report(second, 20, 5)
        page = self.client.get(self.step_url("report"))
        expected = {
            "1 卷带 · 机": ("20", "1", "1", "20", "95.2%", "分批核对"),
            "2 卷带 · 乙机": ("20", "0", "5", "4", "100.0%", "待补数量"),
        }
        for period in ("daily", "weekly"):
            rows = page.context[period]
            self.assertEqual(len(rows), 2)
            self.assertEqual({row[3]: row[4:] for row in rows}, expected)
        for label in expected:
            self.assertContains(page, f"<td>{label}</td>", count=2)
        self.assertEqual([p.done for p in page.context["plans"].values()], [20, 20])

    def test_same_name_on_separate_days_still_stays_separate_within_week(self):
        second = self.repeat()
        monday = flow.day(-flow.day().weekday() - 7)
        self.report(self.first, 18, 2, day=monday)
        self.report(second, 12, 3, day=monday + timedelta(days=1))
        snapshot = state(self.order)
        self.assertEqual([(row[0], row[3]) for row in snapshot["daily"]],
                         [(monday + timedelta(days=1), "2 卷带 · 乙机"), (monday, "1 卷带 · 机")])
        self.assertCountEqual([(row[0], row[3], row[7]) for row in snapshot["weekly"]],
                              [(monday, "1 卷带 · 机", "9"), (monday, "2 卷带 · 乙机", "4")])

    def test_single_operation_preserves_label_and_combines_hours_before_division(self):
        self.report(self.first, 10, 1)
        self.report(self.first, 14, 3)
        snapshot = state(self.order)
        for period in ("daily", "weekly"):
            row, = snapshot[period]
            self.assertEqual(row[1:], ("甲班", "A", "卷带", "24", "0", "4", "6", "100.0%", "分批核对"))
