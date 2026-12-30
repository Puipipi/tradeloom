"""Unassignable posting days belong in the owner's pending count, never in dated cash."""
from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_month import month_book
from enterprise_portal.trade_turnover import months
from . import test_trade_handoff as flow


class UnassignedPostingDays(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    cutoff = date(2028, 3, 1)

    def order(self, code, currency="CNY", owner=None):
        return TradeOrder.objects.create(owner=owner or self.owner, number=code, customer="Demo",
                                         currency=currency, due=self.cutoff)

    def add(self, order, ref, day, amount="98765", direction="客户到账"):
        order.steps.create(kind="payment", actor=order.owner, details=dict(
            ref=ref, day=day, direction=direction, amount=amount, note="Demo"))

    def test_invalid_days_count_once_without_moving_cash_or_raw_details_into_another_month(self):
        order = self.order("TEST")
        self.add(order, "PREVIOUS", "2027-03-31")
        self.add(order, "OPEN", "2027-04-01", "2", "客户退款")
        self.add(order, "LEAP", "2028-02-29", "42")
        self.add(order, "CUTOFF", "2028-03-01", "10", "实际支出")
        self.add(order, "FUTURE", "2028-03-02")
        self.add(order, "BAD-FEB", "2028-02-30")
        self.add(order, "BAD-TIME", "2028-02-29T10:00")
        unknown = (None, "", "待补", "待补", "   ", "20280229", "2028/02/29", "2028-2-29",
                   "2028-03-01T00:00", "2027-02-29", "2028-03-32", "2028-13-01", [], {}, 0, False)
        for i, day in enumerate(unknown):
            self.add(order, f"NO-DAY-{i}", day)
        order.steps.create(kind="payment", actor=order.owner, details=dict(amount="9", direction="客户到账"))
        self.add(self.order("OTHER", owner=self.other_owner), "PRIVATE", "2028-02-29", "123")
        self.add(self.order("OTHER-2", owner=self.other_owner), "PRIVATE-2", "unknown")
        self.add(self.order("DOLLAR", "USD"), "UNKNOWN-USD", "unknown")
        self.add(self.order("PAST", "EUR"), "PAST", "2027-03-30")
        with self.assertNumQueries(1):
            report = months(self.owner, self.cutoff, "CNY")
        self.assertEqual(dict(report["totals"])["收支净额"], "30")
        self.assertEqual(sum(p["count"] for p in report["series"]), 3)
        self.assertEqual(report["series"][-2]["amounts"], ["42", "0", "0", "42"])
        self.assertEqual(report["excluded"], len(unknown) + 3)
        self.assertEqual(report["names"], ["CNY", "USD"])
        self.assertNotIn("NO-DAY-", str(report))
        client, _ = self.verified_client()
        with patch("enterprise_portal.trade_views.timezone.localdate", return_value=self.cutoff):
            page = client.get(reverse("enterprise-trade-operations") + "?report=turnover&currency=CNY")
        self.assertContains(page, f'{len(unknown)+3} 笔')
        for token in ("PRIVATE", "NO-DAY-", "98765", "PAST"):
            self.assertNotContains(page, token)

    def test_only_unknowns_create_a_warning_not_a_zero_month(self):
        order = self.order("NO-DATE", "USD")
        self.add(order, "UNDATED", "unknown")
        self.add(order, "EARLIER", "2024-02-29")
        self.add(order, "LATER", "2032-02-29")
        with self.assertNumQueries(1):
            report = months(self.owner, self.cutoff, "USD")
        self.assertEqual(report["names"], ["USD"])
        self.assertEqual(report["excluded"], 1)
        self.assertFalse(report["line"])
        self.assertFalse(any(row["count"] for row in report["series"]))
        self.assertNotIn("收支净额", dict(report["totals"]))

    def test_month_book_keeps_only_matching_ledger_rows_and_marks_the_invalid_one(self):
        order = self.order("BOOK")
        self.add(order, "REAL", "2028-02-29", "42")
        self.add(order, "BAD-FEB", "2028-02-30")
        self.add(order, "OTHER-MONTH", "2028-03-01")
        self.add(order, "NO-MONTH", "2028/02/29")
        self.add(order, "NO-DATE", "unknown")
        self.add(self.order("OTH", owner=self.other_owner), "PRIVATE", "2028-02-29")
        book = load_workbook(BytesIO(month_book(self.owner, "2028-02").content), data_only=True)
        self.assertEqual(list(book["按币种汇总"].values)[1][2:], (42, 0, 0, 42))
        self.assertEqual([row[5] for row in list(book["收支流水"].values)[1:]], ["REAL", "BAD-FEB"])
        self.assertTrue(any("未计入" in row[2] for row in book["核对说明"].values))
        for sheet in book:
            for value in ("PRIVATE", "NO-MONTH", "NO-DATE", "OTHER-MONTH"):
                self.assertNotIn(value, str(list(sheet.values)))
