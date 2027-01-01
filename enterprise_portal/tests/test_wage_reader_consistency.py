"""Historical wage corrections must agree across the owner's read-only reports."""
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_month import month_book
from enterprise_portal.trade_order_review import order_review
from enterprise_portal.trade_wages import totals, wage_lines
from . import test_trade_handoff as flow
from . import test_trade_order_review as review


class WageReaderConsistencyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(review.OrderReviewTests.setUpTestData.__func__)
    verified_client = review.OrderReviewTests.verified_client
    step = review.OrderReviewTests.step
    step_url = review.OrderReviewTests.step_url
    sign = review.OrderReviewTests.sign
    review = review.OrderReviewTests.review

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        plan, = flow.TradeHandoffTests.prepare_reports(self)
        self.sign()
        self.wages = self.step_url("report") + "&wages=1"
        self.report = self.step("report", plan=plan.pk, day=flow.day(), operator="班", hours=2,
                                good=20, bad=0, used=20, waste=0)

    def rate(self, **changes):
        data = dict(report_id=str(self.report.pk), day=self.report.details["day"], method="按人时",
                    payee="样例组", shift="早班", quantity="2", wage_rate="8", amount="16", evidence="原依据")
        return self.order.steps.create(actor=self.owner, kind="work_rate", details=data | changes)

    def book(self):
        fields = dict(action="month_book", month=self.report.details["day"][:7], include_rates="on",
                      csrfmiddlewaretoken=self.csrf)
        response = self.client.post(self.shipping, fields)
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        return book

    def test_incomplete_latest_rate_does_not_revive_earlier_pay_or_erase_history(self):
        self.rate()
        self.rate(method="", wage_rate="10", amount="20", evidence="历史更正")
        before = list(self.order.steps.values_list("pk", "details"))
        book = self.book()
        self.assertEqual(book["工钱核对"]["F2"].value, "待核对")
        self.assertEqual(book["按人或班组汇总"].max_row, 1)
        for tab in ("cost", "payment"):
            with self.subTest(tab=tab):
                _, result = self.review(tab)
                self.assertEqual((result["wage_total"], result["pending_wages"]), (None, 1))
        page = self.client.get(self.wages)
        self.assertEqual(page.context["remaining"], 1)
        self.assertEqual(page.context["subtotal"], 0)
        self.assertEqual((page.context["daily"], page.context["weekly"]), ([], []))
        self.assertContains(page, "待核对 ·")
        self.assertContains(page, "原依据")
        self.assertContains(page, "历史更正")
        self.assertContains(page, "第 2 版")
        self.assertEqual(before, list(self.order.steps.values_list("pk", "details")))

        fields = dict(action="work_rate", report_id=self.report.pk, method="按人时", wage_rate="12",
                      payee="样例组", shift="早班", evidence="已复核", confirm="on",
                      revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.wages, fields).status_code, 302)
        page = self.client.get(self.wages)
        self.assertContains(page, "第 3 版")
        self.assertEqual((page.context["subtotal"], page.context["remaining"]), (24, 0))
        self.assertEqual(self.book()["按人或班组汇总"]["F2"].value, 24)
        _, result = self.review("cost")
        self.assertEqual((result["wage_total"], result["pending_wages"]), (24, 0))

    def test_confirmed_zero_with_numeric_report_id_supersedes_an_incomplete_rate(self):
        self.rate()
        self.rate(shift=" ", wage_rate="10", amount="20")
        # Two hours at the smallest valid hourly price round to zero cents.
        self.rate(report_id=self.report.pk, wage_rate="0.000001", amount="0.00", evidence="更正为零")
        for tab in ("cost", "payment"):
            _, result = self.review(tab)
            self.assertEqual((result["wage_total"], result["pending_wages"]), (0, 0))
        book = self.book()
        self.assertEqual(book["工钱核对"]["F2"].value, "已核算")
        self.assertEqual(book["按人或班组汇总"]["F2"].value, 0)
        page = self.client.get(self.wages)
        self.assertEqual((page.context["subtotal"], page.context["remaining"]), (0, 0))
        self.assertEqual([amount for _, amount in page.context["daily"]], [0])
        self.assertEqual([amount for _, amount in page.context["weekly"]], [0])
        self.assertContains(page, "第 3 版")
        self.assertContains(page, "更正为零")

    def test_mixed_corrections_use_the_same_valid_subset_without_extra_queries(self):
        # Missing documentary evidence remains a separate export warning for an otherwise valid rate.
        self.rate(evidence="")
        invalid = ({"wage_rate": ""}, {"amount": None}, {"amount": "NaN"}, {"quantity": "-1"},
                   {"payee": " "}, {"shift": None}, {"method": "未知"}, {"wage_rate": "0"})
        for change in invalid:
            row = self.order.steps.create(actor=self.owner, kind="report", details=self.report.details)
            self.rate(report_id=str(row.pk))
            self.rate(report_id=str(row.pk), **change)
        snapshot = state(self.order)
        with self.assertNumQueries(0):
            result = order_review(self.order, snapshot, None)
        self.assertEqual((result["wage_total"], result["pending_wages"]), (16, len(invalid)))
        with self.assertNumQueries(1):
            summary = totals(wage_lines(self.order))
        self.assertEqual((summary["subtotal"], summary["remaining"]), (16, len(invalid)))
        self.assertEqual([amount for _, amount in summary["weekly"]], [16])
        with self.assertNumQueries(2):
            response = month_book(self.owner, self.report.details["day"][:7], include_rates=True)
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        self.assertEqual([r[5] for r in list(book["工钱核对"].values)[1:]], ["已核算"] + ["待核对"] * len(invalid))
        self.assertEqual(book["按人或班组汇总"]["F2"].value, 16)
        self.assertIn("未填工价核对依据", [r[2] for r in book["核对说明"].values])
