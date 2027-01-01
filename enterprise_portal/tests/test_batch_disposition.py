from decimal import Decimal
from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_inspection import accepted_quantity
from enterprise_portal.trade_logic import state


class BatchDispositionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Inspection", customer="模拟",
                                               currency="CNY", due=workflow.day(7))
        self.step("design", item="A", name="带", request="模拟", spec="卷带", color="红", qty=100,
                  per_box=50, sample="样")
        for i, code in enumerate(("M", "N"), 1):
            self.step("material", item="A", material=code, category="标准件", spare=0, vendor="模拟厂",
                      name=code, purchase="P", tax="含税", arrival=workflow.day(), sequence=i,
                      checks="对样", unit="米", unit_price=1, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.lot = dict(material="M", movement="到货验收", day=workflow.day(), amount="60.25", bad=0,
                        location="仓", note="模拟", lot="Lot-07", lot_units=41, draw_pct="2.5", drawn=2,
                        failed=1, allowed_bad=0, inspection_rule="模拟约定")

    def test_batch_partial_and_repeat_forms_never_duplicate_accepted_units(self):
        self.step("stock", "至少抽 2 个", **dict(self.lot, drawn=1))
        self.step("stock", "请补齐", **dict(self.lot, failed=""))
        self.step("stock", "实际不合格数量", **dict(self.lot, allowed_bad=1))
        revision = self.order.revision
        self.step("stock", **self.lot)
        stale = self.client.post(self.step_url("stock"), dict(self.lot, revision=revision, csrfmiddlewaretoken=self.csrf))
        self.assertNotEqual(stale.status_code, 302)
        self.assertEqual(self.order.steps.filter(kind="stock").count(), 1)
        self.step("stock", **dict(self.lot, material="N", allowed_bad=1, bad="0.25"))
        snapshot = state(self.order)
        self.assertEqual(snapshot["materials"]["M"].received, 0)
        self.assertEqual(snapshot["materials"]["N"].received, 60)
        self.step("stock", "保持原实点", **dict(self.lot, amount=30))
        self.step("stock", **dict(self.lot, lot="lot-07", failed=0))
        self.step("stock", "不能重复验收", **dict(self.lot, lot="LOT-07", failed=0))
        self.assertEqual(state(self.order)["materials"]["M"].received, Decimal("60.25"))

    def test_batch_returned_lot_cannot_be_counted_as_accepted(self):
        self.step("stock", **self.lot)
        returned = {key: self.lot[key] for key in ("material", "day", "amount", "bad", "lot", "location", "note")}
        event = self.step("stock", movement="整批退回", **returned)
        self.assertEqual(state(self.order)["materials"]["M"].received, 0)
        self.assertEqual(accepted_quantity(event.details), 0)

    def test_batch_missing_decision_is_not_a_pass_and_does_not_break_readback(self):
        # Legacy quantity-only receipts remain valid. A tagged batch needs a recorded decision.
        self.assertEqual(accepted_quantity(dict(amount="8", bad="2")), 6)
        self.assertEqual(accepted_quantity(dict(amount="8", bad="2", drawn=None, lot="")), 6)
        self.assertEqual(accepted_quantity(dict(amount="8", bad="2", drawn=2, failed=1, allowed_bad=0)), 0)
        raw = dict(self.lot, day=str(self.lot["day"]))
        original = TradeStep.objects.create(order=self.order, actor=self.owner, kind="stock", details=raw)
        page = self.client.get(self.step_url("stock"))
        self.assertContains(page, "整批待复检")
        self.assertEqual(state(self.order)["materials"]["M"].received, 0)
        self.assertEqual(accepted_quantity(dict(raw, inspection="待确认")), 0)
        self.step("stock", **dict(self.lot, failed=0))
        self.assertEqual(state(self.order)["materials"]["M"].received, Decimal("60.25"))
        original.refresh_from_db()
        self.assertNotIn("inspection", original.details)

    def test_batch_incomplete_prior_basis_cannot_be_replaced_or_linked_by_another_owner(self):
        raw = dict(self.lot, day=str(self.lot["day"]), inspection="待复检")
        del raw["draw_pct"]
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="stock", details=raw)
        other, token = self.verified_client(self.other_owner)
        page = other.get(self.step_url("stock"))
        self.assertIn(page.status_code, (403, 404))
        self.assertNotContains(page, "Lot-07", status_code=page.status_code)
        denied = other.post(self.step_url("stock"), dict(self.lot, revision=self.order.revision, csrfmiddlewaretoken=token))
        self.assertIn(denied.status_code, (403, 404))
        self.step("stock", "原批抽检依据", **dict(self.lot, failed=0))
        self.assertEqual(state(self.order)["materials"]["M"].received, 0)
