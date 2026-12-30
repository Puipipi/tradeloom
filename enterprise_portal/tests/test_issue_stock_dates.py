from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_report_materials as reports
from .test_trade_handoff import day


class IssueEffectiveDateTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(reports.MaterialReportTests.setUpTestData.__func__)
    verified_client = reports.MaterialReportTests.verified_client
    step_url = reports.MaterialReportTests.step_url
    step = reports.MaterialReportTests.step
    pricing_case = reports.MaterialReportTests.pricing_case
    receipt = reports.MaterialReportTests.receipt
    movement = reports.MaterialReportTests.movement

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.pricing_case()
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟厂", name="织带",
                  purchase="P", tax="含税", arrival=day(-5), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")

    def balances(self):
        row = state(self.order)["materials"]["M"]
        return row.received, row.issued, row.free, row.shortage

    def test_issue_cannot_predate_reinspection_or_count_rejected_quantity(self):
        self.receipt("M", "H", 100, day=day(-3), failed=1)
        self.assertEqual(self.balances(), (0, 0, 0, 100))
        self.receipt("M", "H", 100, day=day(), bad=2)
        self.movement("M", 98, reject="领料日期")
        self.assertEqual(self.order.steps.filter(kind="stock").count(), 2)
        self.assertEqual(self.balances(), (98, 0, 98, 2))
        self.movement("M", 99, reject="超过可用数量", day=day())
        self.movement("M", 98, day=day())
        self.assertEqual(self.balances(), (98, 98, 0, 2))

    def test_intervening_issue_must_remain_covered_before_next_delivery(self):
        self.receipt("M", "A", 10, day=day(-4))
        self.movement("M", 8, day=day(-2))
        self.receipt("M", "B", 30, day=day())
        self.movement("M", "2.000001", reject="领料日期", day=day(-3))
        self.movement("M", 2, day=day(-4))
        self.assertEqual(self.balances(), (40, 10, 30, 60))

    def test_issue_cannot_use_a_later_return(self):
        self.receipt("M", "A", 10, day=day(-4))
        self.movement("M", 10, day=day(-3))
        self.movement("M", 2, "余料退库", day=day(-1))
        self.movement("M", 2, reject="领料日期", day=day(-2))
        self.movement("M", 2, day=day(-1))
        self.assertEqual(self.balances(), (10, 10, 0, 90))

    def test_recount_does_not_free_reserved_stock_retroactively(self):
        self.receipt("M", "A", 110, day=day(-4))
        self.movement("M", 100, day=day(-3))
        plan = self.step("plan", item="A", process="整理", station="机", operator="甲班",
                         start=day(-3), machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=day(-3), operator="甲班", hours=2, good=100, bad=0, used=100, waste=0)
        fields = dict(action="remnant", material="M", tag="Roll", bin_name="仓", evidence="实点")
        lot = self.step("stock", **fields, day=day(-2), remaining=8)
        self.step("stock", **fields, day=day(), remaining=5, recount=lot.pk)
        self.movement("M", 3, reject="领料日期", day=day(-1))
        self.movement("M", 2, day=day(-1))
        self.assertEqual(self.balances(), (110, 102, 3, 0))
