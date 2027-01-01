"""Owner scorecard reads across actual order revisions and partial receipts."""
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_scorecard import History, collect_order, performance
from . import test_trade_handoff as flow


class InitialInspectionTests(SimpleTestCase):
    def test_only_accepted_first_receipts_with_no_defects_are_clean(self):
        common = dict(material="R", movement="到货验收", day="2026-12-02", amount="10", bad="0")
        rows = [
            ("design", dict(item="A", qty="100")),
            ("material", dict(material="R", item="A", vendor="Mill", usage="1", spare="0", arrival="2026-12-02")),
            ("review", dict(decision="核对通过")),
        ]
        history = {"Mill": History()}
        receipts = [
            dict(lot="a"), dict(lot="A", inspection="复检通过"),
            dict(lot="b", inspection="待复检"), dict(lot="c", inspection="记录不全"),
            dict(lot="d", inspection="验收通过"), dict(lot="e", inspection="验收通过", bad="1"),
            {}, dict(lot="f", inspection="已退回"),
        ]
        rows.extend(("stock", {**common, **data}) for data in receipts)
        collect_order(history, rows, "2026-12-03")
        self.assertEqual((history["Mill"].clean, history["Mill"].inspected), (2, 7))


class RelaySupplierHistory(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.pricing = flow.TradeHandoffTests.pricing_case(self)
        self.target = TradeOrder.objects.create(owner=self.owner, number="Compare", customer="模拟",
                                                due=flow.day(10), currency="CNY")
        self.quote = dict(item="A", vendor="Mill", position="备选", reference="模拟", price=2, unit="码",
                          tax="含税含运", moq=200, need=200, lead=2, quality="稳定", priority="价格",
                          sample_status="passed", delivery_status="possible", capability="模拟试样")
        self.review = dict(decision="核对通过", sample="样", note="仅供内部核对")

    def material(self, code, offset, vendor="Mill"):
        self.step("material", item="A", material=code, category="标准件", spare=0, vendor=vendor,
                  name="带", purchase="P", tax="含税", arrival=flow.day(offset), sequence=1,
                  checks="对样", unit="码", usage=1, unit_price=2)

    def receive(self, code, offset, amount, bad=0):
        self.step("stock", material=code, movement="到货验收", day=flow.day(offset),
                  amount=amount, bad=bad, location="仓", note="仅存历史单据")

    def stats(self):
        with self.assertNumQueries(1):
            return performance(self.target, ["Mill", "Mill", "MILL", "No history"])

    def test_relay_unconfirmed_critical_order_is_not_a_late_delivery(self):
        self.step("design", item="A", name="花带", request="改款", spec="定位印", color="红", qty=100,
                  per_box=50, sample="样", critical_process="双面定位印")
        self.material("M", -1)
        quoted = self.step("offer", **self.quote)
        self.step("cost", source="供应商实报", offer=quoted.pk, **self.pricing)
        self.step("review", **self.review)
        self.assertTrue(state(self.order)["approved"])
        self.assertEqual(self.stats()["Mill"].due, 1)
        self.step("offer", **dict(self.quote, sample_status="failed"))
        self.assertFalse(state(self.order)["approved"])
        self.assertIsNone(self.stats()["Mill"].delivery)
        replacement = self.step("offer", **self.quote)
        self.step("cost", source="供应商实报", offer=replacement.pk, **self.pricing)
        self.assertFalse(state(self.order)["approved"])
        self.assertEqual(self.stats()["Mill"].due, 0)
        self.step("review", **self.review)
        self.receive("M", -1, 40)
        self.step("offer", **dict(self.quote, delivery_status="impossible"))
        self.assertTrue(state(self.order)["approved"])
        self.assertEqual(self.stats()["Mill"].delivery, 0)

    def test_relay_partial_receipts_deadline_exact_names_and_owner(self):
        for code, offset in (("short", -1), ("split", -1), ("late", -1), ("today", 0), ("future", 1)):
            self.material(code, offset)
        self.material("different", 1, vendor="MILL")
        self.step("review", **self.review)
        self.receive("short", -1, 100, bad=1)
        self.receive("split", -2, 25)
        self.receive("split", -1, 75)
        self.receive("late", -1, 99)
        self.receive("late", 0, 1)
        self.receive("today", 0, 99)
        self.receive("different", 0, 100)
        stats = self.stats()
        self.assertEqual(len(stats), 3)
        a = stats["Mill"]
        self.assertEqual((a.on_time, a.due, a.pending, a.clean, a.inspected), (1, 3, 2, 5, 6))
        self.assertEqual(stats["MILL"].delivery, 100)
        self.assertIsNone(stats["No history"].quality)
        other = TradeOrder.objects.create(owner=self.other_owner, number="Compare", customer="模拟",
                                          due=flow.day(10), currency="CNY")
        self.assertIsNone(performance(other, ["Mill"])["Mill"].delivery)
        self.order = self.target
        self.step("design", item="A", name="花带", request="模拟", spec="卷带", color="蓝",
                  qty=50, per_box=50, sample="样")
        first = self.step("offer", **self.quote)
        self.step("offer", **dict(self.quote, sample_status=""))
        reply = self.client.post(self.step_url("offer") + "&performance=1", dict(
            action="compare_suppliers", basis=first.pk, price_weight=1, quality_weight=0,
            delivery_weight=0, design_weight=0, response_weight=0, csrfmiddlewaretoken=self.csrf,
            revision=self.order.revision))
        self.assertContains(reply, "1 / 3 · 33.3%")
        self.assertContains(reply, "请核实样品与交期")
        self.assertContains(reply, "同厂同一需求已有更新")
        self.assertFalse(reply.context["ranked"]["results"])
        self.assertNotContains(reply, "仅供内部核对")
        self.assertNotContains(reply, "仅存历史单据")
