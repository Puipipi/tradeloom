"""Today's suggested batches may share resources before forecast windows overlap."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow

day = workflow.day


class TodayCapacityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def report(self, plan, qty):
        self.step("report", plan=plan.pk, day=day(), operator=plan.details["operator"], hours=2,
                  good=qty, bad=0, used=qty if plan.details["sequence"] == 1 else 0, waste=0)

    def test_partial_upstream_today_conflicts_across_orders_until_daily_target_met(self):
        first, = self.prepare_reports()
        second = self.step("plan", item="A", process="包装", sequence=2, station="Desk", operator="Lin",
                           start=day(), rate=20, workers=1, machines=1)
        upstream = self.order
        self.order = TradeOrder.objects.create(owner=self.owner, number="Parallel", customer="Sample",
                                               currency="CNY", due=day(5))
        self.step("design", item="B", name="带", request="样", spec="25mm", color="红", qty=20, per_box=20, sample="B")
        self.step("material", item="B", material="M", category="标准件", spare=0, vendor="厂", name="带",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="样", unit="码", usage=1, unit_price=1)
        self.step("review", decision="核对通过", sample="样", note="确认")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, amount=20, day=day(), bad=0, location="仓", note="清点")
        parallel = self.step("plan", item="B", process="包装", sequence=1, station="desk", operator="LIN",
                             start=day(), rate=20, workers=1, machines=1)
        other = self.step_url("plan")
        self.order = upstream
        url = self.step_url("report")
        self.assertNotContains(self.client.get(url), "Parallel")
        self.report(first, 60)
        page, peer = self.client.get(url), self.client.get(other)
        a = page.context["plans"][str(second.pk)]
        b = peer.context["plans"][str(parallel.pk)]
        self.assertEqual((a.next_count, b.next_count, a.begin, b.finish), (20, 20, day(1), day()))
        for result, name, number in ((page, "Desk", "Parallel"), (page, "Lin", "Parallel"),
                                     (peer, "desk", upstream.number), (peer, "LIN", upstream.number)):
            with self.subTest(resource=name):
                self.assertEqual(result.content.decode().count(f"{name} 与 {number} 今日建议任务重叠"), 1,
                                     result.context["alerts"])
        self.report(second, 20)
        self.assertNotContains(self.client.get(url), "Parallel")
        self.assertNotContains(self.client.get(other), upstream.number)

    def test_same_order_distinguishes_today_from_the_sequential_forecast(self):
        first, = self.prepare_reports()
        second = self.step("plan", item="A", process="包装", sequence=2, station="机", operator="班",
                           start=day(), rate=20, workers=1, machines=1)
        url = self.step_url("plan")
        self.assertNotContains(self.client.get(url), "今日有多道工序建议开工")
        self.report(first, 60)
        page = self.client.get(url)
        a, b = [page.context["plans"][str(step.pk)] for step in (first, second)]
        self.assertEqual((a.next_count, b.next_count, a.finish, b.begin), (40, 20, day(), day(1)))
        self.assertIn("机 今日有多道工序建议开工，请核对人手和设备", page.context["alerts"])
        self.assertContains(page, "班 今日有多道工序建议开工")
        self.report(second, 20)
        self.assertNotContains(self.client.get(url), "今日有多道工序建议开工")
