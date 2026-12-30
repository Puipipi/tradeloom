"""Synthetic owner requests. No price or exchange rate is obtained externally."""
from copy import deepcopy
from decimal import Decimal as D, ROUND_CEILING

from django.core.exceptions import ValidationError
from django.urls import reverse

from enterprise_portal.models import BusinessQuoteRevision, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_price_trial import checked_cost_basis

from . import test_trade_handoff as flow


class RollCostTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="roll-price", customer="Synthetic",
                                               currency="USD", due=flow.day(10))
        self.step("design", item="A", name="蓝缎带", request="合成", spec="卷", color="蓝", qty=100, per_box=60, sample="样")
        self.time = self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=20, factor=100, actual="0.32")
        self.offer_fields = dict(item="A", vendor="合成", position="备选", reference="样本", unit="码",
                                 price="0.40", tax="含税含运", moq=100, need=1030, extra=0, lead=2,
                                 quality="稳定", priority="价格")
        self.offer = self.step("offer", **self.offer_fields)
        self.data = dict(item="A", source="供应商实报", offer=self.offer.pk, usage=10, loss=3, disc_count=2,
                         disc="0.30", tube="0.12", bag="0.03", carton=9, other=0, basis="合成",
                         roll_basis="declared", roll_labor="measured", box_cbm="0.06", month_rent=2200,
                         margin=15, exchange="6.5", fob_total=4700, fob_forwarder=2500, fob_truck=850,
                         fob_weigh=27, fob_customs=500, fob_load=400, fob_bank=400)
        self.url = self.step_url("cost")

    def price(self, **edits):
        return self.step("cost", **dict(self.data, **edits))

    def trial(self, change):
        return self.client.post(self.url, dict(action="price_trial", price_basis="suggested", material_change=0,
            delivery_change=change, csrfmiddlewaretoken=self.csrf)).context["price_trial"]["lines"][0]

    def test_rendered_choice_saved_reopen_and_draft(self):
        entry = self.client.get(self.url)
        self.assertContains(entry, "roll=1")
        self.assertNotIn("roll_basis", entry.context["form"].fields)
        roll = self.client.get(self.url + "&roll=1")
        for text in ("差 23 元", "整柜卷数", "单柜银行扣款", "每卷圆片数"):
            self.assertContains(roll, text)
        form = roll.context["form"]
        for k in ("disc_count", "disc", "tube", "bag", "margin", "loss", "month_rent", "fob_total", "fob_bank"):
            self.assertEqual(D(str(form[k].value())), D(self.data[k]))
        self.assertFalse(form["roll_basis"].value())
        self.assertNotIn("freight", form.fields)
        self.assertNotIn("customs", form.fields)
        entered = dict(self.data, csrfmiddlewaretoken=self.csrf, revision=self.order.revision)
        self.assertEqual(self.client.post(self.url + "&roll=1", entered).status_code, 302)
        self.order.refresh_from_db()
        row = self.order.steps.last()
        self.assertContains(self.client.post(self.url, entered), "本单已更新")
        reread = self.client.get(self.url)
        for text in ("申报 4700 − 六项 4677 = 23", "0.9886 USD/卷", "24 ÷ 0.06 × 60 = 24000", "不代表可实际装入"):
            self.assertContains(reread, text)
        reopened = self.client.get(self.url + f"&copy={row.pk}").context["form"]
        self.assertEqual(reopened["roll_basis"].value(), "declared")
        self.assertEqual(reopened["box_cbm"].value(), "0.06")
        self.assertTrue(self.client.get(self.step_url("material")).context["material_seed"])
        self.assertEqual(self.trial(0)["suggested"], D("0.9886"))
        self.assertIn("未拆分", self.trial(10)["issue"])
        self.step("draft", cost=row.pk, valid=flow.day(1), confirm="on")
        snapshot = BusinessQuoteRevision.objects.get().snapshot
        self.assertEqual(snapshot["quote_unit"], "卷")
        self.assertIn("FOB · 按申报总额", snapshot["basis_evidence"])
        self.assertEqual(snapshot["calculation"]["tiers"][0]["unit_price"], "0.9886")
        self.step("draft", "已经生成过草稿", cost=row.pk, valid=flow.day(1), confirm="on")

    def test_three_alternatives_and_signed_order_review(self):
        for mode, selected, expected in (("exw", 0, "0.9531"), ("declared", 4700, "0.9886"), ("lines", 4677, "0.9884")):
            row = self.price(roll_basis=mode)
            d = row.details
            self.assertEqual(D(d["fob_selected"]), selected)
            self.assertEqual(D(d["fob_gap"]), 23)
            self.assertEqual(D(d["roll_capacity"]), 24000)
            self.assertEqual(d["breakdown"]["纸箱"], "0.15")
            self.assertEqual(d["breakdown"]["圆片"], "0.6")
            exact = D("5.22") + (D(1100) + selected)/24000
            self.assertAlmostEqual(D(d["cost_cny"]), exact, places=24)
            self.assertEqual(D(d["unit_cost"]), (exact/D("6.5")).quantize(D(".00000001"), rounding=ROUND_CEILING))
            self.assertIn(expected + " USD/卷", d["result"])
        change = self.trial(10)
        self.assertAlmostEqual(change["cost"], (exact + D("427.7")/24000)/D("6.5"), places=24)
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(10), terms="模拟")
        self.assertEqual(self.client.get(self.url).context["order_review"]["styles"][0]["pk"], row.pk)
        self.assertFalse(BusinessQuoteRevision.objects.exists())

    def test_fractional_cartons_changed_inputs_and_piecework(self):
        values = dict(box_cbm="0.07", disc_count=3, disc="0.15", tube="0.18", bag="0.02", carton=6,
                      month_rent=2400, other="0.05", fob_bank=500, fob_total=4800, roll_basis="lines",
                      roll_labor="actual")
        d = self.price(**values).details
        self.assertEqual(D(d["fob_sum"]), 4777)
        self.assertEqual(D(d["fob_gap"]), 23)
        self.assertIn("342 箱 · 20520 卷", d["roll_trace"]["体积整箱参考"])
        self.assertAlmostEqual(D(d["roll_capacity"]), D(1440)/D("0.07"), places=23)
        self.assertAlmostEqual(D(d["cost_cny"]), D("5.24") + D(5977)*D(".07")/1440, places=24)
        self.assertIn(f"#{self.time.pk}", d["roll_trace"]["工序依据"])
        self.step("labor", item="A", process="贴标", seconds=10, pieces=1, wage=12, factor=100)
        self.step("cost", "每道工序都要有实际计件价", **dict(self.data, **values))

    def test_packed_supplier_fees_and_readback(self):
        offer = self.step("offer", **dict(self.offer_fields, unit="yd", tax="不含税不含运", charge_tax=20,
                                         inbound=10, extra=5, billing_pack=100))
        values = dict(self.data, offer=offer.pk, fee_name_1="定位印", fee_basis_1="每采购单位", fee_price_1="0.03")
        self.step("cost", "另列税运费共 30 元", **values)
        row = self.price(**values, arrival_costs="include")
        d = row.details
        self.assertEqual(d["breakdown"]["询价进位与整包差额"], "0.28")
        self.assertEqual(d["breakdown"]["工艺加价"], "0.309")
        self.assertEqual(d["breakdown"]["另计到厂税运"], "0.3")
        self.assertEqual(d["breakdown"]["供应商补价及其他"], "0.05")
        design = state(self.order)["items"]["A"]
        checked_cost_basis(d, offer.details, design, currency="USD")
        for k in ("fob_total", "box_cbm", "disc_count", "roll_basis", "roll_trace"):
            broken = deepcopy(d)
            broken[k] = "3"
            with self.assertRaises(ValidationError):
                checked_cost_basis(broken, offer.details, design, currency="USD")
        material = self.client.get(self.step_url("material"))
        self.assertContains(material, "原报价按整包计费")
        self.assertFalse(material.context.get("material_seed"))

    def test_ambiguous_basis_invalid_units_and_duplicate_rejected(self):
        for edits in (dict(box_cbm=0), dict(box_cbm=25), dict(month_rent=-1), dict(margin=100), dict(exchange=0),
                      dict(disc_count="0.4"), dict(fob_total=""), dict(fob_weigh=-1), dict(roll_basis=""),
                      dict(roll_basis=["declared", "lines"]), dict(source="反推估价"), dict(rent=1),
                      dict(freight=1), dict(customs=1), dict(loss=20), dict(usage=12)):
            response = self.client.post(self.url, dict(self.data, revision=self.order.revision,
                                                       csrfmiddlewaretoken=self.csrf, **edits))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors or response.context.get("warning"))
            self.assertFalse(self.order.steps.filter(kind="cost").exists())
        kg = self.step("offer", **dict(self.offer_fields, unit="kg"))
        self.step("cost", "按码实报", **dict(self.data, offer=kg.pk))
        self.assertFalse(self.order.steps.filter(kind="cost").exists())
