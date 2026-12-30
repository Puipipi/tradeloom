"""Owner report counts the latest dispatch once, with a separate signed-delivery rate."""
from decimal import Decimal

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class ParcelSignedConversionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = flow.reverse("enterprise-trade-operations")
        self.shipping = flow.reverse("enterprise-trade-shipping")
        self.report = self.ops + "?report=samples"
        flow.TradeHandoffTests.pricing_case(self)
        sample = self.step("sample", item="A", sample_id="Demo", edition="新制",
                           plate=0, film=0, proof_fee=0, payer="自担")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        self.fields = dict(action="parcel", swatches=[sample.pk], carrier="Demo", sent=flow.day(-30),
                           wait_days=3, outcome="待回访", postage=10)

    def parcel(self, tracking, **changes):
        return self.step("sample", **dict(self.fields, tracking=tracking, **changes))

    def test_signed_win_and_unsigned_dispatch_have_different_denominators(self):
        self.parcel("P1", signed=flow.day(-12), outcome="已转单", feedback="模拟")
        self.parcel("P2", sent=flow.day())
        page = self.client.get(self.report)
        self.assertContains(page, "寄样 2 次，签收 1 次，转单 1 次（50.00%）", count=3)
        self.assertContains(page, "已签收包裹转单率 100.00%（1/1）", count=3)
        self.assertContains(page, "未登记签收 1 次", count=3)

    def test_unsigned_win_and_latest_correction_do_not_inflate_signed_conversion(self):
        self.assertContains(self.client.get(self.report), "暂无寄样")
        lead = dict(channel="展会", segment="批发商", source="模拟", stage="已寄样",
                    next_date=flow.day(1), action="跟进")
        self.step("lead", **lead)
        original = self.parcel("P1", outcome="已转单", feedback="模拟")
        unsigned = self.client.get(self.report)
        self.assertContains(unsigned, "转单 1 次（100.00%）", count=3)
        self.assertContains(unsigned, "已签收包裹转单率 —（暂无签收记录）", count=3)
        self.step("lead", **dict(lead, channel="老客户"))
        self.parcel("P2", signed=flow.day(-5), outcome="未转单", feedback="模拟")
        self.assertContains(self.client.get(self.report), "已签收包裹转单率 0.00%（0/1）", count=3)
        updated = self.parcel("p1", editing=original.pk, carrier="DEMO", signed=flow.day(-8),
                              outcome="已转单", feedback="模拟", postage=12)
        page = self.client.get(self.report)
        totals = dict(page.context["parcel_report"]["totals"])
        self.assertEqual(totals["渠道", "展会"]["signed_rate"], Decimal("100.00"))
        self.assertEqual(totals["渠道", "老客户"]["signed_rate"], Decimal("0.00"))
        total = totals["全部", "全部寄样"]
        self.assertEqual((total["sent"], total["signed"], total["postage"], total["signed_rate"]),
                         (2, 2, 22, Decimal("50.00")))
        self.parcel("P1", editing=updated.pk, signed=flow.day(-8), outcome="已退回", feedback="模拟")
        self.assertContains(self.client.get(self.report), "已签收包裹转单率 0.00%（0/2）", count=2)

    def test_pending_signed_outcomes_are_distinct_from_due_reminders(self):
        self.parcel("P1", signed=flow.day(-5))
        self.parcel("P2", signed=flow.day(), wait_days=30)
        self.parcel("P3", signed=flow.day(-20), outcome="已回访", feedback="等回复")
        self.parcel("P4", signed=flow.day(-6), outcome="已退回", feedback="模拟")
        self.parcel("P5", signed=flow.day(-7), outcome="未转单", feedback="模拟")
        self.parcel("P6", signed=flow.day(-4), outcome="已转单", feedback="模拟")
        self.parcel("P7")
        page = self.client.get(self.report)
        self.assertContains(page, "待回访 1 次", count=3)
        self.assertContains(page, "已签收包裹转单率 16.67%（1/6）", count=3)
        self.assertContains(page, "未登记签收 1 次，签收后结果待确认 3 次", count=3)
        self.step("lead", channel="展会", segment="批发商", source="模拟", stage="拒绝联系")
        stopped = self.client.get(self.report)
        self.assertContains(stopped, "待回访 0 次", count=3)
        self.assertContains(stopped, "签收后结果待确认 3 次", count=3)
        self.assertNotContains(stopped, "已到回访日")

    def test_missing_contract_or_outcome_keeps_signed_records_unresolved_and_private(self):
        row = self.parcel("P1", signed=flow.day(), outcome="已转单", feedback="模拟")
        for owner, number in ((self.owner, "SECOND"), (self.other_owner, "FOREIGN")):
            order = TradeOrder.objects.create(owner=owner, customer=number, number=number,
                                              currency="USD", due=flow.day())
            for tracking, outcome in (("P1", "已转单"), ("P2", None)):
                details = dict(row.details, tracking=tracking)
                if outcome is None:
                    details.pop("outcome")
                TradeStep.objects.create(order=order, kind="parcel", actor=owner, details=details)
        page = self.client.get(self.report)
        self.assertNotContains(page, "FOREIGN")
        totals = dict(page.context["parcel_report"]["totals"])
        total = totals["全部", "全部寄样"]
        self.assertEqual((total["sent"], total["won"], total["signed_rate"]), (3, 1, Decimal("33.33")))
        second = totals["客户", "SECOND"]
        self.assertEqual((second["signed"], second["signed_won"], second["signed_pending"]), (2, 0, 2))

        incomplete = dict(row.details, tracking="P3")
        incomplete.pop("outcome")
        TradeStep.objects.create(order=self.order, kind="parcel", actor=self.owner, details=incomplete)
        current = self.client.get(self.report)
        customer = dict(current.context["parcel_report"]["totals"])["客户", self.order.customer]
        self.assertEqual((customer["signed_won"], customer["signed_pending"], customer["signed_rate"]),
                         (1, 1, Decimal("50.00")))
