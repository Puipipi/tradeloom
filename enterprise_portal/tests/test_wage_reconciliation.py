from datetime import date
from decimal import Decimal
from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures


class WageReconciliationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="Synthetic", customer="模拟",
                                               currency="USD", due=date(2026, 1, 12))
        self.url = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=report&wages=1"
        self.plan = TradeStep.objects.create(order=self.order, actor=self.owner, kind="plan",
                                             details=dict(item="A", process="卷带"))

    def report(self, when="2025-12-29", hours="0.125", good=3):
        return TradeStep.objects.create(order=self.order, actor=self.owner, kind="report",
                                        details=dict(plan=str(self.plan.pk), day=when, operator="模拟记录人",
                                                     hours=hours, good=good, bad=2))

    def submit(self, row, method="按人时", rate="4.04", **changes):
        self.order.refresh_from_db()
        fields = dict(action="work_rate", report_id=str(row.pk), method=method, wage_rate=rate,
                      payee="样例班组", shift="早班", evidence="模拟依据", confirm="on",
                      revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        return self.client.post(self.url, fields | changes)

    def tearDown(self):
        self.assertFalse(TradeStep.objects.filter(kind="payment").exists())
        super().tearDown()

    def test_two_workstations_with_the_same_operation_can_be_told_apart(self):
        rows = []
        for seq, station in ((1, "一号机"), (2, "二号机")):
            self.plan = self.order.steps.create(actor=self.owner, kind="plan", details={
                "item": "A", "process": "卷带", "station": station, "sequence": seq})
            row = self.report(hours="2", good=40)
            rows.append((str(row.pk), f"{seq} 卷带 · {station}"))
            self.assertEqual(self.submit(row, rate=str(10 * seq)).status_code, 302)
        legacy = self.order.steps.create(actor=self.owner, kind="plan", details={"item": "B", "process": "旧工序"})
        self.plan = legacy
        old = self.report()
        page = self.client.get(self.url)
        labels = dict(page.context["form"].fields["report_id"].choices)
        scopes = dict(page.context["benchmark_form"].fields["scope"].choices)
        lines = list(page.context["lines"])
        for pos, (key, expected) in enumerate(rows):
            with self.subTest(workstation=pos):
                self.assertIn(expected, labels[key])
                self.assertIn(expected, lines[pos]["label"])
                self.assertIn(expected, scopes[key])
        self.assertIn("B 旧工序 · 模拟记录人", labels[str(old.pk)])
        self.assertEqual(page.context["subtotal"], Decimal("60.00"))
        self.assertEqual(page.context["remaining"], 1)

    def test_mixed_quantities_round_individually_and_group_by_production_week(self):
        sun = self.report("2025-12-28")
        mon = self.report()
        thu = self.report("2026-01-01")
        pending = self.report("2026-01-02")
        self.assertEqual(self.submit(sun).status_code, 302)
        self.assertEqual(self.submit(mon).status_code, 302)
        self.assertEqual(self.submit(thu, "按合格件", "0.035", shift="晚班").status_code, 302)
        page = self.client.get(self.url)
        self.assertContains(page, "1 份日报待核对")
        self.assertContains(page, f"#{pending.pk}")
        self.assertEqual(page.context["subtotal"], Decimal("1.13"))
        self.assertEqual(page.context["weekly"], [
            ((date(2025, 12, 22), "样例班组"), Decimal("0.51")),
            ((date(2025, 12, 29), "样例班组"), Decimal("0.62"))])
        self.assertEqual([row[0][2:] for row in page.context["daily"]],
                         [("早班", "按人时"), ("早班", "按人时"), ("晚班", "按合格件")])
        self.assertEqual([row.details["quantity"] for row in self.order.steps.filter(kind="work_rate")],
                         ["0.125", "0.125", "3"])

    def test_payee_and_method_correction_replace_only_one_rate_and_reject_stale_edits(self):
        first, second = self.report(), self.report()
        self.assertEqual(self.submit(first).status_code, 302)
        self.assertEqual(self.submit(second).status_code, 302)
        self.assertContains(self.submit(first, rate="8", revision=1), "请刷新")
        self.assertEqual(self.submit(first, "按合格件", "0.335", payee="复核班组", shift="晚班",
                                     evidence="改用计件").status_code, 302)
        page = self.client.get(self.url)
        self.assertContains(page, "第 2 版")
        self.assertContains(page, "改用计件")
        self.assertEqual(page.context["subtotal"], Decimal("1.52"))
        self.assertEqual(dict(page.context["weekly"]), {
            (date(2025, 12, 29), "样例班组"): Decimal("0.51"),
            (date(2025, 12, 29), "复核班组"): Decimal("1.01")})
        self.assertEqual(self.order.steps.filter(kind="work_rate").count(), 3)
        first.refresh_from_db()
        self.assertEqual(first.details["operator"], "模拟记录人")

    def test_incomplete_or_invalid_rate_is_pending_not_a_zero_estimate(self):
        row = self.report()
        for changes in (dict(rate=""), dict(rate="0"), dict(rate="-1"), dict(rate="1.0000001"),
                        dict(rate="NaN"), dict(method="按不良件"), dict(evidence=" "), dict(confirm=""),
                        dict(shift=""), dict(payee=""), dict(report_id=str(self.plan.pk))):
            with self.subTest(changes=changes):
                page = self.submit(row, **changes)
                self.assertTrue(page.context["form"].errors)
                self.assertEqual(page.context["remaining"], 1)
                self.assertEqual(page.context["weekly"], [])
                self.assertEqual(page.context["daily"], [])
        self.assertFalse(self.order.steps.filter(kind="work_rate").exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, 0)

    def test_zero_good_output_and_small_rates_are_distinct_from_missing(self):
        first = self.report(good=0)
        second = self.report(good=5000)
        self.assertEqual(self.submit(first, "按合格件", "9").status_code, 302)
        self.assertEqual(self.submit(second, "按合格件", "0.000001").status_code, 302)
        page = self.client.get(self.url)
        self.assertEqual(page.context["remaining"], 0)
        self.assertEqual(page.context["subtotal"], Decimal("0.01"))
        self.assertEqual(len(page.context["daily"]), 1)
        self.assertEqual([r.details["amount"] for r in self.order.steps.filter(kind="work_rate")],
                         ["0.00", "0.01"])
