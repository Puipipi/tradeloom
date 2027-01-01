"""A monthly wage belongs to its production report, including historical corrections."""
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_wages import totals, wage_lines
from . import test_month_handoff_gaps as handoff


class MonthRateBasisTests(EmailVerifiedTestCase):
    order = handoff.MonthHandoffGapTests.order
    record = handoff.MonthHandoffGapTests.record
    download = handoff.MonthHandoffGapTests.download

    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("month-basis-owner")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-shipping")
        self.fields = dict(action="month_book", month="2026-03")

    def packed(self, **options):
        response = self.client.post(self.url, dict(self.fields, action="month_evidence", **options))
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
            name = "tradeloom-" + options.get("month", self.fields["month"]) + ".xlsx"
            self.assertEqual(set(archive.namelist()), {name, "index.txt"})
            return load_workbook(BytesIO(archive.read(name))), archive.read("index.txt").decode("utf-8-sig")

    def test_latest_historical_correction_stays_in_report_month_on_both_downloads(self):
        order = self.order("MARCH", currency="USD")
        plan = self.record(order, "plan", item="A", process="卷带")
        report = self.record(order, "report", day="2026-03-31", plan=str(plan.pk), operator="甲组",
                             hours="2", good=9, bad=1)
        # Current entry copies production day. A historical correction can have a different or absent day.
        for day, rate, amount in [("2026-03-31", "10", "20"), ("2026-04-01", "15", "30")]:
            last = self.record(order, "work_rate", day=day, report_id=str(report.pk), payee="乙班",
                               shift="早班", method="按人时", quantity="2", wage_rate=rate,
                               amount=amount, evidence="模拟")
        self.assertEqual(totals(wage_lines(order))["subtotal"], 30)
        for month in ("2026-03", "2026-04"):
            options = dict(month=month, include_rates="on")
            packed, _ = self.packed(**options)
            for label, book in (("zip", packed), ("xlsx", self.download(**options))):
                with self.subTest(month=month, route=label):
                    rows = list(book["工钱核对"].values)[1:]
                    people = list(book["按人或班组汇总"].values)[1:]
                    if month == "2026-03":
                        self.assertEqual(people, [(month, "乙班", 1, 30, 0, 30)])
                        self.assertEqual([(r[0], r[2], r[11], r[12]) for r in rows],
                                         [("2026-03-31", str(report.pk), 30, str(last.pk))])
                    else:
                        self.assertEqual((rows, people), ([], []))
                    self.assertEqual(book["按币种汇总"].max_row, 1)

    def test_optional_production_rates_remain_separate_from_cash_and_references(self):
        usd, cny = self.order("USD-M", "USD"), self.order("CNY-M")
        other = self.order("OTHER-M", owner=get_user_model().objects.create_superuser("month-basis-peer"))
        self.record(cny, "payment", direction="实际支出", ref="PAY-09", amount="40", expense_type="工资",
                    expense_budget="39", expense_lines="20 甲\n20 乙", note="模拟", evidence="W-REF")
        self.record(usd, "payment", day="2026-03-31", direction="实际支出", ref="COST-07", amount="2.50",
                    expense_type="报关", note="模拟", evidence="E-REF")
        self.record(usd, "ship", day="2026-03-31", stage="已报关", ref="DOC-01", note="申报编号")
        for order, date in [(other, "2026-03-01"), (cny, "2026-04-01")]:
            self.record(order, "payment", day=date, direction="实际支出", ref="OUTSIDE", amount="90")
            self.record(order, "ship", day=date, stage="已报关", ref="OUTSIDE", note="其他")

        data = dict(plan="1", hours="1.5", good=5, bad=0)
        report = self.record(usd, "report", operator="甲组", **data)
        self.record(cny, "report", operator="未核对", **data)
        rate = dict(report_id=str(report.pk), method="按合格件", shift="早", quantity="5", evidence="模拟",
                    wage_rate="3", amount="15")
        self.record(usd, "work_rate", payee="过时费率", **rate)
        # A JSON integer and its decimal string identify the same report in the order review.
        corrected = dict(rate, report_id=report.pk, wage_rate="4", amount="20")
        self.record(usd, "work_rate", day=None, payee="核算甲", **corrected)
        for wrong in (other, cny):
            self.record(wrong, "work_rate", payee="OUTSIDE", **rate)
        for order, date in [(other, "2026-03-01"), (usd, "2026-02-28")]:
            unrelated = self.record(order, "report", day=date, operator="OUTSIDE", **data)
            self.record(order, "work_rate", payee="OUTSIDE", **dict(rate, report_id=str(unrelated.pk)))

        previous = list(usd.steps.values_list("pk", "details"))
        for options in ({}, {"include_rates": "on"}):
            book = self.download(**options)
            bundle, notes = self.packed(**options)
            self.assertEqual([list(s.values) for s in bundle], [list(s.values) for s in book])
            self.assertEqual(notes.count("未找到同号原件"), 3)
            self.assertIn("报关单", notes)
            self.assertNotIn("核算甲", notes)
            contents = str([list(s.values) for s in book])
            self.assertNotIn("OUTSIDE", contents)
            self.assertNotIn("过时费率", contents)
            self.assertEqual(list(book["按币种汇总"].values)[1:],
                             [("2026-03", "CNY", 0, 0, 40, -40), ("2026-03", "USD", 0, 0, 2.5, -2.5)])
            self.assertEqual([r[11] for r in list(book["收支流水"].values)[1:]], ["W-REF", "E-REF"])
            self.assertEqual([r[4] for r in list(book["报工工时"].values)[1:]], [1.5, 1.5])
            self.assertEqual(book["出运凭证索引"]["D2"].value, "DOC-01")
            self.assertEqual(book["工资及装柜劳务"].max_row, 2)
            self.assertEqual(book["工资及装柜劳务"]["E2"].value, 40)
            if options:
                self.assertEqual(list(book["按人或班组汇总"].values)[1:], [("2026-03", "核算甲", 1, 0, 20, 20)])
                self.assertEqual([r[5] for r in list(book["工钱核对"].values)[1:]], ["待核对", "已核算"])
                self.assertIn("日报尚未核对工价", contents)
            else:
                self.assertNotIn("工钱核对", book.sheetnames)
                self.assertNotIn("核算甲", contents)
        self.assertEqual(previous, list(usd.steps.values_list("pk", "details")))

    def test_pack_cap_counts_relevant_rate_versions_without_silently_truncating(self):
        order = self.order("BOUNDED")
        data = dict(operator="组", plan="1", hours="1", good=2, bad=0)
        march = self.record(order, "report", **data)
        february = self.record(order, "report", day="2026-02-28", **data)
        info = dict(method="按人时", quantity="1", payee="组", shift="早", evidence="模拟")
        # Prior work corrected in March does not belong to the March payroll.
        for report, amount in [(february, "17"), (february, "18"), (march, "21")]:
            self.record(order, "work_rate", report_id=str(report.pk), wage_rate=amount, amount=amount, **info)
        with patch("enterprise_portal.trade_month_evidence.MAX_ROWS", 1):
            bundle, _ = self.packed(include_rates="on")
            self.assertEqual(bundle["工钱核对"]["L2"].value, 21)
            self.record(order, "work_rate", day="2026-04-01", report_id=str(march.pk), wage_rate="23",
                        amount="23", **info)
            response = self.client.post(self.url, dict(self.fields, action="month_evidence", include_rates="on"))
            self.assertContains(response, "单独下载核对表", status_code=400)
            self.assertEqual(self.download(include_rates="on")["工钱核对"]["L2"].value, 23)

    def test_latest_incomplete_correction_is_pending_without_reusing_an_older_amount(self):
        order = self.order("RECHECK")
        for change in ({"amount": None}, {"amount": "NaN"}, {"wage_rate": ""}, {"method": ""}):
            report = self.record(order, "report", operator="班", plan="1", hours="2", good=4, bad=0)
            previous = dict(report_id=str(report.pk), method="按人时", quantity="2", wage_rate="10",
                            amount="20", shift="早", payee="旧班", evidence="模拟")
            self.record(order, "work_rate", **previous)
            self.record(order, "work_rate", day="2026-04-01", **dict(previous, **change))
        zero = self.record(order, "report", operator="班", plan="1", hours="2", good=0, bad=1)
        self.record(order, "work_rate", report_id=str(zero.pk), method="按合格件", quantity="0",
                    wage_rate="1", amount="0", shift="早", payee="零件数", evidence="模拟")
        for book in (self.download(include_rates="on"), self.packed(include_rates="on")[0]):
            self.assertEqual([r[5] for r in list(book["工钱核对"].values)[1:]], ["待核对"] * 4 + ["已核算"])
            self.assertEqual(list(book["按人或班组汇总"].values)[1:], [("2026-03", "零件数", 1, 0, 0, 0)])
            self.assertEqual([r[6] for r in book["核对说明"].values if r[1] == "资料缺项"], [2, 3, 4, 5])
