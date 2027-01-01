from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeAssignment, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_order_review as review


class ActualReviewTests(EmailVerifiedTestCase):
    base = review.OrderReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    sign = base.sign
    payment = base.payment

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.create_order("USD")

    def create_order(self, currency):
        self.order = TradeOrder.objects.create(owner=self.owner, number=currency, currency=currency,
                                               customer="模拟", due=review.day(10))
        self.sign()
        self.url = self.step_url("payment")

    def fields(self, **changes):
        return dict(action="review_actuals", csrfmiddlewaretoken=self.csrf, revision=self.order.revision,
                    actual_order=self.order.pk, actual_currency=self.order.currency, credited="695",
                    withheld="5", bank_extra="2", bank_basis="银行单-01", materials="300", loss="20",
                    material_basis="领料-01", labor="100", labor_basis="工资-01", freight="50",
                    other="0", expense_basis="物流-01", verified="on") | changes

    def test_order_only_net_after_refunds_and_no_duplicate_deductions(self):
        self.payment("split", 110, "客户到账", receipt_total=330)
        self.payment("refund", 10, "客户退款")
        self.payment("bank", 7, expense_type="银行费用", expense_budget=99)
        before = list(self.order.steps.values_list("pk", "details"))
        version = self.order.revision
        self.assertContains(self.client.get(self.step_url("cost")), "核对本单实际结算")
        link = self.client.get(self.url + "&actuals=1")
        self.assertContains(link, 'id="actuals" open')
        self.assertContains(link, 'id="order-review" open')
        page = self.client.post(self.url, self.fields(planned_fx="6.8", budget=460, budget_basis="原同口径测算"))
        self.assertContains(page, "本单结算差额 243.00 元")
        self.assertEqual(page.context["actual_result"], dict(gross=700, fx=7, bank=7, cost=457,
                                                            difference=243, fx_delta=20, cost_delta=-3))
        self.assertEqual([r.details["ref"] for r in page.context["actual_receipts"]], ["split", "refund"])
        self.assertEqual(page.context["order_review"]["cash"], 93)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, version)
        self.assertEqual(before, list(self.order.steps.values_list("pk", "details")))

    def test_unsettled_and_unknown_costs_never_produce_a_result(self):
        for amount in (95, 10):
            self.payment(str(amount), amount, "客户到账")
            self.assertIn("actual_block", self.client.post(self.url, self.fields()).context)
        self.payment("refund", 5, "客户退款")
        for changes in ({"loss": ""}, {"loss": "301"}, {"withheld": "-1"}, {"other": ""},
                        {"other": "NaN"}, {"credited": ["695", "699"]}, {"bank_basis": " "},
                        {"labor_basis": ""}, {"verified": ""}, {"budget": "10"}, {"revision": 0},
                        {"actual_order": "other"}, {"actual_currency": "CNY"}):
            with self.subTest(changes=changes):
                page = self.client.post(self.url, self.fields(**changes))
                self.assertTrue(page.context["actual_form"].errors)
                self.assertNotIn("actual_result", page.context)

    def test_cny_identity_and_no_implicit_budget_or_floor_on_loss(self):
        self.create_order("CNY")
        self.payment("local", 100, "客户到账")
        for changes in (dict(credited=100), dict(credited=95, planned_fx="1.2", budget_basis="模拟")):
            self.assertNotIn("actual_result", self.client.post(self.url, self.fields(**changes)).context)
        result = self.client.post(self.url, self.fields(credited=95)).context["actual_result"]
        self.assertEqual((result["fx"], result["difference"]), (1, Decimal("-357")))
        self.assertIsNone(result["cost_delta"])
        self.assertIsNone(result["fx_delta"])

    def test_owner_scope_and_payment_only(self):
        self.payment("in", 100, "客户到账")
        self.assertEqual(self.client.post(self.step_url("cost"), self.fields()).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.fields(action=["review_actuals", "payment"])).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.fields(action="")).status_code, 403)
        peer, csrf = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, self.fields(csrfmiddlewaretoken=csrf)).status_code, 404)
        staff = EmailVerifiedClient()
        member = get_user_model().objects.create_user(username="actual-review-member")
        TradeAssignment.objects.create(order=self.order, member=member, duty="payment")
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=payment"
        self.assertNotContains(staff.get(url), "review_actuals")
        self.assertEqual(staff.post(url, self.fields()).status_code, 403)
