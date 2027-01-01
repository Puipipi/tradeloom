"""Read real monthly exports back through openpyxl, including the original layouts."""
from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class MonthExpensesTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("monthly-owner")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-shipping")
        self.fields = {"action": "month_book", "month": "2026-03"}

    def order(self, number, currency="CNY", owner=None):
        return TradeOrder.objects.create(owner=owner or self.owner, number=number,
                                         currency=currency, customer="样例", due=date(2026, 3, 1))

    def pay(self, order, amount, category, budget=None, *, when="2026-03-01",
            direction="实际支出", split=""):
        order.steps.create(actor=order.owner, kind="payment", details={
            "direction": direction, "day": when, "expense_type": category, "amount": amount,
            "expense_budget": budget, "expense_lines": split, "note": "测试",
            "ref": f"TEST-{order.steps.count()}",
        })

    def export(self, **kwargs):
        response = self.client.post(self.url, {**self.fields, **kwargs})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return load_workbook(BytesIO(response.content))

    def test_month_expenses_reconcile_only_present_budgets_across_orders(self):
        first = self.order("A")
        second = self.order("B")
        self.pay(first, "2420", "货代", "2500")
        self.pay(second, "50", "货代", "", when="2026-03-31")
        self.pay(second, "400", "装柜劳务", "400", split="200 甲\n100 乙\n100 丙")
        self.pay(second, "5.01", "", None)
        self.pay(first, "10.000001", "报关", "0")
        self.pay(self.order("USD", "USD"), "30", "货代", "25.5")
        self.pay(first, "4000", "", direction="客户到账")
        self.pay(first, "30", "", direction="客户退款")
        self.pay(second, "750", "报关", "80", when="2026-04-01")
        self.pay(second, "123", "报关", "80", when="2026-02-28")
        other = get_user_model().objects.create_superuser("other-owner")
        self.pay(self.order("Private", owner=other), "99999", "货代", "444")
        book = self.export()
        self.assertEqual(book.sheetnames, ["按币种汇总", "收支流水", "报工工时", "工资及装柜劳务",
                                          "出运凭证索引", "核对说明", "支出预算核对"])
        sheet = book["支出预算核对"]
        self.assertEqual(sheet.auto_filter.ref, "A1:K6")
        self.assertEqual(sheet.freeze_panes, "D2")
        data = {(row[1], row[2]): row[3:] for row in list(sheet.values)[1:]}
        self.assertEqual(data["CNY", "货代"], (2, 2470, 1, 50, 2420, 2500, -80, "部分已填"))
        self.assertEqual(data["CNY", "装柜劳务"], (1, 400, 0, 0, 400, 400, 0, "全部已填"))
        self.assertEqual(data["CNY", "未分类"], (1, 5.01, 1, 5.01, None, None, None, "均未填"))
        self.assertEqual(data["CNY", "报关"], (1, 10.000001, 0, 0, 10.000001, 0, 10.000001, "全部已填"))
        self.assertEqual(data["USD", "货代"], (1, 30, 0, 0, 30, 25.5, 4.5, "全部已填"))
        self.assertEqual(list(book["按币种汇总"].values)[1:], [
            ("2026-03", "CNY", 4000, 30, 2885.010001, 1084.989999),
            ("2026-03", "USD", 0, 0, 30, -30),
        ])
        self.assertEqual(book["收支流水"].max_row, 9)
        self.assertEqual(book["工资及装柜劳务"].max_row, 2)
        self.assertFalse(any(cell.data_type == "f" for row in sheet for cell in row))

    def test_month_expenses_keep_rate_opt_in_and_legacy_missing_fields(self):
        order = self.order("LEGACY")
        order.steps.create(actor=self.owner, kind="payment", details={
            "direction": "实际支出", "day": "2026-03-02", "amount": "8", "ref": "01", "note": "旧记录",
        })
        self.pay(order, "0.30", "=代号", "0.30")
        book = self.export(include_rates="on")
        self.assertEqual(book.sheetnames[-4:], ["工钱核对", "按人或班组汇总", "核对说明", "支出预算核对"])
        sheet = book["支出预算核对"]
        self.assertEqual(sheet["C2"].data_type, "s")
        self.assertEqual(sheet["C2"].value, "=代号")
        self.assertEqual(sheet["J2"].value, 0)
        self.assertEqual(sheet["G3"].value, 8)
        self.assertIsNone(sheet["J3"].value)

    def test_month_expenses_empty_month_and_no_access(self):
        book = self.export()
        self.assertEqual(book["支出预算核对"].max_row, 1)
        self.assertTrue(any("没有实际支出记录" in row[2] for row in book["核对说明"].values))
        self.client.force_login(get_user_model().objects.create_user("no-monthly-export"))
        self.assertEqual(self.client.post(self.url, self.fields).status_code, 403)
