"""Actual report form posts, synthetic order data only."""
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state, usage_comparison
from . import test_trade_handoff as flow

day = flow.day


class MaterialReportTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    pricing_case = flow.TradeHandoffTests.pricing_case

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def receipt(self, code, lot, amount=100, **updates):
        fields = dict(material=code, movement="到货验收", day=day(-2), amount=amount, bad=0, location="仓",
                      note="PRIVATE-STOCK", lot=lot, lot_units=10, draw_pct=10, drawn=1, failed=0,
                      allowed_bad=0, inspection_rule="复核")
        return self.step("stock", **(fields | updates))

    def movement(self, code, amount, movement="生产领料", reject="", **changes):
        fields = dict(material=code, day=day(-1), movement=movement, amount=amount, bad=0, location="仓", note="出入")
        return self.step("stock", reject, **(fields | changes))

    def prepare(self, *, ambiguous=False, single=False, quote=True, issue_day=None):
        cost = self.pricing_case()
        if quote:
            offer = self.step("offer", item="A", vendor="PRIVATE-VENDOR", position="备选", reference="模拟",
                              unit="码", price=6, tax="含税含运", moq=1, need=103, lead=2, quality="稳定", priority="价格")
            self.estimate = self.step("cost", source="供应商实报", offer=offer.pk, **(cost | dict(usage=1, loss=3)))
        self.step("design", item="B", name="异款", request="模拟", spec="品检", color="蓝", qty=10, per_box=5, sample="样")
        for i, (item, code, unit, usage) in enumerate([
            ("A", "M", "码", 1), ("A", "N", "码" if ambiguous else "克", 1 if ambiguous else 2), ("B", "B1", "码", 1)
        ], 1):
            if single and code == "N":
                continue
            self.step("material", item=item, material=code, category="标准件" if code == "M" else "包装材料",
                      spare=0, vendor="PRIVATE-VENDOR", name=code, purchase="P", tax="含税", arrival=day(-2),
                      sequence=i, checks="对样", unit=unit, usage=usage, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.lot = self.receipt("M", "R1", 60, bad=2)
        self.receipt("M", "R2", 80)
        self.movement("M", 120, day=issue_day or day(-1))
        if not single:
            self.receipt("N", "R1", 220)
            self.movement("N", 200)
        self.receipt("B1", "R1", 10)
        self.movement("B1", 10)
        self.plans = [
            self.step("plan", item="A", process=name, station="机", operator="班", start=day(),
                      task_sample="样", machines=1, workers=1, rate=100, sequence=n)
            for n, name in enumerate(["卷带"] if single else ["卷带", "贴标"], 1)
        ]

    def fields(self, **updates):
        data = dict(plan=str(self.plans[0].pk), day=day(), operator="甲班", hours=1, good=20, bad=1, used=21,
                    waste=1, usage_material="M", usage_unit="码", usage_lot="R1", usage_confirm="on")
        return data | updates

    def card(self, tab="report"):
        response = self.client.get(self.step_url(tab))
        self.assertEqual(response.status_code, 200)
        return response.content.decode().split("<h2>实际耗料与报价预留</h2>", 1)[1].split("</section>", 1)[0]

    def test_multiple_materials_one_output_distinct_lots_and_quantity_bases(self):
        self.prepare()
        page = self.client.get(self.step_url("report"))
        self.assertContains(page, 'name="usage_material"')
        self.assertContains(page, "本次新增领用")
        before = state(self.order)
        rec = self.step("report", **self.fields(usage_other="N | 克 | R1 | 41 | 1"))
        self.assertEqual([(d["material"], d["unit"], d["lot"]) for d in rec.details["usage_rows"]],
                         [("M", "码", "R1"), ("N", "克", "R1")])
        self.assertEqual(rec.details["usage_rows"][0]["receipt"], str(self.lot.pk))
        self.step("report", **self.fields(usage_lot="R2", used=20, waste=0))
        saved = state(self.order)
        self.assertEqual(saved["plans"][str(self.plans[0].pk)].done, 40)
        self.assertEqual(saved["daily"][0][4], "40")
        self.assertEqual(saved["daily"][0][-1], "分批核对")
        self.assertEqual(saved["weekly"][0][-1], "分批核对")
        self.assertEqual([m.issued for m in saved["materials"].values()], [m.issued for m in before["materials"].values()])
        version = self.order.revision
        for tab in ("report", "plan"):
            card = self.card(tab)
            self.assertIn("M · 批号 R1", card)
            self.assertIn("M · 批号 R2", card)
            self.assertIn("N · 批号 R1", card)
            self.assertIn("投入 21 码，报废 1 码，报废占投入 4.8%", card)
            self.assertIn("投入 41 克，报废 1 克，报废占投入 2.4%", card)
            self.assertIn(f"测算 #{self.estimate.pk}", card)
            self.assertIn("标准 20 码，报价预留 0.6 码（标准的 3%）", card)
            self.assertIn("报废高于预留 0.4 码", card)
            self.assertIn("报废占标准 5.0%", card)
            self.assertIn(f"日报 #{rec.pk}", card)
            self.assertIn("投入高于标准加预留 0.4 码", card)
            self.assertIn("报废低于预留 0.6 码", card)
            self.assertIn("报价依据待核对", card)
            for wrong in ("未分配投入 21", "PRIVATE-VENDOR", "PRIVATE-STOCK", "投入 62", "标准 40 码，报价预留"):
                self.assertNotIn(wrong, card)
        with self.assertNumQueries(0):
            self.assertTrue(list(usage_comparison(saved)))
        self.order.refresh_from_db()
        self.assertEqual(version, self.order.revision)

    def test_no_partial_guessed_mismatched_duplicate_or_held_batch(self):
        self.prepare()
        self.receipt("M", "H", amount=15, failed=1)
        self.receipt("M", "LATE", amount=10, day=day())
        for changes in (dict(usage_material=""), dict(usage_lot=""), dict(usage_unit=""), dict(usage_confirm=""),
                        dict(usage_confirm="no"), dict(usage_checked="1"), dict(usage_rows="forged"),
                        dict(usage_unit="米"), dict(usage_material="B1"), dict(usage_lot="missing"), dict(usage_lot="H"),
                        dict(usage_lot="LATE"), dict(day=day(-3)), dict(usage_lot=["H", "R1"]),
                        dict(usage_other="N|克|R1|bad|1"), dict(usage_other="N|克|R1|1|2"),
                        dict(usage_other="M|码|R2|10|0"), dict(usage_other="N|码|R1|3|0"),
                        dict(usage_other="N|克|missing|1|0"), dict(usage_other="N|克|R1|1|NaN")):
            with self.subTest(changes=changes):
                self.step("report", "用料归属", **self.fields(**changes))
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        self.receipt("M", "H", amount=15, failed=0)
        self.movement("M", 15)
        self.step("report", **self.fields(usage_lot="H", used=10, good=10, waste=0))

    def test_accepted_and_issued_bounds_across_reports_and_return(self):
        self.prepare()
        self.step("report", **self.fields(good=50, used=58, waste=8))
        self.step("report", "用料归属", **self.fields(good=1, used=1, waste=0, usage_reason="不覆盖"))
        self.step("report", "用料归属", **self.fields(usage_lot="R2", good=40, used=63))
        self.movement("M", 63, "余料退库", "已归属投入", return_basis="不覆盖")
        self.movement("M", 62, "余料退库")
        self.assertEqual(state(self.order)["materials"]["M"].issued, Decimal(58))

    def prepare_dated_return(self):
        self.prepare()
        self.step("report", **self.fields(day=day(-1), good=50, used=58, waste=8))
        self.movement("M", 10, day=day())

    def test_backdated_return_cannot_borrow_todays_issue(self):
        self.prepare_dated_return()
        self.movement("M", 63, "余料退库", "退库日期", return_basis="不覆盖")
        self.movement("M", 62, "余料退库")
        self.movement("M", 1, "余料退库", "退库日期")
        self.movement("M", 10, "余料退库", day=day())
        self.assertEqual(state(self.order)["materials"]["M"].issued, Decimal(58))

    def test_return_cannot_leave_an_intervening_day_short(self):
        self.prepare(issue_day=day(-2))
        self.step("report", **self.fields(day=day(-1), good=50, used=58, waste=8))
        self.movement("M", 10, day=day())
        # Both the return day (57 left) and today (9 left) appear fine.
        self.movement("M", 63, "余料退库", "退库日期", day=day(-2))
        self.movement("M", 62, "余料退库", day=day(-2))

    def test_explained_earlier_difference_does_not_block_a_covered_later_return(self):
        self.prepare(single=True)
        self.step("report", plan=self.plans[0].pk, day=day(-1), operator="甲班", hours=1,
                  good=100, bad=0, used=121, waste=21, usage_reason="补录领料")
        self.movement("M", 10, day=day())
        self.movement("M", 9, "余料退库", day=day())
        self.assertEqual(state(self.order)["materials"]["M"].issued, Decimal(121))

    def test_return_requires_dates_for_related_issues_and_usage(self):
        from datetime import date
        from types import SimpleNamespace
        from enterprise_portal.trade_report_materials import return_covered
        data = dict(day=date(2025, 6, 1), amount=Decimal(2), material="M")
        stock = [SimpleNamespace(details=dict(material="M", movement="生产领料", amount="12"))]
        self.assertFalse(return_covered(stock, data, []))
        stock[0].details["day"] = data["day"].isoformat()
        self.assertFalse(return_covered(stock, data, [(None, Decimal(2))]))
        self.assertTrue(return_covered(stock, data, [(data["day"].isoformat(), Decimal(10))]))

    def test_today_return_can_use_todays_issue(self):
        self.prepare_dated_return()
        self.movement("M", 72, "余料退库", day=day())
        self.assertEqual(state(self.order)["materials"]["M"].issued, Decimal(58))

    def test_unlinked_single_stage_return_still_reserves_actual_use_by_day(self):
        self.prepare(single=True)
        self.step("report", plan=self.plans[0].pk, day=day(-1), operator="甲班", hours=1,
                  good=50, bad=0, used=58, waste=8)
        self.movement("M", 10, day=day())
        self.movement("M", 63, "余料退库", "退库日期")
        self.movement("M", 62, "余料退库")

    def test_two_new_lots_cannot_each_use_the_same_small_release(self):
        self.prepare()
        self.receipt("M", "NEW-A", amount=12)
        self.receipt("M", "NEW-B", amount=12)
        self.movement("M", 6)
        self.step("report", **self.fields(good=4, used=4, waste=0, usage_lot="NEW-A"))
        self.step("report", "用料归属", **self.fields(good=4, used=4, waste=0, usage_lot="NEW-B"))
        self.step("report", **self.fields(good=2, used=2, waste=0, usage_lot="NEW-B"))

    def test_two_new_lots_cannot_use_an_issue_after_both_reports(self):
        self.prepare()
        self.receipt("M", "NEW-A", amount=12)
        self.receipt("M", "NEW-B", amount=12)
        self.movement("M", 6, day=day(-1))
        self.movement("M", 6, day=day())
        first_day = dict(day=day(-1), good=4, used=4, waste=0)
        self.step("report", **self.fields(**first_day, usage_lot="NEW-A"))
        self.step("report", "用料归属", **self.fields(**first_day, usage_lot="NEW-B"))
        self.step("report", **self.fields(good=4, used=4, waste=0, usage_lot="NEW-B"))

    def test_earlier_report_can_follow_later_entry_without_borrowing_future_stock(self):
        self.prepare()
        self.receipt("M", "NEW", amount=30, day=day(-1))
        self.movement("M", 5, day=day(-1))
        self.movement("M", 20, day=day())
        self.step("report", **self.fields(good=20, used=20, waste=0, usage_lot="NEW"))
        self.step("report", **self.fields(day=day(-1), good=5, used=5, waste=0, usage_lot="NEW"))
        self.step("report", "用料归属", **self.fields(day=day(-1), good=1, used=1, waste=0, usage_lot="NEW"))
        self.assertIn("投入 25 码，报废 0 码", self.card())

    def test_reports_on_one_lot_sum_only_that_process_and_preserve_fractional_quantities(self):
        self.prepare()
        self.step("report", **self.fields(used="20.000001", waste="0.000001"))
        self.step("report", **self.fields(used="20.000002", waste="0.000002"))
        card = self.card()
        self.assertIn("投入 40.000003 码，报废 0.000003 码", card)
        self.assertIn("标准 40 码，报价预留 1.2 码", card)
        self.assertEqual(card.count("M · 批号 R1"), 1)

    def test_legacy_unlinked_and_repeated_process_are_never_pooled_or_repriced(self):
        self.prepare()
        old = self.step("report", plan=self.plans[0].pk, day=day(), operator="甲班", hours=1,
                        good=10, bad=0, used=8, waste=2)
        self.step("report", **self.fields())
        self.step("report", **self.fields(plan=str(self.plans[1].pk), used=22, waste=2))
        card = self.card()
        self.assertIn("未分配投入 8，报废 2", card)
        self.assertIn("投入 21 码", card)
        self.assertIn("投入 22 码", card)
        self.assertNotIn("投入 43 码", card)
        self.assertNotIn("报价预留 0.6", card)
        self.assertIn("跨工序", card)
        old.refresh_from_db()
        self.assertNotIn("usage_rows", old.details)

    def test_no_ambiguous_quote_or_division_by_zero(self):
        self.prepare(ambiguous=True)
        self.step("report", **self.fields(good=0, bad=1, used=0, waste=0))
        self.step("report", **self.fields(usage_lot="R2"))
        card = self.card()
        self.assertIn("报废占投入待核对", card)
        self.assertIn("报价依据待核对", card)
        self.assertNotIn("报价预留 0.6", card)
        self.assertNotIn("报废占投入 0.0%", card)

    def test_tagged_single_case_preserves_unattributed_history(self):
        self.prepare(single=True, quote=False)
        self.step("report", plan=self.plans[0].pk, day=day(), operator="甲班", hours=1,
                  good=10, bad=0, used=10, waste=0)
        self.step("report", **self.fields())
        card = self.card()
        self.assertIn("未分配投入 10", card)
        self.assertIn("投入 21 码", card)
        self.assertIn("报价依据待核对", card)
        self.assertNotIn("投入 31 码", card)

    def test_mismatched_or_unusable_estimate_stays_unknown_without_fallback(self):
        self.prepare()
        self.step("report", **self.fields())
        for group, updates in (("cost", {"loss": None}), ("cost", {"loss": "bad"}),
                               ("cost", {"usage": "2"}), ("offer", {"vendor": "DIFFERENT"}),
                               ("offer", {"unit": "米"}), ("offer", {"item": "B"})):
            with self.subTest(group=group, updates=updates):
                snapshot = state(self.order)
                snapshot["groups"][group][-1].details.update(updates)
                text = "".join(result for _, result in usage_comparison(snapshot))
                self.assertIn("报价依据待核对", text)
                self.assertNotIn("报价预留 0.6", text)
        self.assertIn("报价预留 0.6", self.card())

    def test_scoped_worker_can_report_but_not_read_quotes_or_bypass_stale_or_revoked_access(self):
        self.prepare()
        worker = get_user_model().objects.create_user(username="report-synthetic")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.step("assign", member=worker.username, duty="report", method="分配")
        args = self.fields(revision=self.order.revision)
        for value in ("PRIVATE-VENDOR", "PRIVATE-STOCK", "实际耗料与报价预留", "R1</option>"):
            self.assertNotContains(staff.get(url), value)
        self.assertEqual(staff.post(url, args).status_code, 302)
        rec = TradeStep.objects.get(order=self.order, kind="report")
        self.assertEqual(rec.actor_id, worker.pk)
        self.assertIn("usage_rows", rec.details)
        self.assertEqual(rec.details["usage_rows"][0]["unit"], "码")
        self.assertContains(staff.get(url), "M · 批号 R1 · 投入 21 码，报废 1 码")
        self.assertNotContains(staff.get(url), "报价预留 0.6")
        self.assertContains(staff.post(url, args), "本单已更新")
        self.order.refresh_from_db()
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(self.step_url("report")).status_code, 404)
        self.step("assign", member=worker.username, duty="report", method="撤回")
        self.assertEqual(staff.post(url, args | dict(revision=self.order.revision)).status_code, 403)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
