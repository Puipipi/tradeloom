"""Synthetic reverse quotation and replay at adjacent representable supplier prices."""
from decimal import Decimal as D

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteRevision, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_roll_cost as forward
from . import test_trade_handoff as flow


class ReverseRollTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(forward.RollCostTests.setUpTestData.__func__)
    verified_client = forward.RollCostTests.verified_client
    step = forward.RollCostTests.step
    step_url = forward.RollCostTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Synthetic-roll", customer="Synthetic",
                                               currency="USD", due=flow.day(10))
        self.step("design", item="A", name="蓝缎带", request="合成", spec="卷", color="蓝", qty=100, per_box=60, sample="样")
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=20, factor=100, actual="0.32")
        self.offer = dict(item="A", vendor="合成", position="备选", reference="样本", unit="码",
                          price="0.40", tax="含税含运", moq=100, need=1030, extra=0, lead=2,
                          quality="稳定", priority="价格")
        self.cost = dict(item="A", usage=10, loss=3, disc_count=2, disc="0.30", tube="0.12", bag="0.03",
                         carton=9, other=0, basis="ROSIE synthetic only", roll_basis="declared",
                         roll_labor="measured", box_cbm="0.06", month_rent=2200, margin=15, exchange="6.5",
                         fob_total=4700, fob_forwarder=2500, fob_truck=850, fob_weigh=27, fob_customs=500,
                         fob_load=400, fob_bank=400)
        self.fields = dict(self.cost, source="反推估价", offer="", reverse_unit="码", reverse_extra=0,
                           roll_reverse="whole", target="0.988699")
        self.url = self.step_url("cost")

    def verify(self, row, fields, offer, target, expected=None):
        d = row.details
        self.assertLessEqual(D(d["checked_quote"]), D(target))
        self.assertGreater(D(d["next_quote"]), D(target))
        if expected:
            self.assertEqual(d["max_price"], expected)
        for n, key in enumerate(("checked_quote", "next_quote")):
            quote = self.step("offer", **dict(offer, price=str(D(d["max_price"]) + D(".000001")*n)))
            actual = self.step("cost", source="供应商实报", offer=quote.pk, **fields)
            self.assertIn(d[key] + " USD", actual.details["result"])

    def test_visible_fields_and_whole_roll_boundary(self):
        self.assertContains(self.client.get(self.url), "roll=reverse")
        form_url = self.url + "&roll=reverse"
        page = self.client.get(form_url)
        for key in ("roll_reverse", "target", "old", "reverse_unit", "reverse_extra"):
            self.assertContains(page, f'name="{key}"', count=1)
        post = dict(self.fields, csrfmiddlewaretoken=self.csrf, revision=self.order.revision)
        self.assertEqual(self.client.post(form_url, post).status_code, 302)
        self.order.refresh_from_db()
        row = self.order.steps.last()
        self.assertContains(self.client.post(form_url, post), "本单已更新")
        self.assertContains(self.client.get(self.url), "0.400033 元/码")
        self.assertContains(self.client.get(self.url), "高一档正向复核")
        copy = self.client.get(self.url + f"&copy={row.pk}").context["form"]
        self.assertEqual(copy["roll_reverse"].value(), "whole")
        self.assertEqual(copy["target"].value(), "0.988699")
        self.assertFalse(state(self.order)["firm_costs"])
        self.step("draft", "反推估价不能生成", cost=row.pk, valid=flow.day(3), confirm="on")
        self.assertFalse(BusinessQuoteRevision.objects.exists())
        self.assertFalse(self.order.steps.filter(kind="offer").exists())
        self.verify(row, self.cost, self.offer, "0.988699", "0.400033")

    def test_history_eight_place_rounding(self):
        fields = dict(self.fields, roll_reverse="history", target="", old="1.0209", margin="15.6123")
        row = self.step("cost", **fields)
        self.assertIn("历史整卷成交价", row.details["result"])
        self.assertIn("ROSIE synthetic only", row.details["basis"])
        self.assertEqual(row.details["next_quote"], "1.0210")
        self.verify(row, dict(self.cost, margin="15.6123"), self.offer, "1.0209", "0.413414")

    def test_packed_raw_quotation_process_fees_and_actual_rates(self):
        offer = dict(self.offer, unit="yd", tax="不含税不含运", charge_tax=20, inbound=10, extra=5,
                     billing_pack=100, price=2)
        raw = self.step("offer", **offer)
        cost = dict(self.cost, roll_basis="lines", roll_labor="actual", fee_name_1="定位印",
                    fee_basis_1="每采购单位", fee_price_1="0.03")
        fields = dict(cost, source="反推估价", offer=raw.pk, roll_reverse="whole", target="1.20")
        self.step("cost", "另列税运费共 30 元", **fields)
        row = self.step("cost", arrival_costs="include", **fields)
        self.assertIn("现有原料报价超出上限", row.details["result"])
        self.assertIn("计费 1100", row.details["roll_trace"]["含损耗与计费"])
        self.assertEqual(row.details["breakdown"]["工序人工"], "0.32")
        self.assertEqual(row.details["breakdown"]["工艺加价"], "0.309")
        self.assertEqual(row.details["breakdown"]["出口杂费"], "0.194875")
        self.verify(row, dict(cost, arrival_costs="include"), offer, "1.20")

    def test_deny_ambiguous_missing_or_invalid_and_unaffordable(self):
        for edits in (dict(roll_reverse="history"), dict(roll_reverse="unknown"), dict(old=1),
                      dict(target=""), dict(reverse_extra=""), dict(reverse_unit="kg"),
                      dict(source="供应商实报"), dict(roll_reverse=["whole","history"]), dict(freight=1)):
            r = self.client.post(self.url, dict(self.fields, revision=self.order.revision,
                                                csrfmiddlewaretoken=self.csrf, **edits))
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.context["form"].errors or r.context.get("warning"))
        self.assertFalse(self.order.steps.filter(kind="cost").exists())
        low = self.step("cost", **dict(self.fields, target=".01"))
        self.assertNotIn("max_price", low.details)
        self.assertIn("不足", low.details["result"])
        exw = self.step("cost", **dict(self.fields, roll_basis="exw"))
        self.assertEqual(exw.details["breakdown"]["出口杂费"], "0")
        self.verify(exw, dict(self.cost, roll_basis="exw"), self.offer, self.fields["target"])

    def test_manual_reverse_keeps_both_forward_roundings_and_sub_tick_denial(self):
        cost = flow.TradeHandoffTests.pricing_case(self)
        for amount, margin, extra, expected in (("2.000001","20","10","5.000000"),
                                                ("1.0001","15.001","0.000099","2.425261")):
            fields = dict(cost, margin=margin)
            row = self.step("cost", **fields, source="反推估价", reverse_unit="码", reverse_extra=extra, target=amount)
            self.verify(row, fields, dict(self.offer, need=200, extra=extra), amount, expected)
        low = self.step("cost", **cost, source="反推估价", reverse_unit="码", reverse_extra="449.999999", target=1)
        self.assertEqual(D(low.details["material_budget"]), D(".000001"))
        self.assertNotIn("max_price", low.details)
        self.assertIn("不足", low.details["result"])
