"""Conditions on the shipment page must follow the recorded voyage."""
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class ShipmentReadbackTests(EmailVerifiedTestCase):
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
        self.plan, = self.prepare_reports()
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        self.step("ship", stage="已订舱", day=flow.day(-1), ref="SIM", note="模拟订舱")
        self.notice = dict(action="transit", expected=flow.day(3), route="按原计划",
                           insurance="待确认", tracking_source="模拟船期")

    def instructions(self):
        page = self.client.get(self.step_url("ship"))
        self.assertEqual(page.status_code, 200)
        return page.content.decode().split('<section id="transit">', 1)[1].split("<form", 1)[0]

    def test_booking_distinguishes_missing_premium_from_confirmed_zero(self):
        booked = self.instructions()
        self.step("ship", "实际到港需先登记出运", **self.notice, arrived=flow.day())
        self.step("ship", "未取得保单请将保费留空", **self.notice, premium="0")
        empty = self.step("ship", **self.notice, premium="")
        self.assertIsNone(empty.details["premium"])
        self.assertNotContains(self.client.get(self.step_url("ship")), "保费 0 元")
        self.step("ship", **dict(self.notice, insurance="已取得保单", insurer="模拟", policy_ref="SIM-P", premium="0"))
        self.assertContains(self.client.get(self.step_url("ship")), "保费 0 元")
        self.assertEqual(self.order.steps.filter(kind="transit").count(), 2)
        self.assertIn("只有选择“已取得保单”后才可填写确认保费，其他情况请留空，不要填 0", booked)
        self.assertIn("登记出运前，请将实际到港日留空", booked)
        self.assertNotIn("更新时不能留空", booked)

    def test_arrival_guidance_changes_on_departure_and_survives_rejected_clear(self):
        self.step("report", plan=self.plan.pk, day=flow.day(), operator="班", hours=1,
                  good=100, bad=0, waste=0, used=100)
        self.step("quality", item="A", day=flow.day(), checked=2, defects=0, decision="通过", note="模拟")
        self.step("pack", item="A", first=1, length=40, width=30, height=20,
                  net=3, gross=4, marks="模拟", confirmed_marks="on")
        for stage in ("已报关", "已出运"):
            self.step("ship", stage=stage, day=flow.day(), ref=stage, note="模拟")
        departed = self.instructions()
        self.step("ship", **self.notice, arrived="")
        self.step("ship", **self.notice, arrived=flow.day())
        arrived = self.instructions()
        self.step("ship", stage="已交提单副本", day=flow.day(), ref="SIM-C", note="模拟")
        self.step("ship", "已登记到港，更新保险时请保留实际到港日期", **self.notice, arrived="")
        self.assertEqual(self.order.steps.filter(kind="transit").count(), 2)
        for instructions in (arrived, self.instructions()):
            self.assertIn(f"已登记实际到港日 {flow.day()}，更新时不能留空", instructions)
            self.assertNotIn("实际到港日可暂留空", instructions)
            self.assertNotIn("登记出运前", instructions)
        self.assertIn("实际到港日可暂留空", departed)
        self.assertNotIn("登记出运前", departed)
