from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_readiness import production_queue


class ReadinessStockTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.queue_url = self.ops + "?report=readiness"

    def prepare(self, number, qty=100, usage="1", spare=0):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=workflow.day(8))
        self.step("design", item="A", name="织带", request="模拟", spec="卷带", color="红", qty=qty,
                  per_box=1, sample="样品")
        self.step("contract", contract=number, amount="30", deposit=0, balance_date=workflow.day(10), terms="模拟")
        self.line = dict(item="A", material="M", category="标准件", spare=spare, spare_pricing="free",
                         vendor="模拟厂", name="带", purchase="P", tax="含税", arrival=workflow.day(),
                         sequence=1, checks="对样", unit="米", unit_price="1", usage=usage)
        self.step("material", **self.line)
        self.step("review", decision="核对通过", sample="样", note="模拟核对")
        return self.order

    def receive(self, amount, lot=None, failed=0, bad=0):
        fields = dict(material="M", movement="到货验收", day=workflow.day(), amount=amount,
                      bad=bad, location="仓", note="模拟")
        if lot:
            fields.update(lot=lot, lot_units=10, draw_pct=10, drawn=1, failed=failed, allowed_bad=0,
                          inspection_rule="模拟")
        self.step("stock", **fields)

    def rows(self):
        before = list(TradeOrder.objects.values_list("pk", "revision"))
        steps = TradeStep.objects.count()
        result = production_queue(self.owner, workflow.day())
        self.assertEqual(steps, TradeStep.objects.count())
        self.assertEqual(before, list(TradeOrder.objects.values_list("pk", "revision")))
        return {row["pk"]: row for row in result["rows"]}

    def test_queue_fractional_spare_shortage_never_displays_zero(self):
        current = self.prepare("FRACTION", qty=3, usage="0.100001", spare=10)
        self.receive("0.330003")
        incomplete = self.rows()[current.pk]
        self.assertEqual(incomplete["ready"], [])
        self.assertTrue(incomplete["urgent"])
        self.assertIn("缺 0.0000003 米", incomplete["missing"][0])
        page = self.client.get(self.queue_url)
        self.assertContains(page, "缺 0.0000003 米")
        self.assertNotContains(page, "缺 0 米")
        detail = self.client.get(self.step_url("material"))
        self.assertContains(detail, "到货不足，缺 0.0000003 米")
        self.assertContains(detail, "应到 0.3300033 米")
        self.assertContains(detail, "<em>0.0000003</em>")
        self.receive("0.000001")
        self.assertEqual(self.rows()[current.pk]["ready"], ["A"])

    def test_queue_same_identifiers_partial_held_returned_and_accepted_lots_are_order_local(self):
        first = self.prepare("FIRST", spare=5)
        self.receive(100, "same", bad=2)
        self.receive(7, "hold", failed=1)
        second = self.prepare("SECOND")
        self.receive(100, "same")
        data = self.rows()
        self.assertEqual(data[second.pk]["ready"], ["A"])
        self.assertIn("缺 7 米", data[first.pk]["missing"][0])
        self.assertEqual(production_queue(self.other_owner, workflow.day())["rows"], [])
        self.order = first
        self.step("stock", material="M", movement="整批退回", day=workflow.day(), amount=7, bad=0,
                  location="仓", note="模拟", lot="hold")
        self.assertIn("缺 7 米", self.rows()[first.pk]["missing"][0])
        self.receive(7, "replacement")
        self.assertEqual(self.rows()[first.pk]["ready"], ["A"])
        self.step("stock", material="M", movement="生产领料", day=workflow.day(), amount=100, bad=0,
                  location="生产", note="模拟")
        self.assertEqual(self.rows()[first.pk]["ready"], ["A"])

    def test_queue_revised_material_invalidates_review_and_uses_revised_amount(self):
        current = self.prepare("EDIT")
        self.step("material", **dict(self.line, usage="1.25", arrival=workflow.day(1)))
        line = self.rows()[current.pk]
        self.assertFalse(line["approved"])
        self.assertEqual(line["tab"], "review")
        self.assertIn("缺 125 米", line["missing"][0])
        self.assertFalse(line["urgent"])
        self.step("review", decision="核对通过", sample="样", note="新数量已核对")
        self.receive(100)
        line = self.rows()[current.pk]
        self.assertEqual(line["tab"], "stock")
        self.assertIn("缺 25 米", line["missing"][0])
        self.assertFalse(self.order.steps.filter(kind="plan").exists())
