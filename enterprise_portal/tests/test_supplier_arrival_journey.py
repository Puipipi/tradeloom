"""Synthetic supplier receipt and quality history checks."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_supplier_quality_history as quality
from . import test_trade_handoff as flow


class SupplierArrivalJourneyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quality.SupplierQualityTests.setUpTestData.__func__)
    verified_client = quality.SupplierQualityTests.verified_client
    step = quality.SupplierQualityTests.step
    step_url = quality.SupplierQualityTests.step_url
    receive = quality.SupplierQualityTests.receive
    add_order = quality.SupplierQualityTests.add_order
    row = staticmethod(quality.SupplierQualityTests.row)

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.vendor = "Synthetic vendor"
        card = TradeContact.objects.create(owner=self.owner, kind="suppliers", label=self.vendor,
                                          specialty="Ribbon", status="合作中", source="Fixture")
        self.url = self.ops + f"?directory=suppliers&quality_history={card.pk}"
        flow.TradeHandoffTests.pricing_case(self)

    def batches(self, order):
        count = TradeStep.objects.count()
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(TradeStep.objects.count(), count)
        entry, = [e for e in page.context["history"] if e["order"].pk == order.pk]
        return page, entry["batches"]

    def test_held_lot_then_recheck_preserves_both_events_and_one_credit(self):
        self.receive()
        before, held = self.batches(self.order)
        self.assertEqual(state(self.order)["materials"]["M"].received, 0)
        passed = self.step("stock", **dict(self.lot, day=flow.day(), lot="mix-1", failed=0, note="Passed recheck"))
        self.step("stock", "不能重复验收", **self.lot)
        page, batches = self.batches(self.order)
        batch, = batches
        self.assertEqual([event.pk for event in batch["events"]], [self.receipt.pk, passed.pk])
        self.assertEqual(batch["material"].pk, self.material.pk)
        line = state(self.order)["materials"]["M"]
        self.assertEqual((line.received, line.available), (100, 100))
        self.observed = dict(raw_event_amounts=[int(Decimal(e.details["amount"])) for e in batch["events"]],
                             stock=int(line.received), first_late=batch["late"],
                             summary="本批合格入库" in page.content.decode())
        self.assertTrue(self.observed["summary"], "missing reinspection credit")
        self.assertEqual(held[0]["credit"]["amount"], 0)
        self.assertContains(before, "本批合格入库 0 码")
        self.assertEqual(batch["credit"], dict(amount=Decimal("100"), event=passed, late=3))
        self.assertContains(page, "本批合格入库 100 码", count=1)
        self.assertContains(page, f"入库依据 #{passed.pk}")
        self.assertContains(page, "合格入库晚 3 天")
        self.assertContains(page, "首次收货晚 2 天")
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)

    def test_repeated_tagged_legacy_events_never_double_material_credit(self):
        self.receive()
        passed = self.step("stock", **dict(self.lot, day=flow.day(), lot="mix-1", failed=0, bad=2))
        duplicate = self.row(self.order, "stock", **dict(passed.details, lot="MIX-1", note="Legacy repeat"))
        page, batches = self.batches(self.order)
        batch, = batches
        self.assertEqual(len(batch["events"]), 3)
        self.assertEqual(state(self.order)["materials"]["M"].received, Decimal("98"))
        self.assertContains(page, f"#{duplicate.pk} 到货验收")
        self.observed = dict(events=3, stock=98, credit_present="credit" in batch)
        self.assertTrue(self.observed["credit_present"], "missing unique receipt basis")
        self.assertEqual((batch["credit"]["amount"], batch["credit"]["event"].pk), (98, passed.pk))
        self.assertContains(page, "本批合格入库 98 码", count=1)
        self.assertNotContains(page, f"入库依据 #{duplicate.pk}")

    def test_whole_return_and_untagged_or_unreadable_history_stay_distinct(self):
        self.receive()
        self.step("stock", material="M", movement="整批退回", amount=100, bad=0, lot="mix-1",
                  day=flow.day(), location="库", note="Fixture return")
        other = self.add_order("UNTAGGED")
        self.row(other, "material", item="A", material="M", purchase="PO-UNTAGGED", vendor=self.vendor, unit="米")
        for amount in ("1.25", "1.25", "unknown"):
            self.row(other, "stock", material="M", movement="到货验收", amount=amount, bad="0",
                     accepted_vendor=self.vendor, accepted_purchase="PO-UNTAGGED", day=flow.day().isoformat())
        page, batches = self.batches(other)
        self.assertEqual(len(batches), 3)
        self.assertEqual(state(self.order)["materials"]["M"].received, 0)
        self.observed = dict(separate=len(batches), unverified="本批入库数量待核对" in page.content.decode())
        self.assertTrue(self.observed["unverified"], "missing unreadable quantity warning")
        self.assertContains(page, "本批合格入库 1.25 米", count=2)
        self.assertContains(page, "本批合格入库 0 码", count=1)
        self.assertIsNone(batches[-1]["credit"])
        self.assertNotContains(page, "处理记录 #")
