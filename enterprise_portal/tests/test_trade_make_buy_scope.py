"""Owner comparisons must keep the paid scope and total precision intact."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class MakeBuyScopeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        workflow.TradeHandoffTests.pricing_case(self)

    def measure(self, process, seconds=36, **extra):
        self.step("labor", item="A", process=process, seconds=seconds, pieces=1, wage=10, factor=100, **extra)

    def preview(self, scope, **overrides):
        fields = dict(action="make_buy", compare_item="A", basis="timed", scope=scope,
                      inside_extra=0, outside_price=1, outside_extra=0, inside_fixed=0,
                      outside_fixed=0, csrfmiddlewaretoken=self.csrf)
        revision = self.order.revision
        response = self.client.post(self.step_url("labor"), {**fields, **overrides})
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        return response.context

    def test_partial_scope_and_missing_price_are_not_zero(self):
        self.measure("装袋", actual="0.1")
        self.measure("装袋", 72)
        result = self.preview("装袋", inside_extra=".015", outside_price=".22",
                              inside_fixed="2.35", outside_fixed="1.05")["make_buy"]
        self.assertEqual(result["omitted"], ["卷带"])
        self.assertEqual((result["total_in"], result["total_out"]), (Decimal("23.85"), Decimal("23.05")))
        self.assertEqual((result["inside"], result["outside"]), (Decimal(".2385"), Decimal(".2305")))
        self.assertEqual((result["lower"], result["difference"], result["switch"]), ("外发", Decimal(".8"), 260))
        for scope, basis, missing in (("装袋", "actual", "装袋"), ("装袋\n贴条码", "timed", "贴条码")):
            preview = self.preview(scope, basis=basis)["make_buy"]
            self.assertEqual(preview["missing"], [missing])
            self.assertNotIn("difference", preview)
        self.assertIn("outside_price", self.preview("装袋", outside_price="")["make_buy_form"].errors)
        self.measure("装袋", actual="0")
        self.assertEqual(self.preview("装袋", basis="actual")["make_buy"]["total_in"], 0)

    def test_width_prefix_is_not_a_list_number(self):
        self.measure("1.5寸卷带", 36)
        self.measure("2.5寸卷带", 72)
        result = self.preview("1.5寸卷带")["make_buy"]
        self.assertEqual(result["total_in"], 10)
        self.assertIn("2.5寸卷带", result["omitted"])
        self.assertEqual(self.preview("1.5寸卷带\n2.5寸卷带")["make_buy"]["total_in"], 30)

    def test_timed_yield_and_actual_piece_price_stay_separate(self):
        self.step("labor", item="A", process="封口", seconds=180, pieces=4, wage=12, factor=80, actual=".193")
        # 80 pieces/hour at 80% efficiency yields 64. A 100-piece batch costs 100 * 12/64.
        timed = self.preview("封口")["make_buy"]
        self.assertEqual((timed["inside"], timed["total_in"]), (Decimal(".1875"), Decimal("18.75")))
        actual = self.preview("封口", basis="actual")["make_buy"]
        self.assertEqual((actual["inside"], actual["total_in"]), (Decimal(".193"), Decimal("19.30")))

    def test_overlapping_bundle_and_separate_step_need_review(self):
        self.measure("装袋+贴条码", 72)
        self.measure("贴条码")
        for scope in ("装袋+贴条码\n贴条码", "1）贴条码\n2、装袋＋贴条码", "装袋+装袋"):
            with self.subTest(scope=scope):
                result = self.preview(scope)
                self.assertIn("scope", result["make_buy_form"].errors)
                self.assertIsNone(result.get("make_buy"))
        self.assertEqual(self.preview("装袋+贴条码")["make_buy"]["total_in"], 20)

    def test_repeating_labour_rates_do_not_create_a_false_saving(self):
        # 120 seconds at 10 per hour, three operations, 100 units = 100 exactly.
        for name in ("上料", "打结", "装袋"):
            self.measure(name, 120)
        scope = "上料\n打结\n装袋"
        result = self.preview(scope)["make_buy"]
        self.assertEqual(result["difference"], 0)
        self.assertEqual(result["total_in"], 100)
        result = self.preview(scope, inside_fixed="0.000001")["make_buy"]
        self.assertIsNone(result["switch"])
        self.assertEqual((result["lower"], result["difference"]), ("外发", Decimal("0.000001")))

    def test_numbered_component_repeated_as_a_separate_charge(self):
        bundle = "1）装袋＋2）贴条码"
        self.measure(bundle, 72, actual=".20")
        self.measure("贴条码", 36, actual=".10")
        for basis in ("timed", "actual"):
            with self.subTest(basis=basis):
                result = self.preview(bundle, basis=basis, outside_price=".25")["make_buy"]
                self.assertEqual((result["total_in"], result["total_out"], result["lower"]), (20, 25, "自产"))
                duplicate = self.preview(bundle + "\n贴条码", basis=basis, outside_price=".25")
                self.assertIn("scope", duplicate["make_buy_form"].errors)
                self.assertIsNone(duplicate.get("make_buy"))

    def test_component_identity_across_or_inside_bundles(self):
        for scope in ("装袋 + 2、贴条码\n封口＋3）贴条码", "1) Tape + 2. TAPE",
                      "贴条码\n装袋＋ 2．贴条码", "装袋+2）1.5寸卷带\n1.5寸卷带"):
            with self.subTest(scope=scope):
                preview = self.preview(scope)
                self.assertIn("scope", preview["make_buy_form"].errors)
                self.assertIsNone(preview.get("make_buy"))

    def test_numbered_bundle_keeps_its_rate_and_distinct_widths(self):
        bundle = "1）装袋＋2）1.5寸卷带"
        self.measure(bundle, 72)
        self.measure("2.5寸卷带", 36)
        result = self.preview(bundle + "\n2.5寸卷带")["make_buy"]
        self.assertEqual(result["total_in"], 30)
        self.assertEqual([name for name, _ in result["labor"]], [bundle, "2.5寸卷带"])
