"""M7-04 owner-only, read-only comparison over saved packing records."""
from decimal import Decimal as D

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class LoadOptionsTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Options", customer="模拟",
                                               currency="USD", due=flow.day(7))
        self.design("A", 100)
        self.url = self.step_url("pack")

    def pack_a(self):
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")

    def design(self, item, qty):
        self.step("design", item=item, name="缎带", request="模拟", spec="卷带", color="红",
                  qty=qty, per_box=50, sample="样")

    def compare(self, **changes):
        before = self.order.revision, list(self.order.steps.values_list("pk", "details"))
        data = dict(action="compare_loads", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        page = self.client.post(self.url, dict(data, **changes))
        self.order.refresh_from_db()
        self.assertEqual(before, (self.order.revision, list(self.order.steps.values_list("pk", "details"))))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("freight_shares", page.context)
        return page, page.context["load_options"]

    def test_nominal_references_are_visible_but_never_supply_prices(self):
        self.pack_a()
        page = self.client.get(self.url)
        self.assertTrue(b'value="compare_loads"' in page.content, 'No comparison action on pack page')
        page, options = self.compare()
        self.assertEqual([row["code"] for row in options["rows"]], ["20GP", "40GP", "40HQ", "LCL"])
        self.assertEqual([row["minimum"] for row in options["rows"][:3]], [1, 1, 1])
        self.assertTrue(all(row["fee"] is None for row in options["rows"]))
        for text in ("Hapag-Lloyd", "33.2", "28130", "67.7", "28750", "76.3", "28600", "未填报价",
                     "未核对单件尺寸", "未核对整票", "下限", "不保证装得下"):
            self.assertContains(page, text)

    def test_per_container_lower_bound_and_explicit_lcl_factor(self):
        self.pack_a()
        page, options = self.compare(**{"load-currency": "EUR", "20GP-capacity": ".03", "20GP-payload": "20",
                                        "20GP-rate": "123.45", "LCL-rate": "105", "LCL-factor": "250",
                                        "LCL-minimum": "0"})
        fcl, _, _, lcl = options["rows"]
        self.assertEqual((fcl["minimum"], fcl["fee"]), (2, "246.90"))
        self.assertEqual((lcl["units"], lcl["fee"]), (D(".08"), "8.40"))
        for text in ("自填", "未核对柜内尺寸", "未核对柜门", "246.90 EUR", "8.40 EUR", "0.048"):
            self.assertContains(page, text)
        _, options = self.compare(**{"load-currency": "USD", "LCL-rate": "12", "LCL-factor": "1000",
                                     "LCL-minimum": "1"})
        self.assertEqual(options["rows"][3]["fee"], "12.00")

    def test_custom_limits_are_never_completed_with_examples_or_missing_rates(self):
        self.pack_a()
        for wrong in ({"20GP-capacity": "1"}, {"20GP-door_height": "200", "20GP-door_width": "200"},
                      {"20GP-capacity": "1", "20GP-payload": "20", "20GP-inside_length": "200"},
                      {"20GP-capacity": "1", "20GP-payload": "20", "20GP-door_width": "200"},
                      {"40HQ-rate": "15"}, {"40HQ-rate": "15", "load-currency": "BAD"},
                      {"40GP-rate": "-4", "load-currency": "EUR"}, {"LCL-max_length": "12"},
                      {"LCL-factor": "0"}, {"LCL-rate": "20", "load-currency": "USD"},
                      {"LCL-rate": "20", "LCL-factor": "1000", "load-currency": "USD"}):
            with self.subTest(wrong=wrong):
                page, options = self.compare(**wrong)
                self.assertFalse(options.get("rows"))
                self.assertContains(page, "errorlist")

    def test_oversize_or_overweight_suppresses_affected_costs_only(self):
        self.pack_a()
        page, options = self.compare(**{"load-currency": "USD", "20GP-rate": "12", "20GP-capacity": "1",
                                        "20GP-payload": "80", "20GP-door_width": "29", "20GP-door_height": "90",
                                        "40GP-rate": "55", "40HQ-rate": "32", "40HQ-capacity": "1",
                                        "40HQ-payload": "9", "LCL-max_volume": ".047", "LCL-max_weight": "19",
                                        "LCL-rate": "30", "LCL-minimum": "0", "LCL-factor": "1000"})
        self.assertEqual([r["fee"] for r in options["rows"]], [None, "55.00", None, None])
        self.assertIsNone(options["rows"][0]["minimum"])
        for text in ("门宽或门高不足", "单箱已超过", "超过整票体积", "超过整票毛重"):
            self.assertContains(page, text)

    def test_unpacked_styles_then_real_tail_and_per_axis_limits(self):
        self.design("B", 15)
        self.pack_a()
        fees = {"load-currency": "CNY", "20GP-rate": "123", "LCL-rate": "90",
                "LCL-minimum": "0", "LCL-factor": "1000"}
        page, options = self.compare(**fees)
        self.assertTrue(all(row["fee"] is None for row in options["rows"]))
        self.assertContains(page, "未装箱，暂不计费")
        self.step("pack", item="B", first=3, length=15, width=50, height=22, net=25, gross=30,
                  tail_net=12, tail_gross=14, marks="模拟", confirmed_marks="on")
        caps = {"LCL-max_length": "50", "LCL-max_width": "30", "LCL-max_height": "22", "LCL-max_gross": "14"}
        page, options = self.compare(**fees, **caps)
        self.assertEqual((options["boxes"], options["volume"], options["weight"]), (3, D(".0645"), D("34")))
        self.assertEqual(options["maxima"], (50, 30, 22, 14))
        self.assertEqual(options["rows"][3]["units"], D(".0645"))
        self.assertEqual(options["rows"][3]["fee"], "5.81")
        for key, value in zip(caps, ("49", "29", "21", "13.9")):
            with self.subTest(key=key):
                page, options = self.compare(**fees, **dict(caps, **{key: value}))
                self.assertIsNone(options["rows"][3]["fee"])
                self.assertContains(page, "超过单件")

    def test_stale_and_unauthorized_requests_cannot_run_comparison(self):
        self.pack_a()
        page, options = self.compare(revision=self.order.revision-1)
        self.assertFalse(options.get("rows"))
        self.assertContains(page, "本单已更新")
        data = dict(action="compare_loads", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.step_url("ship"), data).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(data, csrfmiddlewaretoken="")).status_code, 403)
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(data, csrfmiddlewaretoken=token)).status_code, 404)

    def test_round_after_rate_multiplication_even_at_a_recurring_half_cent(self):
        self.pack_a()
        page, options = self.compare(**{"load-currency": "USD", "LCL-factor": "168",
                                        "LCL-minimum": "0", "LCL-rate": "10.542"})
        # 20 kg * 10.542 / 168 = 1.255 exactly.
        self.assertEqual(options["rows"][3]["fee"], "1.26")
        self.assertContains(page, "1.26 USD")

    def test_sub_micro_units_never_display_as_zero_and_currency_cannot_be_ambiguous(self):
        self.step("pack", item="A", first=1, length=".01", width=".01", height=".01",
                  net=".000001", gross=".000001", marks="模拟", confirmed_marks="on")
        rates = {"LCL-factor": "1000000", "LCL-minimum": "0", "LCL-rate": "10"}
        page, options = self.compare(**rates, **{"load-currency": "USD"})
        self.assertEqual(options["rows"][3]["units"], D("2e-12"))
        self.assertContains(page, "不足 0.000001 计费吨")
        self.assertContains(page, "不足 0.01 USD")
        page, options = self.compare(**rates, **{"load-currency": ["USD", "CNY"]})
        self.assertFalse(options.get("rows"))
        self.assertContains(page, "请勿重复提交")

    def test_no_packs_and_limited_task_cannot_access_owner_comparison(self):
        from django.contrib.auth import get_user_model
        self.assertNotContains(self.client.get(self.url), "compare_loads")
        data = dict(action="compare_loads", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        member = get_user_model().objects.create_user(username="load-options-member")
        self.step("assign", member=member.username, duty="design", method="分配")
        self.pack_a()
        staff = flow.fixtures.EmailVerifiedClient()
        staff.force_login(member)
        target = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=design"
        self.assertNotContains(staff.get(target), "compare_loads")
        self.assertEqual(staff.post(target, dict(action="compare_loads", revision=self.order.revision)).status_code,
                         403)

    def test_sample_door_heights_and_quoted_limits_are_distinct(self):
        self.step("pack", item="A", first=1, length=500, width=220, height=230, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        page, options = self.compare(**{"load-currency": "CAD", "20GP-rate": "42", "40GP-rate": "63",
                                        "40HQ-rate": "78", "LCL-factor": "750", "LCL-minimum": "2",
                                        "LCL-max_length": "500", "LCL-max_width": "220", "LCL-max_height": "230",
                                        "LCL-max_gross": "10", "LCL-max_volume": "60", "LCL-max_weight": "21"})
        self.assertEqual([row["minimum"] for row in options["rows"][:3]], [None, None, 1])
        self.assertEqual([row["fee"] for row in options["rows"]], [None, None, "78.00", None])
        self.assertContains(page, "门宽或门高不足", count=2)
        for text in ("折算 750 kg", "最低 2 计费吨", "单件上限 500 × 220 × 230 cm",
                     "单件限重 10 kg", "整票限容 60 m³", "整票限重 21 kg"):
            self.assertContains(page, text)

    def test_saved_marks_must_match_each_carton_even_when_total_mass_agrees(self):
        from unittest.mock import patch

        self.step("design", item="A", name="缎带", request="模拟", spec="卷带", color="红",
                  qty=75, per_box=50, sample="样")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=7, gross=12,
                  tail_net=3, tail_gross=4, marks="模拟", confirmed_marks="on")
        state = flow.state(self.order)
        pack = state["packs"]["A"].details
        rates = {"load-currency": "CNY", "20GP-rate": 50, "20GP-capacity": 1, "20GP-payload": 10,
                 "LCL-max_gross": 10, "LCL-factor": 1000, "LCL-minimum": 1, "LCL-rate": 15}
        single = dict(action="check_load", revision=self.order.revision, csrfmiddlewaretoken=self.csrf,
                      capacity=1, payload=10, freight_total=100, share_by="cbm")
        with patch("enterprise_portal.trade_views.state", return_value=state):
            for row in pack["mark_rows"]:
                row["gross"] = "8"
            with self.subTest(path="single"):
                page = self.client.post(self.url, single)
                self.assertIsNone(page.context.get("load"))
                self.assertIsNone(page.context.get("freight_shares"))
                self.assertContains(page, "请核对后重试")
            with self.subTest(path="compare"):
                page, options = self.compare(**rates)
                self.assertFalse(options.get("rows"))
                self.assertContains(page, "请核对后重试")
            # Legacy packs without a saved label may use the actual full and tail weights.
            pack.pop("mark_rows")
            _, options = self.compare(**rates)
            self.assertEqual(options["maxima"][-1], 12)
            self.assertIsNone(options["rows"][0]["fee"])
            self.assertIsNone(options["rows"][3]["fee"])
            self.assertContains(self.client.post(self.url, single), "单箱已超过")

    def test_saved_revision_changes_while_loading_the_packing_list(self):
        from unittest.mock import patch

        self.pack_a()

        def concurrent_change(order):
            TradeOrder.objects.filter(pk=order.pk).update(revision=order.revision + 1)
            return flow.state(order)

        for action in ("compare_loads", "check_load"):
            with self.subTest(action=action), patch(
                    "enterprise_portal.trade_views.state", side_effect=concurrent_change):
                data = dict(action=action, revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
                if action == "check_load":
                    data.update(capacity=1, payload=20, freight_total=100, share_by="cbm")
                else:
                    data.update({"load-currency": "CNY", "20GP-rate": 100})
                page = self.client.post(self.url, data)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, data["revision"] + 1)
                self.assertIsNone(page.context.get("load"))
                self.assertIsNone(page.context.get("freight_shares"))
                self.assertFalse(page.context["load_options"].get("rows"))
                self.assertContains(page, "本单已更新")

    def test_legacy_carton_ranges_are_reconstructed_only_if_the_totals_reconcile(self):
        self.pack_a()
        from unittest.mock import patch
        state = flow.state(self.order)
        details = state["packs"]["A"].details
        details.pop("mark_rows")
        with patch("enterprise_portal.trade_views.state", return_value=state):
            _, options = self.compare()
            self.assertEqual(options["maxima"], (40, 30, 20, 10))
            details["sum_gross"] = "21"
            page, options = self.compare()
            self.assertFalse(options.get("rows"))
            self.assertContains(page, "请核对后重试")
