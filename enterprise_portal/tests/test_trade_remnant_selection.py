from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_remnants import available_lots
from . import test_trade_handoff as workflow


class RemnantSelectionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.count = dict(action="remnant", material="M", tag="Lot-5", bin_name="A3",
                          day=workflow.day(), remaining="6.25", evidence="实点")

    def order_with_material(self, number, unit="米"):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=workflow.day(12))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红",
                  qty=100, per_box=50, sample="样")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟",
                  name="红带", purchase="模拟", tax="含税", arrival=workflow.day(), sequence=1,
                  checks="对样", unit=unit, usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        return self.order

    def source_lot(self, number, unit="米"):
        order = self.order_with_material(number, unit)
        fields = dict(material="M", day=workflow.day(), bad=0, location="仓", note="模拟")
        self.step("stock", movement="到货验收", amount=110, **fields)
        self.step("stock", movement="生产领料", amount=100, **fields)
        plan = self.step("plan", item="A", process="整理", station=number, operator=number,
                         start=workflow.day(), machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=workflow.day(), operator=number,
                  hours=2, good=100, bad=0, used=100, waste=0)
        return order, self.step("stock", **self.count)

    def test_remnant_exact_source_recount_after_transfer_preserves_inventory(self):
        a, lot_a = self.source_lot("Source-A")
        b, lot_b = self.source_lot("Source-B")
        yards, lot_y = self.source_lot("Source-Y", "码")
        target = self.order_with_material("Target")
        choices = dict(available_lots(self.owner, target))
        self.assertEqual(set(choices), {str(lot.pk) for lot in (lot_a, lot_b, lot_y)})
        for order, lot in ((a, lot_a), (b, lot_b), (yards, lot_y)):
            self.assertIn(order.number, choices[str(lot.pk)])
        self.assertFalse(available_lots(self.other_owner, target))
        transfer = dict(action="reuse", material="M", amount="2.25", checked="on",
                        location="新仓", evidence="已核实", source_lot=lot_b.pk)
        self.step("stock", "单位不同", **dict(transfer, source_lot=lot_y.pk))
        received = self.step("stock", **transfer)
        self.assertEqual(received.details["origin"], str(b.pk))
        self.step("stock", "余料有变", **transfer)
        for untouched in (a, yards):
            material = state(untouched)["materials"]["M"]
            self.assertEqual((material.reserved, material.available, material.sent), (Decimal("6.25"), 10, 0))

        self.order = b
        b.refresh_from_db()
        sent = state(b)["remnants"]["M", "lot-5"]
        self.assertEqual(received.details["source_step"], sent.pk)
        self.step("stock", "重新盘点", **dict(self.count, recount=lot_b.pk))
        self.step("stock", "最多可登记 7.75", **dict(self.count, remaining=8, recount=sent.pk))
        adjusted = self.step("stock", **dict(self.count, tag="lot-5", remaining=5, recount=sent.pk, bin_name="B7"))
        source = state(b)["materials"]["M"]
        self.assertEqual((source.received, source.sent, source.available, source.reserved, source.free),
                         (110, Decimal("2.25"), Decimal("7.75"), 5, Decimal("2.75")))
        self.assertEqual(b.steps.filter(kind="stock").count(), 2)
        self.assertEqual(lot_b.details["remaining"], "6.25")
        self.assertIn("B7", dict(available_lots(self.owner, target))[str(adjusted.pk)])
        self.step("stock", **dict(self.count, remaining=0, recount=adjusted.pk))
        self.assertEqual(state(b)["materials"]["M"].free, Decimal("7.75"))
        self.assertEqual(set(dict(available_lots(self.owner, target))), {str(lot_a.pk), str(lot_y.pk)})
        final = state(target)["materials"]["M"]
        self.assertEqual((final.received, final.carried, final.shortage), (0, Decimal("2.25"), Decimal("97.75")))
