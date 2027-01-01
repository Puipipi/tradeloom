"""A single read-only cost scenario across explicitly selected owner orders."""
from decimal import Decimal as D
from fractions import Fraction

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class BatchPriceTrialTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.base = flow.TradeHandoffTests.pricing_case(self)
        self.first = self.order
        self.url = self.step_url("cost")

    def another(self, number, currency="USD", owner=None):
        self.order = TradeOrder.objects.create(owner=owner or self.owner, number=number, customer="模拟",
                                               currency=currency, due=flow.day(7))
        return self.order

    def cost(self, price, *, item="A", old=1, rate=7, **overrides):
        if self.order != self.first or item != "A":
            self.step("design", item=item, name="丝带", request="模拟", spec="卷带", color="红",
                      qty=100, per_box=50, sample="样")
            self.step("labor", item=item, process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        offer = self.step("offer", item=item, vendor="甲", position="备选", reference="模拟", unit="码",
                          price=price, tax="含税含运", moq=1, need=overrides.pop("need", 200),
                          extra=0, lead=2, quality="稳定", priority="价格")
        data = dict(self.base, item=item, source="供应商实报", offer=offer.pk, old=old, exchange=rate)
        return self.step("cost", **{**data, **overrides})

    def payload(self, *orders, **changes):
        fields = dict(action="price_trial", price_basis="historic", material_change=10, delivery_change=50,
                      new_rate="", floor=0, csrfmiddlewaretoken=self.csrf,
                      trial_orders=[str(order.pk) for order in orders])
        return {**fields, **changes}

    def preview(self, *orders, **changes):
        def records():
            return [list(model.objects.order_by("pk").values()) for model in
                    (TradeOrder, TradeStep, BusinessQuoteDraft, BusinessQuoteRevision)]
        before = records()
        page = self.client.post(self.url, self.payload(*orders, **changes))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(records(), before)
        self.assertFalse(page.context["form"].is_bound)
        return page

    def results(self, page):
        self.assertFalse(page.context["price_trial_form"].errors)
        self.assertIsNone(page.context.get("price_trial"))
        return {result["number"]: result for result in page.context["order_trials"]}

    def test_historic_rmb_cost_with_foreign_rate_stays_pending_in_both_modes(self):
        self.cost(2)
        local = self.another("Local", "CNY")
        prior = self.cost(3, rate=1, old=10)
        self.cost(2, item="B", rate=1, old=10)
        local.steps.create(actor=self.owner, kind="cost", details={**prior.details, "exchange": "7", "cost_cny": "7"})
        self.url = self.step_url("cost")
        for rate in ("", "1"):
            result = self.preview(new_rate=rate).context["price_trial"]
            self.assertEqual(result["pending"], 1)
            self.assertIn("人民币结算时汇率应为 1", result["lines"][0]["issue"])
            self.assertNotIn("cost", result["lines"][0])
            self.assertIn("cost", result["lines"][1])
        self.order = self.first
        self.url = self.step_url("cost")
        mixed = self.results(self.preview(self.first, local))
        self.assertEqual(mixed["Local"]["pending"], 1)
        self.assertNotIn("change", mixed["Local"])
        self.assertIn("cost", mixed["Local"]["lines"][1])
        self.assertIn("change", mixed[self.first.number])

    def test_explicit_multi_order_trial_is_separate_by_order_and_style(self):
        first_cost = self.cost(2)
        self.step("draft", cost=first_cost.pk, valid=flow.day(2), confirm="on")
        self.assertTrue(BusinessQuoteRevision.objects.exists())
        self.cost(3, item="B", old=2)
        second = self.another("Other")
        self.cost(1, rate=6)
        self.another("Unselected")
        page = self.preview(self.first, second, new_rate=5)
        results = self.results(page)
        self.assertEqual(set(results), {"Pricing", "Other"})
        first, other = results["Pricing"], results["Other"]
        self.assertEqual([row["cost"] for row in first["lines"]], [D("1.12"), D("1.56")])
        self.assertEqual([row["suggested"] for row in first["lines"]], [D("1.40"), D("1.95")])
        self.assertEqual((first["low"], first["pending"]), (1, 0))
        self.assertEqual(other["lines"][0]["cost"], D("0.68"))
        # New totals 268 and 68. Original totals 1220/7 and 310/6, before rounding.
        self.assertEqual(first["change"], D("93.714286"))
        self.assertEqual(other["change"], D("16.333333"))
        self.assertContains(page, "93.714286")
        self.assertContains(page, "16.333333")
        self.assertContains(page, "低于警戒线 1 款")
        self.assertContains(page, "试算所选", count=1)

    def test_currency_is_per_selection_and_never_inherited_from_page(self):
        other = self.another("Euro", "EUR")
        self.cost(3, rate=8)
        local = self.another("Local", "CNY")
        self.cost(2, old=10, rate=1)
        page = self.preview(other, local)
        results = self.results(page)
        self.assertEqual(set(results), {"Euro", "Local"})
        for name, currency, rate, cost in (("Euro", "EUR", 8, "0.975"), ("Local", "CNY", 1, "5.6")):
            row = results[name]["lines"][0]
            self.assertEqual((results[name]["currency"], row["rate"], row["cost"]), (currency, rate, D(cost)))
            self.assertContains(page, f"{name} · {currency}")
        for selections, rate in (((other, local), 1), ((self.first, other), 5)):
            invalid = self.preview(*selections, new_rate=rate)
            self.assertIn("new_rate", invalid.context["price_trial_form"].errors)
            self.assertFalse(invalid.context.get("order_trials"))
        local2 = self.another("Local2", "CNY")
        self.assertIn("new_rate", self.preview(local, local2, new_rate=5).context["price_trial_form"].errors)
        self.assertIn("Local", self.results(self.preview(local, local2, new_rate=1)))

    def test_unknown_unauthorized_and_duplicate_ids_never_partially_preview(self):
        own = self.another("Own")
        private = self.another("Hidden-Other", owner=self.other_owner)
        view = self.client.get(self.url)
        self.assertNotContains(view, private.number)
        self.assertNotContains(view, str(private.pk))
        self.assertContains(view, 'name="trial_orders"', count=2)
        for ids in ([self.first.pk], [own.pk, own.pk], [own.pk, self.first.pk, private.pk],
                    [own.pk, self.first.pk, "malformed"], [own.pk, self.first.pk, own.pk]):
            page = self.preview(trial_orders=ids)
            self.assertIn("trial_orders", page.context["price_trial_form"].errors)
            self.assertNotContains(page, private.number)
            self.assertNotContains(page, str(private.pk))
            self.assertFalse(page.context.get("order_trials"))
            self.assertFalse(page.context.get("price_trial"))
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, self.payload(own, private, csrfmiddlewaretoken=token)).status_code, 404)

    def test_partial_stale_empty_and_missing_history_do_not_hide_ready_styles(self):
        self.cost(2)
        self.cost(2, item="B", old="")
        other = self.another("Stale")
        self.cost(1)
        self.step("labor", item="A", process="卷带", seconds=60, pieces=1, wage=10, factor=100)
        empty = self.another("Empty")
        page = self.preview(self.first, other, empty)
        results = self.results(page)
        self.assertEqual(results["Pricing"]["pending"], 1)
        self.assertIn("cost", results["Pricing"]["lines"][0])
        self.assertContains(page, "缺历史成交价")
        self.assertContains(page, "请重新测算")
        self.assertContains(page, "先在款式页登记本单商品")
        for result in results.values():
            self.assertIsNone(result.get("change"))
        priced = self.results(self.preview(self.first, other, price_basis="suggested"))
        self.assertEqual(priced["Pricing"]["pending"], 0)
        self.assertIsNone(priced["Stale"].get("change"))

    def test_fractional_loss_and_zero_shock_preserve_existing_precision(self):
        self.cost(2, need="123.456702", usage="1.234567", loss="0.000001")
        other = self.another("Other")
        self.cost(3)
        result = self.results(self.preview(self.first, other, material_change=100, delivery_change=0))
        row = result["Pricing"]["lines"][0]
        self.assertLess(abs(Fraction(row["cost"]) - Fraction("6.03826808") / 7), Fraction(1, 10**55))
        self.assertEqual(result["Pricing"]["change"], D("35.273343"))
        flat = self.results(self.preview(self.first, other, material_change=0, delivery_change=0))
        self.assertEqual([0, 0], [result["change"] for result in flat.values()])
        self.assertEqual(flat["Pricing"]["lines"][0]["before"], flat["Pricing"]["lines"][0]["cost"])

    def test_selection_cannot_be_redirected_to_another_action_or_write(self):
        own = self.another("Own")
        data = self.payload(self.first, own)
        for url, extra in ((self.url, {"action": ["price_trial", "purchase_tax"]}),
                           (self.url, {"action": "purchase_tax"}), (self.url, {"csrfmiddlewaretoken": ""}),
                           (self.step_url("design"), {}), (self.ops, {"number": "Not-an-order", "customer": "模拟",
                                                                     "currency": "USD", "due": flow.day(5)})):
            self.assertEqual(self.client.post(url, {**data, **extra}).status_code, 403)
        self.assertFalse(TradeOrder.objects.filter(number="Not-an-order").exists())
        invalid = self.preview(self.first, own, material_change=[10, 20])
        self.assertTrue(invalid.context["price_trial_form"].errors)
        self.assertFalse(invalid.context.get("order_trials"))

    def test_incomplete_supplier_amount_does_not_become_zero_or_hide_other_orders(self):
        self.cost(2)
        other = self.another("Incomplete")
        source = self.cost(3)
        offer = other.steps.get(kind="offer")
        for amount in (None, "", "NaN", "待核", "0"):
            with self.subTest(amount=amount):
                replacement = other.steps.create(actor=self.owner, kind="offer",
                                                 details=dict(offer.details, price=amount))
                other.steps.create(actor=self.owner, kind="cost",
                                   details=dict(source.details, offer=str(replacement.pk)))
                results = self.results(self.preview(self.first, other))
                self.assertEqual(results["Pricing"]["pending"], 0)
                self.assertEqual(results["Incomplete"]["pending"], 1)
                self.assertNotIn("cost", results["Incomplete"]["lines"][0])
                self.assertIsNone(results["Incomplete"].get("change"))

    def test_selector_does_not_capture_single_order_reverse_cost_controls(self):
        self.another("Other")
        page = self.client.get(self.url)
        # trade-row.js opens the first data-extra-fields on reverse-cost entry.
        self.assertContains(page, "data-extra-fields", count=1)
        html = page.content.decode()
        self.assertLess(html.index('id="step-form"'), html.index("data-extra-fields"))
        self.assertContains(page, 'name="material_change"', count=1)

    def test_half_steps_round_once_per_order_for_both_directions(self):
        self.cost(2, rate=8)
        other = self.another("Whole")
        self.cost(2, rate=8)
        self.cost(2, rate=8, item="B")
        for shift in (D("0.000001"), D("-0.000001")):
            results = self.results(self.preview(self.first, other, material_change=shift, delivery_change=0))
            # Per style, 400 CNY * ±0.000001% / 8 = ±0.0000005 USD.
            self.assertEqual(results["Pricing"]["change"], shift)
            self.assertEqual(results["Whole"]["change"], shift)

    def test_assigned_member_gets_no_owner_picker_or_trial(self):
        from django.contrib.auth import get_user_model
        member = get_user_model().objects.create_user(username="batch-price-assignee")
        self.step("assign", member=member.username, duty="design", method="分配")
        other = self.another("NoMemberAccess")
        staff = flow.fixtures.EmailVerifiedClient()
        staff.force_login(member)
        target = reverse("enterprise-trade-tasks") + f"?order={self.first.pk}&tab=design"
        self.assertNotContains(staff.get(target), "trial_orders")
        self.assertEqual(staff.post(target, self.payload(self.first, other)).status_code, 403)
        self.assertEqual(staff.post(self.url, self.payload(self.first, other)).status_code, 403)
