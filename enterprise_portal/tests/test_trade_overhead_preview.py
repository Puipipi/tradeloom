"""Owner mixed-shipment overhead trial through the costing page."""
from decimal import Decimal as D

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class OverheadPreviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Mixed", customer="模拟",
                                               currency="USD", due=flow.day(7))
        self.url = self.step_url("cost")
        # Reverse input order to check deterministic handling of a tied fractional cent.
        self.b = self.design("B", 50, 40)
        self.a = self.design("A", 100, 50)

    def design(self, item, qty, per_box):
        return self.step("design", item=item, name="缎带", request="模拟", spec="卷带", color="红",
                         qty=qty, per_box=per_box, sample="样")

    def values(self, **changes):
        fields = dict(currency="CNY", rent="10.01", rent_by="pieces", freight="20.01", freight_by="boxes",
                      customs="3.00", customs_by="pieces", total="33.02")
        fields.update(changes)
        return dict(action="split_overhead", revision=self.order.revision, csrfmiddlewaretoken=self.csrf,
                    **{"pool-" + key: value for key, value in fields.items()})

    def preview(self, **changes):
        before = self.order.revision, list(self.order.steps.values_list("pk", "details"))
        page = self.client.post(self.url, self.values(**changes))
        self.order.refresh_from_db()
        self.assertEqual(before, (self.order.revision, list(self.order.steps.values_list("pk", "details"))))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].is_bound)
        self.assertFalse(page.context["price_trial_form"].is_bound)
        self.assertFalse(page.context["purchase_tax_form"].is_bound)
        return page

    def test_preview_before_packing_reconciles_each_category_and_counts_partial_cartons(self):
        page = self.preview()
        result = page.context["overhead"]
        self.assertEqual([(r["item"], r["qty"], r["boxes"], r["rent"], r["freight"], r["customs"],
                           r["total"], r["per_piece"]) for r in result["rows"]], [
            ("A", 100, 2, "6.67", "10.01", "2.00", "18.68", "0.1868"),
            ("B", 50, 2, "3.34", "10.00", "1.00", "14.34", "0.2868"),
        ])
        for text in ("整批费用按款试算", "33.02", "18.68", "14.34", "0.1868", "不修改报价"):
            self.assertContains(page, text)
        fresh = self.client.get(self.url)
        self.assertContains(fresh, 'value="split_overhead"')
        self.assertNotIn("overhead", fresh.context)

    def test_planned_volume_uses_every_carton_and_rejects_mixed_or_missing_units(self):
        plans = {f"cbm_{self.a.pk}": ".03", f"cbm_{self.b.pk}": ".09"}
        page = self.preview(freight_by="cbm", customs_by="cbm", **plans)
        result = page.context["overhead"]
        first, second = result["rows"]
        self.assertEqual((result["qty"], result["boxes"], result["cbm"]), (150, 4, D(".24")))
        self.assertEqual((first["cbm"], first["freight"], first["customs"]), (D(".06"), "5.00", "0.75"))
        self.assertEqual((second["cbm"], second["freight"], second["customs"]), (D(".18"), "15.01", "2.25"))
        for text in ("单箱体积", "预计体积（m³）", "0.06", "0.18", "0.24", "15.01"):
            self.assertContains(page, text)
        for changes in (
                plans, dict(plans, freight_by="kg"), dict(plans, customs_by="cbm", currency="USD"),
                {"freight_by": "cbm", f"cbm_{self.a.pk}": ".03"},
                {"freight_by": "cbm", **plans, f"cbm_{self.a.pk}": "25 kg"},
                {"freight_by": "cbm", **plans, f"cbm_{self.b.pk}": "0"},
                {"freight_by": "cbm", **plans, f"cbm_{self.b.pk}": "-1"},
                {"freight_by": "cbm", **plans, "cbm_unknown": "1"}):
            with self.subTest(changes=changes):
                bad = self.preview(**changes)
                self.assertNotIn("overhead", bad.context)
                self.assertTrue(bad.context["overhead_form"].errors)

    def test_invalid_and_duplicate_amounts_never_allocate_or_round_away_a_mismatch(self):
        for changes in (dict(rent=""), dict(customs="0.001"), dict(freight="-0.01"), dict(rent="NaN"),
                        dict(total="33.01"), dict(total="33.025"), dict(total=""), dict(currency=""),
                        dict(rent_by=""), dict(freight_by=["cbm", "boxes"]), dict(currency=["EUR", "CNY"]),
                        dict(customs=["70.03", "3"]), dict(freight="1000000000", total="1000000013.01")):
            with self.subTest(changes=changes):
                bad = self.preview(**changes)
                self.assertTrue(bad.context["overhead_form"].errors)
                self.assertNotIn("overhead", bad.context)
        zero = self.preview(rent=0, freight=0, customs=0, total=0)
        self.assertEqual([row["total"] for row in zero.context["overhead"]["rows"]], ["0.00", "0.00"])

    def test_cannot_use_missing_or_inconsistent_stored_pack_sizes(self):
        from unittest.mock import patch
        state = flow.state(self.order)
        for changes in (dict(per_box=0), dict(per_box=-1), dict(qty=0), dict(qty="4.5"), dict(qty=None)):
            with self.subTest(changes=changes), patch("enterprise_portal.trade_views.state", return_value=state):
                state["items"]["A"].details = dict(self.a.details, **changes)
                bad = self.preview()
                self.assertNotIn("overhead", bad.context)
                self.assertContains(bad, "核对各款件数与每箱件数")

    def test_owner_revision_and_route_guards_and_no_automatic_quote_changes(self):
        from django.contrib.auth import get_user_model
        data = self.values()
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(data, csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(data, csrfmiddlewaretoken="")).status_code, 403)
        self.assertEqual(self.client.post(self.step_url("pack"), data).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(data, action=["split_overhead", "price_trial"])).status_code,
                         403)
        member = get_user_model().objects.create_user(username="overhead-member")
        self.step("assign", member=member.username, duty="design", method="分配")
        staff = flow.fixtures.EmailVerifiedClient()
        staff.force_login(member)
        target = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=design"
        self.assertNotContains(staff.get(target), "split_overhead")
        self.assertEqual(staff.post(target, self.values()).status_code, 403)
        stale = self.client.post(self.url, data)
        self.assertContains(stale, "本单已更新")
        self.assertNotIn("overhead", stale.context)
        self.order = TradeOrder.objects.create(owner=self.owner, number="Single", customer="模拟",
                                               currency="USD", due=flow.day(7))
        self.design("A", 100, 50)
        target = self.step_url("cost")
        self.assertNotContains(self.client.get(target), "split_overhead")
        self.assertEqual(self.client.post(target, self.values()).status_code, 403)

    def test_explicit_manual_use_in_existing_cost_flow_counts_shares_exactly_once(self):
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        offer = self.step("offer", item="A", vendor="模拟", position="备选", reference="模拟", unit="码",
                          price=2, tax="含税含运", moq=1, need=100, lead=2, quality="稳定", priority="价格")
        page = self.preview()
        row = page.context["overhead"]["rows"][0]
        self.assertFalse(self.order.steps.filter(kind="cost").exists())
        for name in ("rent", "freight", "customs"):
            self.assertIsNone(page.context["form"][name].value())
        cost = self.step("cost", item="A", offer=offer.pk, source="供应商实报", usage=1, loss=0, tube=0,
                         disc=0, bag=0, carton=0, other=0, rent=row["rent"], freight=row["freight"],
                         customs=row["customs"], margin=20, exchange=7, basis="模拟")
        # Material 2, labor 0.1, allocated 18.68 / 100.
        self.assertEqual(D(cost.details["cost_cny"]), D("2.2868"))
        self.preview(rent="120.01", total="143.02")
        self.assertEqual(self.order.steps.filter(kind="cost").count(), 1)
        cost.refresh_from_db()
        self.assertEqual(D(cost.details["cost_cny"]), D("2.2868"))

    def test_one_cent_large_order_and_submitted_piece_counts_cannot_override_order(self):
        self.design("A", 99999999, 1)
        page = self.preview(rent="0.01", freight="0", customs="0", total="0.01")
        a, b = page.context["overhead"]["rows"]
        self.assertEqual((a["qty"], a["rent"], b["rent"]), (99999999, "0.01", "0.00"))
        self.assertEqual(a["per_piece"], "0.0000000001")
        self.assertContains(page, "0.0000000001")
        bad = self.preview(qty=1, per_box=1)
        self.assertNotIn("overhead", bad.context)
