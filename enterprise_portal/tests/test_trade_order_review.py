"""Single-order estimate and cash review on the existing owner pages."""
from decimal import Decimal, localcontext

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as workflow
from . import test_trade_price_scenarios as prices
from .test_trade_handoff import day


class OrderReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url
    offer = prices.PriceScenarioTests.offer
    save_cost = prices.PriceScenarioTests.save_cost
    create_sourcing = workflow.TradeHandoffTests.create_sourcing
    reply_fields = workflow.TradeHandoffTests.reply_fields
    add_reply = workflow.TradeHandoffTests.add_reply
    quote_fields = workflow.TradeHandoffTests.quote_fields
    post = staticmethod(workflow.TradeHandoffTests.post)

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def sign(self):
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=day(10), terms="模拟")

    def payment(self, ref, amount, direction="实际支出", **changes):
        return self.step("payment", ref=ref, day=day(), amount=amount, direction=direction, note="模拟", **changes)

    def review(self, tab):
        page = self.client.get(self.step_url(tab))
        self.assertContains(page, 'id="order-review"', count=1)
        self.assertContains(page, "不是实际利润")
        return page, page.context["order_review"]

    def test_both_owner_pages_trace_precontract_cost_and_budgeted_subset_without_writes(self):
        self.cost = workflow.TradeHandoffTests.pricing_case(self)
        offer = self.offer()
        self.save_cost(offer, freight=8)
        frozen = self.save_cost(offer, freight=12)
        self.sign()
        self.save_cost(offer, freight=95)
        self.payment("IN", 120, "客户到账", receipt_total=240)
        self.payment("RF", 5, "客户退款")
        split = self.payment("split", 30, expense_type="装柜劳务", expense_budget=25,
                             evidence="模拟", expense_lines="10 甲\n20 乙")
        self.payment("extra", 4, expense_type="银行费用", expense_budget=0)
        self.payment("unpriced", 8, expense_type="货代")
        previous = list(self.order.steps.values_list("pk", "details"))
        revision = self.order.revision
        for tab in ("cost", "payment"):
            page, result = self.review(tab)
            self.assertEqual(result["styles"][0]["pk"], frozen.pk)
            self.assertEqual(result["styles"][0]["total"], Decimal(frozen.details["unit_cost"]) * 100)
            self.assertEqual((result["received"], result["refunds"], result["cash"]), (120, 5, 73))
            self.assertEqual((page.context["paid"], page.context["excess"]), (115, 15))
            self.assertEqual((result["budget"], result["comparable"], result["variance"]), (25, 34, 9))
            self.assertEqual((result["unpriced"], result["missing_notes"]), (8, 2))
            self.assertEqual(len(result["expenses"]), 3)
            self.assertContains(page, f'#order-entry-{split.pk}')
            self.assertContains(page, f'#order-entry-{frozen.pk}')
            self.assertContains(page, "本单币种 USD")
        self.assertContains(self.client.get(self.step_url("cost")), f'id="order-entry-{frozen.pk}"')
        self.assertContains(self.client.get(self.step_url("payment")), f'id="order-entry-{split.pk}"')
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertEqual(previous, list(self.order.steps.values_list("pk", "details")))
        self.payment("RF2", 15, "客户退款")
        page, result = self.review("payment")
        self.assertEqual((result["cash"], page.context["excess"], page.context["balance"]), (58, 0, 0))

    def test_missing_estimates_and_unbudgeted_payment_do_not_become_zero_variance(self):
        self.cost = workflow.TradeHandoffTests.pricing_case(self)
        self.save_cost(self.offer())
        self.step("design", item="A", name="新款", request="模拟", spec="卷带", color="白", qty=110,
                  per_box=50, sample="样")
        self.step("design", item="B", name="其他", request="模拟", spec="带", color="红", qty=10,
                  per_box=10, sample="样")
        self.sign()
        page, result = self.review("cost")
        self.assertIsNone(result["cash"])
        self.assertEqual(result["missing_styles"], ["A", "B"])
        self.assertFalse(result["styles"])
        self.assertContains(page, "暂无实付记录")
        self.payment("Unbudgeted", 13)
        page, result = self.review("payment")
        self.assertIsNone(result["variance"])
        self.assertEqual(result["cash"], -13)
        self.assertContains(page, "没有可比预算")

    def test_supplier_links_and_latest_work_rates_stay_out_of_actual_payments(self):
        plan, = workflow.TradeHandoffTests.prepare_reports(self)
        self.order.currency = "USD"
        self.order.save(update_fields=["currency"])
        row = self.step("report", plan=plan.pk, day=day(), operator="班", hours=2, good=20, bad=0, used=20, waste=0)
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=1, good=10, bad=0, used=10, waste=0)
        for rate in (10, 12):
            fields = dict(action="work_rate", report_id=row.pk, method="按人时", wage_rate=rate, shift="早班",
                          payee="模拟", evidence="核对", revision=self.order.revision,
                          csrfmiddlewaretoken=self.csrf, confirm="on")
            self.assertEqual(self.client.post(self.step_url("report") + "&wages=1", fields).status_code, 302)
            self.order.refresh_from_db()
        material = self.order.steps.get(kind="material")
        self.step("payable", purchase_group=material.pk, total_cny=200, advance=60, advance_due=day(),
                  credit_days=60, terms_proof="模拟")
        money = self.payment("Out", 10, expense_budget=12)
        self.step("payable", action="settle", transaction_ref=money.pk, target_bill=material.pk,
                  amount_cny=80, basis="模拟")
        page, result = self.review("payment")
        self.assertEqual((result["supplier_open"], result["wage_total"], result["pending_wages"]), (120, 24, 1))
        self.assertEqual((result["cash"], result["variance"]), (-10, -2))
        self.assertContains(page, "本单币种 USD")
        self.assertContains(page, "单列人民币（CNY）")
        self.assertContains(page, "收支净额 -10")
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 1)
        self.assertEqual(self.order.steps.filter(kind="stock").count(), 2)

    def test_linked_original_tier_is_read_only_and_unavailable_quotes_do_not_fall_back(self):
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        _, response = workflow.TradeHandoffTests.quote(self, sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        url = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        args = dict(number="Q", due=day(14), confirm_quote="on", csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(url, args).status_code, 302)
        self.order = TradeOrder.objects.get()
        page, result = self.review("cost")
        tier = page.context["source"]["tier"]
        with localcontext() as ctx:
            ctx.prec = 80
            original_cost = Decimal(tier["unit_cost"]) * Decimal(tier["quantity"])
            self.assertEqual(result["quote_cost"], original_cost)
            self.assertEqual(result["quote_spread"], Decimal(tier["tier_total"]) - original_cost)
        self.assertContains(page, "预计成本约 235")
        self.assertNotContains(page, str(original_cost))
        self.assertContains(page, "报价减预计成本")
        self.assertContains(page, "原报价第 1 版")
        quote = self.client.get(reverse("enterprise-owner-quote-drafts"), {"draft": draft.pk, "revision": 1})
        self.assertEqual(quote.context["selected_revision"], page.context["source"]["revision"])
        self.order.customer = "已变更"
        self.order.save(update_fields=["customer"])
        page, result = self.review("payment")
        self.assertIsNone(result["quote_cost"])
        self.assertNotContains(page, "原报价第 1 版")
        self.assertFalse(result["styles"])

    def test_assigned_payment_worker_and_peer_cannot_read_review(self):
        self.cost = workflow.TradeHandoffTests.pricing_case(self)
        self.save_cost(self.offer())
        self.sign()
        self.payment("owner-only", 2)
        worker = get_user_model().objects.create_user(username="payment-member")
        self.step("assign", member=worker.username, duty="payment", method="分配")
        peer, _ = self.verified_client(self.other_owner)
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=payment"
        page = staff.get(url)
        self.assertNotContains(page, "order-review")
        self.assertNotIn("order_review", page.context)
        for tab in ("payment", "cost"):
            self.assertEqual(peer.get(self.step_url(tab)).status_code, 404)
            self.assertEqual(staff.get(self.step_url(tab)).status_code, 403)
        self.assertNotContains(self.client.get(self.step_url("design")), "order-review")
        self.assertEqual(TradeStep.objects.filter(kind="payment").count(), 1)
