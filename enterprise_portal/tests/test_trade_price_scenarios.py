"""Order-bound sensitivity previews on synthetic quotations."""
from decimal import Decimal
from fractions import Fraction
from math import ceil

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class PriceScenarioTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.cost = workflow.TradeHandoffTests.pricing_case(self)

    def offer(self, vendor="甲", price=2, **overrides):
        fields = dict(item="A", vendor=vendor, position="备选", reference="模拟", unit="码", price=price,
                      tax="含税含运", moq=1, need=200, extra=0, lead=2, quality="稳定", priority="价格")
        return self.step("offer", **{**fields, **overrides})

    def save_cost(self, offer, **overrides):
        fields = dict(self.cost, source="供应商实报", offer=offer.pk, old=1)
        return self.step("cost", **{**fields, **overrides})

    def preview(self, **overrides):
        fields = dict(action="price_trial", price_basis="historic", material_change=0, delivery_change=0,
                      new_rate="", floor=0, csrfmiddlewaretoken=self.csrf)
        revision = self.order.revision
        snapshot = list(self.order.steps.values_list("pk", "details"))
        response = self.client.post(self.step_url("cost"), {**fields, **overrides})
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertEqual(list(self.order.steps.values_list("pk", "details")), snapshot)
        return response.context

    def test_missing_arrival_charges_do_not_become_zero(self):
        for tax, amounts, missing in (
            ("不含税不含运", {}, "另付税费、到厂运费"),
            ("不含税不含运", {"inbound": 10}, "另付税费"),
            ("不含税含运", {}, "另付税费"),
            ("含税不含运", {}, "到厂运费"),
        ):
            with self.subTest(tax=tax, amounts=amounts):
                offer = self.offer(tax=tax, **amounts)
                self.assertIn("暂不可比", offer.details["comparison"])
                options = dict(arrival_costs="include") if amounts else {}
                self.save_cost(offer, reject="请补填" + missing, **options)
                self.save_cost(offer, reject="请补填" + missing, source="反推估价", target=2, **options)
        zero = self.offer(tax="不含税不含运", charge_tax=0, inbound=0)
        self.assertEqual(Decimal(self.save_cost(zero).details["cost_cny"]), Decimal("5.10"))
        self.assertEqual(self.preview()["price_trial"]["pending"], 0)

    def test_partial_legacy_offer_cannot_feed_trial_or_quote_draft(self):
        offer = self.offer(tax="不含税不含运", inbound=10, charge_tax=0)
        original = self.save_cost(offer, arrival_costs="include")
        partial = self.offer(tax="不含税不含运", inbound=10)
        cost = self.order.steps.create(actor=self.owner, kind="cost",
                                       details=dict(original.details, offer=str(partial.pk)))
        line = self.preview()["price_trial"]["lines"][0]
        self.assertNotIn("cost", line)
        self.assertIn("另付税费", line["issue"])
        self.step("draft", "请补填另付税费", cost=cost.pk, valid=workflow.day(3), confirm="on")

    def cost_offer_ids(self):
        choices = self.client.get(self.step_url("cost")).context["form"].fields["offer"].choices
        return {int(key) for key, _ in choices if key}

    def test_failed_replacement_blocks_old_reply_and_automatic_material_price(self):
        first = self.offer("Ribbon", sample_status="passed")
        cost = self.save_cost(first)
        self.assertTrue(self.client.get(self.step_url("material")).context["material_seed"])
        self.offer("ribbon", sample_status="failed", need="200.00")
        self.assertNotIn(first.pk, self.cost_offer_ids())
        self.save_cost(first, reject="有效")
        self.step("draft", "同厂同一需求已有更新", cost=cost.pk, valid=workflow.day(3), confirm="on")
        form = self.client.get(self.step_url("material")).context["form"]
        self.assertNotIn("vendor", form.initial)
        self.assertNotIn("unit_price", form.initial)
        self.assertEqual(self.order.steps.filter(kind="offer").count(), 2)

    def test_new_design_expires_previous_offer_even_at_the_same_quantity(self):
        previous = self.offer()
        self.save_cost(previous)
        self.step("design", item="A", name="丝带", request="换色", spec="卷带", color="蓝", qty=100,
                  per_box=50, sample="新样")
        self.assertNotIn(previous.pk, self.cost_offer_ids())
        self.assertNotIn("unit_price", self.client.get(self.step_url("material")).context["form"].initial)
        replacement = self.offer(price=3)
        self.assertEqual(self.cost_offer_ids(), {replacement.pk})
        self.save_cost(replacement)

    def compare_offers(self, basis):
        fields = dict(action="compare_suppliers", basis=basis.pk, price_weight=1, quality_weight=0,
                      delivery_weight=0, design_weight=0, response_weight=0, csrfmiddlewaretoken=self.csrf,
                      revision=self.order.revision)
        response = self.client.post(self.step_url("offer") + "&performance=1", fields)
        self.assertEqual(response.status_code, 200)
        return response.context["ranked"]

    def test_equal_roll_counts_need_equal_lengths_to_rank(self):
        options = dict(unit="卷", need=10, moq=10, sample_status="passed", delivery_status="possible")
        full = self.offer("甲", 100, roll_metres=100, **options)
        half = self.offer("乙", 70, roll_metres=50, **options)
        equal = self.offer("丙", 90, roll_metres="100.000", **options)
        unknown = self.offer("丁", 10, **options)
        result = self.compare_offers(full)
        self.assertEqual([(r["key"], r["cost"]) for r in result["results"]], [(equal.pk, 900), (full.pk, 1000)])
        excluded = {pk: reason for _, pk, reason in result["excluded"]}
        self.assertIn("每卷米数不同", excluded[half.pk])
        self.assertIn("请补充每卷米数", excluded[unknown.pk])
        self.assertEqual(self.compare_offers(unknown)["results"], [])
        self.assertIn(unknown.pk, self.cost_offer_ids())

    def test_weight_matching_checks_exact_yield_and_fabric_spec(self):
        options = dict(unit="公斤", sample_status="passed", delivery_status="possible")
        measured = self.offer("甲", 12, yards_per_kg=50, **options)
        self.offer("乙", 12, yards_per_kg="49.999999", **options)
        self.offer("丙", 10, **options)
        fabric = self.offer("丁", 18, width_mm=50, gsm=100, **options)
        self.offer("戊", 13, width_mm=100, gsm=50, **options)
        same = self.offer("己", 15, width_mm="50.0", gsm="100.00", **options)
        self.assertEqual([r["key"] for r in self.compare_offers(measured)["results"]], [measured.pk])
        self.assertEqual([r["key"] for r in self.compare_offers(fabric)["results"]], [same.pk, fabric.pk])

    def test_failed_replacement_in_an_equivalent_unit_retires_old_cost(self):
        first = self.offer("Ribbon", unit="公斤", yards_per_kg=40, sample_status="passed")
        self.save_cost(first)
        self.assertTrue(self.client.get(self.step_url("material")).context["material_seed"])
        self.offer("ribbon", unit="ＫＧ", sample_status="failed")
        self.assertNotIn(first.pk, self.cost_offer_ids())
        self.save_cost(first, reject="有效")
        self.assertNotIn("unit_price", self.client.get(self.step_url("material")).context["form"].initial)
        for label, alias in (("卷", "Rolls"), ("米", "MTRS"), ("碼", "yard")):
            with self.subTest(label=label):
                earlier = self.offer(unit=label)
                later = self.offer(unit=alias)
                active = self.cost_offer_ids()
                self.assertNotIn(earlier.pk, active)
                self.assertIn(later.pk, active)
                self.assertEqual(later.details["unit"], alias)

    def test_other_tiers_and_unrelated_suppliers_remain_available(self):
        old = self.offer()
        current = self.offer(price=3)
        tier = self.offer(need=300)
        length = self.offer(unit="米")
        other = self.offer("乙")
        self.assertEqual(self.cost_offer_ids(), {current.pk, tier.pk, length.pk, other.pk})
        self.save_cost(old, reject="有效")
        self.save_cost(current)

    def test_single_and_combined_changes_use_the_selected_offer(self):
        selected = self.offer(tax="不含税不含运", inbound=10, charge_tax=20)
        self.offer("乙", 8)
        cost = self.save_cost(selected, arrival_costs="include")
        self.assertEqual(Decimal(cost.details["cost_cny"]), Decimal("5.40"))
        # 100 units. Materials 400, transport 10+10+10, other costs 110 including tax 20.
        for material, delivery, rate, batch in [
            (0, 0, "", 540), (0, 0, 5, 540), (10, 0, "", 580),
            (0, 50, "", 555), (10, 50, 5, 595), (-100, -100, 5, 110),
        ]:
            with self.subTest(material=material, delivery=delivery, rate=rate):
                result = self.preview(material_change=material, delivery_change=delivery, new_rate=rate)["price_trial"]
                row = result["lines"][0]
                expected = Fraction(batch, 100 * (rate or 7))
                rounded = Fraction(ceil(expected * 10**8), 10**8)
                suggested = Fraction(ceil(rounded * 5 / 4 * 10000), 10000)
                self.assertLess(abs(Fraction(row["cost"]) - expected), Fraction(1, 10**55))
                self.assertEqual(row["rate"], rate or 7)
                self.assertEqual(row["price"], 1)
                self.assertEqual(Fraction(row["suggested"]), suggested)
                self.assertEqual((result["low"], result["pending"]), (int(expected > 1), 0))
        self.assertEqual(self.preview(price_basis="suggested")["price_trial"]["lines"][0]["price"], Decimal("0.9643"))
        self.offer("丙", 3)
        self.assertEqual(self.preview()["price_trial"]["pending"], 1)

    def test_missing_history_legacy_estimate_and_incomplete_batch(self):
        offer = self.offer()
        source = self.save_cost(offer, old="")
        self.assertEqual(self.preview()["price_trial"]["pending"], 1)
        old = dict(source.details)
        old.pop("cost_cny")
        self.order.steps.create(actor=self.owner, kind="cost", details=old)
        row = self.preview(price_basis="suggested")["price_trial"]["lines"][0]
        self.assertTrue(row["estimated"])
        self.assertEqual(row["cost"], Decimal(old["unit_cost"]))
        self.step("design", item="B", name="乙款", request="模拟", spec="卷带", color="白", qty=100, per_box=50,
                  sample="样")
        self.step("labor", item="B", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        self.save_cost(self.offer("乙", 3, item="B"), item="B")
        # Synthetic incomplete historical rows must not take down the other style or turn missing costs into zero.
        missing = ("freight", "customs", "unit_cost", "qty", "exchange", "usage", "loss", "margin")
        incomplete = [(key, dict(source.details, **{key: value})) for key, value in (
            ("unit_cost", None), ("exchange", ""), ("freight", "待补"), ("qty", 0), ("margin", "100"),
            ("cost_cny", "0"), ("old", "待补"),
        )]
        for key in missing:
            details = dict(source.details)
            del details[key]
            incomplete.append((key, details))
        for key, details in incomplete:
            with self.subTest(key=key):
                self.order.steps.create(actor=self.owner, kind="cost", details=details)
                basis = "historic" if key == "old" else "suggested"
                result = self.preview(price_basis=basis, delivery_change=50)["price_trial"]
                self.assertEqual(result["pending"], 1)
                self.assertIn("issue", result["lines"][0])
                self.assertNotIn("cost", result["lines"][0])
                self.assertIn("cost", result["lines"][1])

    def test_orders_with_same_item_in_different_currencies_stay_separate(self):
        self.save_cost(self.offer())
        usd = self.order
        self.order = TradeOrder.objects.create(owner=self.owner, number="CNY-TEST", customer="模拟",
                                               currency="CNY", due=workflow.day(10))
        self.step("design", item="A", name="甲款", request="模拟", spec="卷带", color="白", qty=100,
                  per_box=50, sample="样")
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        self.save_cost(self.offer(price=3), exchange=1, old=10)
        self.assertIn("new_rate", self.preview(new_rate=5)["price_trial_form"].errors)
        row = self.preview()["price_trial"]["lines"][0]
        self.assertEqual((row["cost"], row["rate"], row["price"]), (Decimal("7.1"), 1, 10))
        self.order = usd
        row = self.preview(new_rate=5)["price_trial"]["lines"][0]
        self.assertEqual((row["cost"], row["rate"], row["price"]), (Decimal("1.02"), 5, 1))

    def test_loss_rounds_quantity_up_before_material_repricing(self):
        # 100 * 1.234567 * (1 + 0.000001/100) = 123.456701234567.
        selected = self.offer(need="123.456702")
        self.save_cost(selected, usage="1.234567", loss="0.000001")
        row = self.preview(material_change=100, new_rate=1)["price_trial"]["lines"][0]
        self.assertEqual(row["cost"], Decimal("6.03826808"))
        self.assertEqual(row["suggested"], Decimal("7.5479"))

    def test_numbered_remeasurement_reaches_history_and_quote_once(self):
        from enterprise_portal.models import BusinessQuoteRevision

        self.step("labor", item="A", process="1）卷带", seconds=72, pieces=1, wage=10, factor=100)
        fields = dict(self.cost, old="0.605", tube=0, disc=0, bag=0, carton=0, other=0,
                      rent=0, freight=0, customs=0)
        offer = self.offer()
        cost = self.step("cost", source="供应商实报", offer=offer.pk, **fields)
        self.assertEqual(Decimal(cost.details["cost_cny"]), Decimal("4.2"))
        self.assertEqual(cost.details["breakdown"]["人工"], "0.2")
        self.assertIn("历史价可保本", cost.details["result"])
        trial = self.preview()["price_trial"]["lines"][0]
        self.assertFalse(trial["below"])
        self.assertEqual(trial["suggested"], Decimal("0.7500"))
        draft = self.step("draft", cost=cost.pk, valid=workflow.day(2), confirm="on")
        saved = BusinessQuoteRevision.objects.get(draft_id=draft.details["draft"], owner=self.owner)
        tier, = saved.snapshot["calculation"]["tiers"]
        self.assertEqual((tier["unit_cost"], tier["unit_price"], tier["tier_total"]),
                         ("0.60000000", "0.7500", "75.0000"))

    def test_reverse_ceiling_uses_latest_rate_without_erasing_previous_steps(self):
        self.step("labor", item="A", process="1、卷带", seconds=72, pieces=1, wage=10, factor=100)
        rows = self.order.steps.filter(kind="labor").order_by("pk")
        before = list(rows.values_list("pk", "details"))
        fields = dict(self.cost, old="0.605", tube=0, disc=0, bag=0, carton=0, other=0,
                      rent=0, freight=0, customs=0)
        reverse = self.step("cost", source="反推估价", reverse_unit="码", reverse_extra=0, **fields)
        self.assertEqual(Decimal(reverse.details["max_price"]), Decimal("1.594"))
        self.assertEqual(list(rows.values_list("pk", "details")), before)

    def test_process_identity_keeps_decimal_widths_stage_and_style_separate(self):
        self.step("design", item="B", name="Other", request="Test", spec="卷带", color="蓝",
                  qty=100, per_box=50, sample="REF")
        for code, process, seconds in (("A", "1.5mm Roll", 36), ("A", "2.5mm Roll", 72),
                                       ("A", "3) 1.5MM ROLL", 108), ("A", "Roll 2", 36),
                                       ("B", "1.5mm Roll", 360)):
            self.step("labor", item=code, process=process, seconds=seconds, pieces=1, wage=10, factor=100)
        cost = self.save_cost(self.offer(), other=0)
        # Existing 卷带 plus 1.5 mm, 2.5 mm and the second stage. B is unrelated.
        self.assertEqual(cost.details["breakdown"]["人工"], "0.7")

    def test_no_inferred_equivalence_for_number_only_process_labels(self):
        for label in ("1)", "2)"):
            self.step("labor", item="A", process=label, seconds=36, pieces=1, wage=10, factor=100)
        cost = self.save_cost(self.offer(), other=0)
        self.assertEqual(cost.details["breakdown"]["人工"], "0.3")
