"""Reconstruct a synthetic tax-inclusive shelf price from a known paid price."""
from decimal import Decimal as D

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision, QuoteWorkingCopy, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


def shelf(basis):
    # Fictional EUR for one unit. Margin and channel are separate shares of net sales.
    paid, overseas, domestic = D("37.25"), D("2.75"), D("1.10")
    taxable = paid if basis == "goods" else paid + overseas
    duty = taxable * D(".12")
    net = (paid + overseas + domestic + duty) / (1 - D(".29") - D(".07"))
    gross = net * D("1.16")
    return paid, net, gross


class RetailPaidTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SYN-PAID", customer="合成样本",
                                               currency="EUR", due=flow.day(8))
        self.lead = dict(channel="展会", segment="零售商", source="模拟", stage="等回复",
                         next_date=flow.day(1), action="复核", source_price="模拟单件标价 · " + str(flow.day()))
        self.fees = dict(self.lead, price_tax=16, retail_min=21, retail_max=37, channel_fee=7,
                         overseas="2.75", domestic="1.10", import_duty=12, duty_base="goods")
        self.before = self.quotes()

    def quotes(self):
        return [list(model.objects.order_by("pk").values()) for model in
                (BusinessQuoteDraft, BusinessQuoteRevision, QuoteWorkingCopy)]

    def tearDown(self):
        self.assertEqual(self.quotes(), self.before)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.quote_revision_id)
        self.assertFalse(self.order.steps.exclude(kind="lead").exists())
        super().tearDown()

    def test_forward_anchor_and_exact_margin(self):
        for basis, expected in (("goods", "82.595625"), ("landed", "83.19375")):
            with self.subTest(basis=basis):
                paid, net, gross = shelf(basis)
                self.assertEqual(gross, D(expected))
                fields = dict(self.fees, retail=expected, duty_base=basis)
                row = self.step("lead", **fields)
                self.assertEqual(D(row.details["net_retail"]), net)
                self.assertEqual(row.details["source_price"], self.lead["source_price"])
                result = row.details["result"]
                low, high = map(D, result.removeprefix("采购价假设区间 ").removesuffix(" EUR").split(" 至 "))
                self.assertLess(low, paid)
                self.assertGreater(high, paid)
                # Price both displayed endpoints forward at the corresponding margin.
                for bound, margin in ((low, D(".37")), (high, D(".21"))):
                    tax = (bound + (D("2.75") if basis == "landed" else 0)) * D(".12")
                    recovered = bound + D("3.85") + tax + net * (margin + D(".07"))
                    self.assertLess(abs(recovered - net), D(".000001"))
                page = self.client.get(self.step_url("lead"))
                self.assertContains(page, result)
                self.assertContains(page, f"每件未税零售价 {row.details['net_retail']} EUR")
                exact = self.step("lead", **dict(fields, retail_min=29, retail_max=29))
                self.assertEqual(exact.details["result"], "采购价假设区间 37.25 至 37.25 EUR")

    def test_share_zero_and_sub_resolution(self):
        for retail, low, high, expected in [
            ("125.5", 20, 40, "25.1 至 50.2"), ("125.5", 0, 0, "0 至 0"),
            ("0.000001", 0, 20, "0 至 低于 0.000001"),
            ("0.000001", 5, 20, "低于 0.000001 至 低于 0.000001"),
        ]:
            with self.subTest(expected=expected):
                row = self.step("lead", **self.lead, retail=retail, low=low, high=high)
                self.assertNotIn("net_retail", row.details)
                self.assertEqual(row.details["result"], "采购价假设区间 " + expected + " EUR")
                self.assertContains(self.client.get(self.step_url("lead")), row.details["result"])

    def test_small_positive_net_and_fees(self):
        row = self.step("lead", **dict(self.fees, retail="0.000001", price_tax=100, overseas=0, domestic=0))
        self.assertEqual(row.details["net_retail"], "低于 0.000001")
        self.assertEqual(row.details["result"], "采购价假设区间 低于 0.000001 至 低于 0.000001 EUR")
        page = self.client.get(self.step_url("lead"))
        self.assertContains(page, "每件未税零售价 低于 0.000001 EUR")
        self.assertContains(page, row.details["result"])

    def test_denials_do_not_record_assumptions(self):
        fees = dict(self.fees, retail=80)
        for bad, message in [
            (dict(retail=0), "正数零售价"), (dict(source_price=" "), "价格依据"),
            (dict(retail_min=40), "下限不能大于"), (dict(channel_fee=63), "采购预算不足"),
            (dict(duty_base=""), "请补齐"), (dict(low=0), "请留空采购占比"),
        ]:
            self.step("lead", message, **dict(fees, **bad))
        self.step("lead", "合理的上下限", **self.lead, retail=80, low=41, high=40)
        for key, value in (("duty_base", "unknown"), ("price_tax", 101), ("domestic", -1),
                           ("import_duty", 1001), ("retail", "0.0000001")):
            data = dict(fees, csrfmiddlewaretoken=self.csrf, revision=self.order.revision)
            data[key] = value
            page = self.client.post(self.step_url("lead"), data)
            self.assertEqual(page.status_code, 200)
            self.assertIn(key, page.context["form"].errors)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, 0)
        self.assertFalse(self.order.steps.exists())
