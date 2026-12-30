"""Owner review must explain incomplete pre-contract estimates on both order pages."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_order_review import order_review
from . import test_trade_handoff as workflow
from . import test_trade_order_review as review


class ReviewEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(review.OrderReviewTests.setUpTestData.__func__)
    verified_client = review.OrderReviewTests.verified_client
    step = review.OrderReviewTests.step
    step_url = review.OrderReviewTests.step_url
    offer = review.OrderReviewTests.offer
    save_cost = review.OrderReviewTests.save_cost
    sign = review.OrderReviewTests.sign
    review = review.OrderReviewTests.review

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.cost = workflow.TradeHandoffTests.pricing_case(self)

    def test_unconfirmed_supplier_tax_withholds_only_that_style_on_both_pages(self):
        source = self.offer(unit="米", need=210, tax="不含税不含运", inbound=10, charge_tax=0)
        cost = self.save_cost(source, loss=5, arrival_costs="include")
        partial = self.offer(unit="米", need=210, tax="不含税不含运", inbound=10)
        # Historical record without the excluded tax amount. Modern cost entry blocks this.
        self.order.steps.create(actor=self.owner, kind="cost", details=dict(cost.details, offer=str(partial.pk)))
        self.step("design", item="B", name="乙款", request="模拟", spec="卷带", color="白", qty=100,
                  per_box=50, sample="样")
        self.step("labor", item="B", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        valid = self.offer("乙", item="B", unit="码", need=210, tax="不含税不含运", inbound=10, charge_tax=0)
        self.save_cost(valid, item="B", loss=5, arrival_costs="include")
        self.sign()
        before = list(self.order.steps.values_list("pk", "details"))
        for tab in ("cost", "payment"):
            with self.subTest(tab=tab):
                page, result = self.review(tab)
                self.assertEqual(result["missing_styles"], ["A"])
                self.assertEqual([(s["item"], s["total"]) for s in result["styles"]],
                                 [("B", Decimal("77.142858"))])  # 420 + 110 + 10 CNY, FX 7, unit rounded up
                section = page.content.decode().split('id="order-review"')[1].split("</section>")[0]
                self.assertIn("A · 请补填另付税费", section)
                self.assertEqual(section.count("件预计成本"), 1)
                self.assertIsNone(result["cash"])
        self.assertEqual(before, list(self.order.steps.values_list("pk", "details")))

    def test_inconsistent_historical_material_basis_never_becomes_a_confirmed_estimate(self):
        selected = self.offer(need="123.456702", unit="米", tax="不含税不含运", inbound=10, charge_tax=0)
        self.save_cost(selected, usage="1.234567", loss="0.000001", arrival_costs="included")
        self.sign()
        # 123.456701234567 m rounds UP to 123.456702. Freight is already included.
        _, result = self.review("cost")
        self.assertEqual(result["styles"][0]["total"], Decimal("50.987630"))
        snapshot = state(self.order)
        offer, = snapshot["groups"]["offer"]
        cost, = snapshot["groups"]["cost"]
        original, saved = offer.details, cost.details
        for patch, change, reason in [
            ({"inbound": None}, {}, "到厂运费"),
            ({"tax": "待确认"}, {}, "税费及运费口径"),
            ({"tax": "含税待议"}, {}, "税费及运费口径"),
            ({"unit": ""}, {}, "采购单位"),
            ({"moq": "150", "extra": None}, {}, "补价"),
            ({"moq": "150", "extra": "-3"}, {}, "补价"),
            ({"moq": "150", "extra": "NaN"}, {}, "补价"),
            ({"price": "NaN"}, {}, "单价"),
            ({"need": "123.456701"}, {}, "损耗"),
            ({}, {"loss": "0"}, "损耗"),
            ({}, {"offer": "absent"}, "供应商报价"),
            ({"item": "B"}, {}, "款号"),
            ({"design_id": -1}, {}, "款号"),
            ({}, {"arrival_costs": ""}, "另列税运费"),
            ({"inbound": "-1"}, {}, "另列税运费"),
            ({"charge_tax": "NaN"}, {}, "另列税运费"),
            ({"tax": "含税含运"}, {}, "另列税运费"),
            ({"tax": "含税不含运", "charge_tax": "6"}, {}, "另列税运费"),
        ]:
            with self.subTest(offer=patch, cost=change), self.assertNumQueries(0):
                offer.details, cost.details = dict(original, **patch), dict(saved, **change)
                result = order_review(self.order, snapshot, None)
                self.assertEqual(result["styles"], [])
                self.assertEqual(result["missing_styles"], ["A"])
                self.assertIn(reason, dict(result["style_issues"])["A"])

    def test_review_checks_cny_rate_and_keeps_estimates_separate_from_fees(self):
        self.order.currency = "CNY"
        self.order.save(update_fields=["currency"])
        offer = self.offer(unit="米", need=210, tax="不含税不含运", charge_tax=0, inbound=0)
        frozen = self.save_cost(offer, loss=5, exchange=1)
        self.sign()
        self.offer(unit="米", need=210, price=99)
        self.step("payment", ref="bank", day=workflow.day(), amount="1.70", direction="实际支出",
                  expense_type="银行费用", expense_budget="1.50", note="模拟")
        page, result = self.review("payment")
        self.assertContains(page, "本单币种 CNY")
        self.assertEqual(result["styles"][0]["pk"], frozen.pk)
        self.assertEqual(result["styles"][0]["total"], 530)
        self.assertEqual((result["variance"], result["cash"]), (Decimal("0.20"), Decimal("-1.70")))
        snapshot = state(self.order)
        cost, = snapshot["groups"]["cost"]
        cost.details.pop("cost_cny")
        self.assertEqual(order_review(self.order, snapshot, None)["styles"][0]["total"], 530)
        cost.details["exchange"] = "7"
        result = order_review(self.order, snapshot, None)
        self.assertEqual(result["styles"], [])
        self.assertIn("汇率", dict(result["style_issues"])["A"])
        self.assertEqual(result["cash"], Decimal("-1.70"))
