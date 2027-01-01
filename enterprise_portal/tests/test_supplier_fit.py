"""Actual owner order forms, settled inspections, customer priorities and batch margins."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow, test_trade_price_scenarios as prices


class SupplierFitTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    submit = prices.PriceScenarioTests.offer

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        flow.TradeHandoffTests.pricing_case(self)
        self.url = self.step_url("offer") + "&performance=1"

    def prior(self):
        target = self.order
        self.order = TradeOrder.objects.create(owner=self.owner, number="PRIOR", customer="往期",
                                               currency="CNY", due=flow.day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="蓝",
                  qty=100, per_box=50, sample="样")
        for seq, vendor in enumerate(("甲", "甲", "乙", "乙"), 1):
            self.step("material", item="A", category="标准件", spare=0, vendor=vendor, name="带",
                      purchase="P" + str(seq), tax="含税", checks="对样", unit="码", unit_price=2, usage=1,
                      material=str(seq), arrival=flow.day(-1), sequence=seq)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for seq in range(1, 5):
            self.step("stock", material=str(seq), movement="到货验收", day=flow.day(-1),
                      amount=101 if seq == 1 else 100, bad=1 if seq == 1 else 0, location="仓", note="模拟")
        self.order = target

    def offer(self, name, price, **changes):
        values = dict(sample_status="passed", delivery_status="possible", response_stars=4, design_stars=3,
                      reliability="急单当日答复", novelty="两款新样")
        return self.submit(name, price, **dict(values, **changes))

    def trial(self, basis, **changes):
        args = dict(basis=basis.pk, preference="quality", revision=self.order.revision, action="compare_suppliers",
                    csrfmiddlewaretoken=self.csrf)
        return self.client.post(self.url, dict(args, **changes))

    def test_one_click_repeatable_priority_preset_and_profit(self):
        self.prior()
        low = self.offer("甲", 2)
        high = self.offer("乙", 4)
        before = list(TradeStep.objects.values_list("pk", "details"))
        page = self.client.get(self.url)
        self.assertContains(page, "按当前回复一致的客户关注点自动试算")
        self.assertContains(page, "未核算毛利")
        self.assertContains(page, "急单当日答复")
        scores = page.context["ranked"]["results"]
        self.assertEqual([(r["key"], r["points"]) for r in scores], [(low.pk, 85), (high.pk, 65)])
        self.assertEqual([v for _, v, _ in scores[0]["profile"]], [100, 50, 100, 60, 80])
        scenario = dict(batch_revenue=1000, other_costs=50, min_margin=15)
        choice = self.trial(low, **scenario)
        self.assertContains(choice, "建议优先核实 · 乙")
        self.assertContains(choice, "预计毛利 150 元（15.0000%）")
        self.assertEqual(choice.context["ranked"]["winners"][0]["key"], high.pk)
        restricted = self.trial(low, **dict(scenario, other_costs="50.000001"))
        self.assertContains(restricted, "达不到最低毛利率")
        self.assertEqual([r["key"] for r in restricted.context["ranked"]["results"]], [low.pk])
        over = self.trial(low, ceiling="399.99", **scenario)
        self.assertFalse(over.context["ranked"]["results"])
        self.assertContains(over, "超过整批到厂上限")
        self.assertEqual(before, list(TradeStep.objects.values_list("pk", "details")))

    def test_no_automatic_guess_for_conflicting_priority_mixed_demand_or_missing_history(self):
        first = self.offer("甲", 2)
        empty = self.client.get(self.url)
        self.assertFalse(empty.context["ranked"]["winners"])
        self.assertContains(empty, "缺少依据：初验品质")
        self.offer("乙", 4, priority="品质")
        self.assertContains(self.client.get(self.url), "请核实偏好后试算")
        self.offer("丙", 4, need=150)
        self.assertContains(self.client.get(self.url), "有多种需求")
        self.assertContains(self.trial(first, min_margin=0), "请同时填写销售净额")
        self.assertContains(self.trial(first, preference=["price", "quality"]), "比选字段重复")
        self.assertContains(self.trial(first, revision=0), "本单报价有更新")
        self.assertFalse(self.trial(first, min_margin=100, batch_revenue=2000, other_costs=0).context.get("ranked"))

    def test_equal_points_are_not_decided_by_name_and_pack_margin_is_exact(self):
        low = self.offer("甲", 2, billing_pack=120, tax="含税不含运", inbound="0.01")
        self.offer("乙", "2.40005")
        custom = dict(preference="", price_weight=1, quality_weight=0, delivery_weight=0,
                      design_weight=0, response_weight=0, batch_revenue=600, other_costs="59.99", min_margin=10)
        page = self.trial(low, **custom)
        self.assertContains(page, "并列首选")
        self.assertEqual({r["vendor"] for r in page.context["ranked"]["winners"]}, {"甲", "乙"})
        for row in page.context["ranked"]["results"]:
            self.assertEqual(row["cost"], Decimal("480.01"))
            self.assertEqual(row["margin"], "10.0000")
        self.assertFalse(self.trial(low, **dict(custom, min_margin="10.0001")).context["ranked"]["results"])

    def test_paused_link_does_not_promote_a_stale_offer(self):
        card = TradeContact.objects.create(owner=self.owner, label="甲", kind="suppliers", status="合作中",
                                           specialty="织带", source="模拟展会")
        data = dict(item="A", vendor="甲", position="固定", reference="模拟", unit="码", tax="含税含运",
                    price=2, moq=1, need=200, lead=2, quality="稳定", priority="价格", sample_status="passed",
                    delivery_status="possible", revision=self.order.revision, vendor_version=1,
                    csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.step_url("offer") + f"&vendor={card.pk}", data).status_code, 302)
        self.order.refresh_from_db()
        original = self.order.steps.get(kind="offer")
        custom = dict(preference="", price_weight=1, quality_weight=0, delivery_weight=0,
                      design_weight=0, response_weight=0)
        self.assertEqual(len(self.trial(original, **custom).context["ranked"]["results"]), 1)
        for version, status, message in ((1, "暂停合作", "名录已暂停合作"), (2, "合作中", "名录资料已变")):
            response = self.client.post(self.ops + f"?directory=suppliers&edit={card.pk}",
                                        dict(csrfmiddlewaretoken=self.csrf, version=version, label=card.label,
                                             specialty=card.specialty, source=card.source, status=status))
            self.assertEqual(response.status_code, 302)
            page = self.trial(original, **custom)
            self.assertContains(page, message)
            self.assertFalse(page.context["ranked"]["results"])
