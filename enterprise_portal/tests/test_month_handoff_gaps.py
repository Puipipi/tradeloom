"""Read owner downloads, including source row references and opt-in boundaries."""
from datetime import date, timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class MonthHandoffGapTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("handoff-owner")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-shipping")
        self.fields = dict(action="month_book", month="2026-03")

    def order(self, number, currency="CNY", owner=None, due=date(2026, 3, 31)):
        return TradeOrder.objects.create(owner=owner or self.owner, number=number,
                                         currency=currency, customer="样例", due=due)

    def record(self, order, kind, day="2026-03-01", **details):
        return order.steps.create(actor=order.owner, kind=kind, details=dict(details, day=day))

    def download(self, **changes):
        response = self.client.post(self.url, self.fields | changes)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return load_workbook(BytesIO(response.content))

    def checks(self, book, scope="资料缺项"):
        return [row for row in book["核对说明"].values if row[1] == scope]

    def test_month_saved_wage_without_optional_proof_points_to_original_payment(self):
        today = timezone.localdate()
        order = self.order("LABOUR", due=today + timedelta(days=5))
        contract = dict(contract="C", amount=1000, deposit=0, balance_date=order.due, terms="模拟")
        payment = dict(direction="实际支出", day=today, amount=50, ref="0007", note="模拟", expense_type="工资")
        for base, tab, fields in [(reverse("enterprise-trade-operations"), "contract", contract),
                                  (self.url, "payment", payment)]:
            saved = self.client.post(f"{base}?order={order.pk}&tab={tab}", dict(fields, revision=order.revision))
            self.assertEqual(saved.status_code, 302)
            order.refresh_from_db()
        month = today.strftime("%Y-%m")
        book = self.download(month=month)
        self.assertEqual(list(book["按币种汇总"].values)[1:], [(month, "CNY", 0, 0, 50, -50)])
        self.assertEqual(book["工资及装柜劳务"]["F2"].value, "0007")
        self.assertEqual(self.checks(book), [
            (month, "资料缺项", "未填凭证位置、工资分项", str(today), "LABOUR", "收支流水", 2, "CNY")])
        notes = book["核对说明"]
        self.assertEqual(notes.auto_filter.ref, notes.dimensions)
        self.assertContains(self.client.get(self.url), "资料缺项")

    def test_month_incomplete_payment_keeps_totals_and_isolated_rows(self):
        order = self.order("=1+1")
        self.record(order, "payment", direction="客户到账", amount="100", ref="01", note="测试")
        self.record(order, "payment", direction="客户退款", amount="25", ref="02", note="测试")
        self.record(order, "payment", direction="实际支出", amount="20", evidence="  ", expense_type="装柜劳务")
        self.record(self.order("USD", "USD"), "payment", direction="实际支出", amount="5", ref="03",
                    note="样例", evidence="测试单", expense_type="工资", expense_lines="5 甲")
        other = get_user_model().objects.create_superuser("other-owner")
        self.record(self.order("PRIVATE", owner=other), "payment", direction="实际支出", amount="77")
        self.record(self.order("NEXT"), "payment", day="2026-04-01", direction="实际支出", amount="66")
        book = self.download()
        self.assertEqual(list(book["按币种汇总"].values)[1:], [
            ("2026-03", "CNY", 100, 25, 20, 55), ("2026-03", "USD", 0, 0, 5, -5)])
        self.assertEqual(self.checks(book), [
            ("2026-03", "资料缺项", "未填流水或凭证号、用途和核对依据、凭证位置、装柜劳务分项",
             "2026-03-01", "=1+1", "收支流水", 4, "CNY")])
        self.assertIsNone(book["工资及装柜劳务"]["F2"].value)
        self.assertFalse(any(cell.data_type == "f" for sheet in book for row in sheet for cell in row))

    def test_month_shipment_gaps_distinct_from_manual_originals_review(self):
        order = self.order("A")
        self.record(order, "ship", stage="已报关", note=" ")
        self.record(order, "ship", day="2026-03-03", stage="已出运", ref="BL", note="核对过")
        self.record(self.order("B"), "ship", stage="已订舱", ref="B1", note="订舱")
        self.record(self.order("C"), "ship", day="2026-02-28", stage="已出运", ref="C1", note="旧单")
        other = get_user_model().objects.create_superuser("other-owner")
        self.record(self.order("D", owner=other), "ship", stage="已报关")
        self.record(self.order("E"), "ship", day="2026-03-31", stage="已交提单副本", ref="E1", note="核对过")
        book = self.download()
        self.assertEqual(self.checks(book), [
            ("2026-03", "资料缺项", "未填单号（订舱、报关或提单）、核对依据",
             "2026-03-01", "A", "出运凭证索引", 2, None)])
        manual = self.checks(book, "人工核对")
        self.assertEqual(len(manual), 2)
        self.assertIn("适用的税务资料原件", manual[0][2])
        self.assertEqual(manual[0][3:], ("2026-03-01", "A", "出运凭证索引", 2, None))
        self.assertEqual(manual[1][3:], ("2026-03-31", "E", "出运凭证索引", 5, None))
        self.assertEqual(book["按币种汇总"].max_row, 1)

    def test_month_pending_or_unsubstantiated_rates_are_opt_in_only(self):
        order = self.order("PAY", "USD")
        data = dict(plan="1", operator="车间", good=10, bad=0, hours="2")
        self.record(order, "report", **data)
        rate = dict(payee="仅限核对", shift="早", method="按人时", quantity="2", wage_rate="15", amount="30.00")
        for evidence in ("  ", "内部核对原件"):
            row = self.record(order, "report", **data)
            self.record(order, "work_rate", report_id=str(row.pk), **rate, evidence="")
            self.record(order, "work_rate", report_id=str(row.pk), **rate, evidence=evidence)
        plain = self.download()
        self.assertFalse(self.checks(plain))
        self.assertNotIn("仅限核对", str([list(sheet.values) for sheet in plain]))
        book = self.download(include_rates="on")
        self.assertEqual(list(book["按人或班组汇总"].values)[1:], [("2026-03", "仅限核对", 2, 60, 0, 60)])
        self.assertEqual(self.checks(book), [
            ("2026-03", "资料缺项", "日报尚未核对工价", "2026-03-01", "PAY", "工钱核对", 2, "CNY"),
            ("2026-03", "资料缺项", "未填工价核对依据", "2026-03-01", "PAY", "工钱核对", 3, "CNY")])
        self.assertNotIn("内部核对原件", str([list(sheet.values) for sheet in book]))
        self.assertEqual(book["按币种汇总"].max_row, 1)

    def test_month_export_role_and_origin_checks_even_with_rate_request(self):
        fields = self.fields | dict(include_rates="on")
        for origin in ("same-site", "cross-site"):
            self.assertEqual(self.client.post(self.url, fields, HTTP_SEC_FETCH_SITE=origin).status_code, 403)
        reader = get_user_model().objects.create_user("ordinary-user")
        self.client.force_login(reader)
        self.assertEqual(self.client.post(self.url, fields).status_code, 403)
        for role in ("工厂登记员", "服务运维员"):
            self.owner.groups.set([Group.objects.get_or_create(name=role)[0]])
            self.client.force_login(self.owner)
            self.assertEqual(self.client.post(self.url, fields).status_code, 403)
