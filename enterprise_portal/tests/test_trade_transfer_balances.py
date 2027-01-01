from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_floor import handovers
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as workflow


class TransferBalanceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def finished(self, number):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, currency="CNY",
                                               customer="模拟", due=workflow.day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟厂", name="红带",
                  purchase="P", tax="含税", arrival=workflow.day(), sequence=1, checks="对样", unit="码",
                  usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="模拟")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=workflow.day(), amount=100,
                      bad=0, location="仓", note="模拟")
        line = self.step("plan", item="A", process="卷带", station="机", operator="班", start=workflow.day(),
                         machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=line.pk, good=100, bad=0, used=100, waste=0, hours=1, operator="班", day=workflow.day())
        return self.order, str(line.pk)

    def post(self, order, fields, *, stale=None, reject=False):
        url = self.ops + f"?order={order.pk}&tab=report&floor=1"
        previous = order.revision
        payload = dict(fields, csrfmiddlewaretoken=self.csrf, revision=previous if stale is None else stale)
        reply = self.client.post(url, payload)
        order.refresh_from_db()
        self.assertEqual(order.revision, previous if reject else previous + 1)
        self.assertEqual(reply.status_code, 200 if reject else 302)
        return reply if reject else order.steps.last()

    def move(self, key, number, tag="Lot 01"):
        return dict(action="floor_move", plan=key, units=number, tag=tag, zone="待检区", slot="架1", sender="组1")

    def receipt(self, event, units, decision="接收"):
        return dict(action="floor_receipt", movement=event.pk, decision=decision,
                    checked=units, receiver="组2", placement="架2")

    def check(self, order, key, left, pending):
        snapshot = state(order)
        options, active, _ = handovers(snapshot)
        self.assertEqual(options[key]["left"], left)
        self.assertEqual(set(active), {str(r.pk) for r in pending})
        self.assertEqual(snapshot["plans"][key].done, 100)
        self.assertEqual((snapshot["materials"]["M"].received, snapshot["materials"]["M"].issued), (100, 100))

    def test_transfer_balance_two_orders_return_and_delayed_reply(self):
        a, line_a = self.finished("QA-A")
        b, line_b = self.finished("QA-B")
        xa = self.post(a, self.move(line_a, 40))
        xb = self.post(b, self.move(line_b, 40))
        old = a.revision
        ya = self.post(a, self.move(line_a, 60, "Lot 02"))
        self.post(b, self.receipt(xa, 40), reject=True)
        self.post(b, self.move(line_a, 10, "Lot 03"), reject=True)
        self.assertContains(self.post(a, self.receipt(xa, 40), stale=old, reject=True), "本单已更新")
        self.check(a, line_a, 0, [xa, ya])
        self.post(a, self.receipt(xa, 39, "退回"))
        self.check(a, line_a, 40, [ya])
        self.post(a, self.receipt(ya, 60))
        za = self.post(a, self.move(line_a, 40))
        self.post(a, self.receipt(xa, 40), reject=True)
        self.check(a, line_a, 0, [za])
        self.post(a, self.receipt(za, 40))
        self.check(a, line_a, 0, [])
        self.check(b, line_b, 60, [xb])
        self.assertEqual(a.steps.filter(kind="floor_move").count(), 3)
        self.assertEqual(a.steps.filter(kind="floor_receipt").count(), 3)

    def test_transfer_balance_incomplete_receipt_cannot_return_units(self):
        order, key = self.finished("QA-C")
        moved = self.post(order, self.move(key, 60))
        old = order.steps.create(actor=self.owner, kind="floor_receipt",
                                 details=dict(movement=str(moved.pk), decision="待核对", checked=59))
        self.check(order, key, 40, [moved])
        self.post(order, self.move(key, 41, "Lot 02"), reject=True)
        self.post(order, self.receipt(moved, 60))
        self.check(order, key, 40, [])
        old.refresh_from_db()
        self.assertEqual(old.details["decision"], "待核对")
