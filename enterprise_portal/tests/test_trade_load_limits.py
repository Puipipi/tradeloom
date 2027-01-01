"""Carton limits, direct-entry checks and exact cent conservation."""
from decimal import Decimal as D
from itertools import permutations
from unittest import TestCase

from django.core.exceptions import ValidationError
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_packing import allocate_freight, container_check
from . import test_trade_handoff as workflow


def pack(item, dims, weight, count=1):
    x, y, z = map(D, dims)
    return dict(item=item, length=str(x), width=str(y), height=str(z), boxes=count, gross=str(weight),
                cbm=str(count * x * y * z / 1000000), sum_gross=str(D(weight) * count),
                mark_rows=[dict(gross=str(weight), first=1, last=count)])


def check(rows, **values):
    spec = dict(capacity="24", payload="2000")
    spec.update(values)
    return container_check(rows, {key: D(v) for key, v in spec.items()})


class LoadLimitsTests(TestCase):
    def test_load_measurements_and_limits_show_boundary_direction(self):
        a = pack("A", (50, 40, 30), "10", 200)
        equal = check([a], capacity="12")
        self.assertEqual((equal["volume_pct"], equal["weight_pct"], equal["minimum"]), ("100.00", "100.00", 1))
        above = check([a], capacity="11.999999", payload="1999.999999")
        self.assertTrue(above["weight_over"] and above["volume_over"])
        self.assertEqual(above["minimum"], 2)
        self.assertIn("略高于", above["volume_pct"])
        self.assertIn("略高于", above["weight_pct"])
        below = check([a], capacity="12.000001", payload="2000.000001")
        self.assertFalse(below["weight_over"] or below["volume_over"])
        self.assertIn("略低于", below["volume_pct"])
        self.assertIn("略低于", below["weight_pct"])
        self.assertIn("不足", check([pack("B", (40, 30, 20), "1")], payload="25000")["weight_pct"])
        for field in ("length", "width", "height", "sum_gross", "cbm"):
            for value in ("", None, "0"):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValidationError, "装箱清单"):
                    check([{**a, field: value}])

    def test_load_whole_box_bound_counts_only_actual_full_and_partial_cartons(self):
        a = pack("A", (60, 40, 30), "13", 2)
        b = pack("B", (40, 35, 20), "14")
        trial = check([a, b], capacity="1", payload="25")
        self.assertEqual(trial["minimum"], 3)
        self.assertIn("毛重超过", trial["warnings"][0])
        self.assertEqual(check([a, b], payload="26")["minimum"], 2)
        a["mark_rows"] = [dict(gross="13", first=1, last=1), dict(gross="4", first=2, last=2)]
        a["sum_gross"] = "17"
        self.assertEqual(check([a, b], payload="25")["minimum"], 2)
        # Older single-tail pack with no mark rows: the unused full-box weight does not apply.
        b.pop("mark_rows")
        b.update(gross="40", tail_gross="14")
        self.assertFalse(check([b], payload="25")["warnings"])
        self.assertIn("单箱已超过", check([b], payload="10")["warnings"][0])

    def test_load_geometry_uses_all_feasible_upright_rotations_and_strict_half(self):
        spec = dict(capacity="14", inside_length=300, inside_width=220, inside_height=225,
                    door_width=210, door_height=210)
        a = pack("A", (165, 160, 130), "100", 2)
        b = pack("B", (180, 155, 145), "120")
        trial = check([a, b], **spec)
        self.assertEqual(trial["minimum"], 3)
        self.assertIn("各边都超过", trial["warnings"][0])
        self.assertFalse(check([pack("C", (160, 150, 130), "100", 2)], **spec)["warnings"])
        self.assertFalse(check([pack("D", (155, 120, 130), "100", 2)], **spec)["warnings"])
        self.assertEqual(check([a, b], capacity="14")["minimum"], 1)
        self.assertEqual(check([pack("A", (80, 80, 80), "1", 3)], capacity=1)["minimum"], 3)

    def test_load_single_carton_conflicts_and_turning_are_distinct(self):
        a = pack("C", (230, 100, 130), "70")
        self.assertIn("转向空间", check([a], capacity=8, inside_length=210, inside_width=240,
                                     inside_height=225, door_width=210, door_height=210)["warnings"][0])
        self.assertIn("柜内尺寸", check([a], capacity=8, inside_length=210, inside_width=210,
                                     inside_height=225)["warnings"][0])
        self.assertIn("门高不足", check([a], door_width=240, door_height=129)["warnings"][0])
        self.assertFalse(check([a], door_width=100, door_height=130)["warnings"])
        self.assertIn("单箱体积", check([a], capacity=2)["warnings"][0])

    def test_load_freight_conserves_cents_across_orders_and_does_not_display_positive_as_zero(self):
        rows = [pack("A", (50, 40, 30), "10", 200), pack("B", (40, 30, 20), "5", 20),
                pack("C", (40, 30, 20), "5", 20)]
        quantities = dict(A=30000, B=800, C=840)
        for total in map(D, ("0.00", "0.01", "0.03", "4677.00", "4700.00", "999999999999.99")):
            for basis in ("cbm", "sum_gross"):
                expected = None
                for ordered in permutations(rows):
                    shares = allocate_freight(ordered, quantities, total, basis)
                    self.assertEqual(sum(D(r["amount"]) for r in shares), total)
                    for row in shares:
                        self.assertEqual(D(row["amount"]) > 0, D(row["per_piece"]) > 0)
                    actual = {r["item"]: r["amount"] for r in shares}
                    if expected is not None:
                        self.assertEqual(actual, expected)
                    expected = actual
        tiny = allocate_freight(rows[:1], quantities, D(".01"), "cbm")[0]
        self.assertEqual(tiny["per_piece"], "0.0000003333")


class LoadFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def test_one_container_requires_exactly_one_current_revision_and_never_writes(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Load-2", customer="模拟",
                                               currency="USD", due=workflow.day(7))
        self.step("design", item="A", name="缎带", request="模拟", spec="卷带", color="红",
                  qty=50, per_box=50, sample="样")
        self.step("pack", item="A", first=1, length=60, width=40, height=30, net=12, gross=13,
                  marks="模拟", confirmed_marks="on")
        url = self.step_url("pack")
        revision = str(self.order.revision)
        before = list(self.order.steps.values_list("pk", "details"))
        panel = self.client.get(url).content.decode().split('value="check_load"', 1)[0].rsplit("<form", 1)[1]
        with self.subTest(form="rendered revision"):
            self.assertEqual(panel.count('name="revision"'), 1)
            self.assertIn(f'type="hidden" name="revision" value="{revision}"', panel)
        fields = dict(action="check_load", capacity="1", payload="25", csrfmiddlewaretoken=self.csrf,
                      freight_total="12.34", share_by="sum_gross")
        for value in (None, "", "invalid", "0" + revision, "+" + revision, revision + " "):
            with self.subTest(revision=value):
                data = fields if value is None else dict(fields, revision=value)
                page = self.client.post(url, data)
                self.assertIsNone(page.context.get("load"))
                self.assertIsNone(page.context.get("freight_shares"))
                self.assertContains(page, "请核对当前装箱清单后重新试算")
        for values in ([revision, revision], ["1", revision]):
            with self.subTest(repeated=values):
                page = self.client.post(url + "&next=/unused-query-target/",
                                        dict(fields, revision=values, return_to="/unused-post-target/"))
                self.assertContains(page, "版本号重复", status_code=403)
                self.assertNotContains(page, "整批费用分摊", status_code=403)
                self.assertNotContains(page, "unused-", status_code=403)
                self.assertNotContains(page, "12.34", status_code=403)
                self.assertContains(page, f'<a class="tl-home" href="{url}">← 返回装箱清单</a>',
                                    html=True, status_code=403)
                self.assertContains(self.client.get(url), 'value="check_load"')
        valid = self.client.post(url, dict(fields, revision=revision))
        self.assertContains(valid, "整批费用分摊 · 12.34 元")
        self.order.refresh_from_db()
        self.assertEqual(str(self.order.revision), revision)
        self.assertEqual(list(self.order.steps.values_list("pk", "details")), before)

    def test_load_owner_mixed_pack_preview_and_missing_dimensions(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Load", customer="模拟",
                                               currency="USD", due=workflow.day(7))
        for item, qty in [("A", 100), ("B", 50)]:
            self.step("design", item=item, name="缎带", request="模拟", spec="卷带", color="红",
                      qty=qty, per_box=50, sample="样")
        self.step("pack", item="A", first=1, length=60, width=40, height=30, net=12, gross=13,
                  marks="模拟", confirmed_marks="on")
        self.step("pack", item="B", first=3, length=40, width=35, height=20, net=12, gross=14,
                  marks="模拟", confirmed_marks="on")
        saved = self.order.revision
        url = self.step_url("pack")
        data = dict(action="check_load", revision=saved, capacity="1", payload="25", csrfmiddlewaretoken=self.csrf,
                    freight_total="0.01", share_by="sum_gross")
        for changes in (dict(inside_length="200"), dict(door_width=100), dict(capacity=""), dict(payload=0),
                        dict(freight_total="0.012"), dict(inside_length=50, inside_width=50, inside_height=50)):
            page = self.client.post(url, dict(data, **changes))
            self.assertTrue(page.context["container_form"].errors)
            self.assertNotIn("load", page.context)
            self.assertNotIn("freight_shares", page.context)
        page = self.client.post(url, data)
        self.assertContains(page, "至少需要 3 柜")
        self.assertContains(page, "实际混装仍需核实")
        self.assertContains(page, "未核对柜内尺寸")
        self.assertContains(page, "未核对柜门")
        self.assertEqual([r["amount"] for r in page.context["freight_shares"]], ["0.01", "0.00"])
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(url, dict(data, csrfmiddlewaretoken=token)).status_code, 404)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, saved)
