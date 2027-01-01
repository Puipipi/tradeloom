"""Shipping summary and current freight quote readback on a synthetic order."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as handoff


class FreightReadbackTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(handoff.TradeHandoffTests.setUpTestData.__func__)
    verified_client = handoff.TradeHandoffTests.verified_client
    step_url = handoff.TradeHandoffTests.step_url
    step = handoff.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SHORT", customer="示例",
                                               currency="USD", due=handoff.day(12))

    def carton(self):
        self.step("design", item="T", name="小样", request="测试", spec="小", color="红", qty=1, per_box=1, sample="样")
        return self.step("pack", item="T", first=1, length=2, width=1, height=1, net=".001", gross=".002",
                         marks="测试", confirmed_marks="on")

    def compare(self):
        return self.client.post(self.step_url("pack"), dict(action="compare_loads", revision=self.order.revision,
                                                            csrfmiddlewaretoken=self.csrf))

    def test_shipping_summary_preserves_small_positive_volume(self):
        self.carton()
        self.assertEqual(self.compare().context["load_options"]["volume"], Decimal("0.000002"))
        for tab in ("pack", "ship"):
            self.assertContains(self.client.get(self.step_url(tab)), "1 箱 · 0.000002 m³ · 净重 0.001 kg · 毛重 0.002 kg")

    def test_unreadable_carton_total_is_not_reported_as_zero_or_a_partial_sum(self):
        self.step("design", item="U", name="大样", request="测试", spec="大", color="白", qty=2, per_box=2, sample="样")
        original = self.carton()
        self.step("pack", item="U", first=2, length="21.2", width="10.1", height="15.1", net=1, gross=2,
                  marks="测试", confirmed_marks="on")
        for field, raw in (("cbm", "未填"), ("sum_gross", "NaN"), ("boxes", "无"), ("sum_net", ""),
                           ("boxes", "1.2"), ("sum_net", None), ("cbm", "Infinity"), ("sum_net", ".005")):
            with self.subTest(field=field, raw=raw):
                details = dict(original.details)
                if raw is None:
                    del details[field]
                else:
                    details[field] = raw
                old = self.order.steps.create(kind="pack", details=details, actor=self.owner)
                count = self.order.steps.count()
                for response in (self.compare(), self.client.get(self.step_url("ship"))):
                    self.assertContains(response, "装箱合计待核对")
                    self.assertIsNone(response.context["total"])
                old.refresh_from_db()
                self.assertEqual(old.details, details)
                self.assertEqual(self.order.steps.count(), count)
        self.step("pack", item="T", first=1, length=2, width=1, height=1, net=".001", gross=".002",
                  marks="测试", confirmed_marks="on")
        page = self.client.get(self.step_url("ship"))
        self.assertNotContains(page, "装箱合计待核对")
        self.assertContains(page, "2 箱 · 0.003235212 m³ · 净重 1.001 kg · 毛重 2.002 kg")

    def quote(self, name, amount):
        return self.step("ship", action="freight", forwarder=name, quote_ref="F", quote_until=handoff.day(4),
                         origin_port="甲", destination_port="乙", scope="门到港", box_type="20GP", units=2,
                         sea_currency="CNY", sea_rate=1, sea_cost=amount, fuel_cost=0, truck_cost=0, weigh_cost=0,
                         loading_cost=0, customs_cost=0, insurance_cost=0, other_cost=0, sail_date=handoff.day(1),
                         eta_date=handoff.day(3), route_note="测试")

    def test_latest_unpriced_offer_is_visible_and_repairable_without_reinstating_old_rate(self):
        first = self.quote("甲", 5)
        peer = self.quote("乙", 8)
        for raw in ("待核", "NaN", "Infinity", "-1", None):
            with self.subTest(raw=raw):
                details = dict(first.details, total_cny=raw, result="旧记录")
                if raw is None:
                    del details["total_cny"]
                old = self.order.steps.create(kind="freight", details=details, actor=self.owner)
                page = self.client.get(self.step_url("ship") + f"&freight={old.pk}")
                self.assertContains(page, "金额待核对")
                self.assertContains(page, "不参与比价")
                self.assertContains(page, "保存并比较报价")
                self.assertEqual(page.context["freight_form"].initial["forwarder"], "甲")
                offers = page.context["freight_table"][0]["offers"]
                self.assertEqual([(r["pk"], r["amount"], r.get("gap")) for r in offers],
                                 [(peer.pk, 16, 0), (old.pk, None, None)])
        replacement = self.quote("甲", 0)
        offers = self.client.get(self.step_url("ship")).context["freight_table"][0]["offers"]
        self.assertEqual([(r["pk"], r["amount"], r["gap"]) for r in offers],
                         [(replacement.pk, 0, 0), (peer.pk, 16, 16)])
        old.refresh_from_db()
        self.assertEqual(old.details, details)
        self.assertEqual(state(self.order)["outflow"], 0)
