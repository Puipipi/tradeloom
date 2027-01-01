from datetime import date
from unittest.mock import patch

from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_turnover import months
from . import test_trade_handoff as workflow


class TurnoverBoundaryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    cutoff = date(2028, 3, 1)

    def entries(self, currency, *lines, owner=None):
        owner = owner or self.owner
        order = TradeOrder.objects.create(owner=owner, number=f"Old-{currency}", currency=currency,
                                          customer="模拟", due=date(2020, 1, 1))
        for line in lines:
            details = dict(zip(("day", "direction", "amount"), line))
            TradeStep.objects.create(order=order, actor=owner, kind="payment", details=details)
        return order

    def test_turnover_late_refunds_leap_year_and_isolation(self):
        order = self.entries("CNY", ("2027-03-31", "客户到账", 500),
                             ("2027-04-01", "客户退款", "5.50"), ("2027-12-31", "客户到账", "40.125"),
                             ("2028-01-01", "客户退款", "2"), ("2028-02-29", "客户到账", "0.000001"),
                             ("2028-03-01", "实际支出", "6"), ("2028-03-02", "客户到账", "200"))
        TradeStep.objects.create(order=order, actor=self.owner, kind="contract",
                                 details={"day": "2027-12-31", "direction": "客户到账", "amount": 999})
        self.entries("EUR", ("2027-12-31", "客户到账", 200))
        self.entries("CNY", ("2028-01-15", "客户退款", 125), owner=self.other_owner)
        with self.assertNumQueries(1):
            report = months(self.owner, self.cutoff, "CNY")
        self.assertEqual(report["names"], ["CNY", "EUR"])
        self.assertEqual(report["series"][0]["amounts"], ["0", "5.5", "0", "-5.5"])
        self.assertEqual([r["amounts"][-1] for r in report["series"][-4:]], ["40.125", "-2", "0.000001", "-6"])
        self.assertEqual(dict(report["totals"])["收支净额"], "26.625001")
        self.assertEqual(dict(months(self.owner, self.cutoff, "EUR")["totals"])["收支净额"], "200")
        self.assertEqual(dict(months(self.other_owner, self.cutoff, "CNY")["totals"])["收支净额"], "-125")

    def test_turnover_missing_amount_does_not_become_a_zero_month(self):
        self.entries("CNY", ("2027-12-31", "客户到账"), ("2028-01-01", "实际支出", None))
        self.entries("", ("2028-01-01", "客户到账", "300"))
        r = months(self.owner, self.cutoff, "CNY")
        self.assertEqual(r["line"], "")
        self.assertFalse(any(p["count"] for p in r["series"]))
        self.assertEqual(r["excluded"], 2)
        unknown = months(self.owner, self.cutoff, "币种待核")
        self.assertEqual(unknown["excluded"], 1)
        self.assertEqual(unknown["line"], "")
        self.assertNotIn("收支净额", dict(unknown["totals"]))

    def test_turnover_invalid_amounts_dates_and_partial_month_are_flagged(self):
        order = self.entries("USD", ("2028-02-28", "客户到账", "17"), ("2028-02-29", "客户到账", ""),
                             ("2028-02-30", "客户到账", "12"), ("2028-02-28", "客户退款", "-4"),
                             ("2028-02-29", "客户到账", "NaN"), ("2028-02-28", "客户到账", "0.0000007"),
                             ("2028-02-29", "实际支出", 2), ("2028-02-29", "实际支出", "not money"),
                             ("2028-02-29", "客户退款"), ("2028-02-29",), (None, "客户到账", 20))
        self.entries("CNY", ("2028-01-02", "客户到账", "30"))
        self.entries("USD", ("2028-02-29", "客户退款", ""), owner=self.other_owner)
        client, _ = self.verified_client()
        url = reverse("enterprise-trade-operations") + "?report=turnover&currency=USD"
        with patch("enterprise_portal.trade_views.timezone.localdate", return_value=self.cutoff):
            page = client.get(url)
        self.assertContains(page, "待核对")
        self.assertContains(page, "9 笔")
        data = page.context["turnover"]
        self.assertEqual(data["series"][-2]["amounts"], ["17", "0", "2", "15"])
        self.assertEqual(data["series"][-2]["count"], 2)
        self.assertEqual(data["excluded"], 9)
        self.assertEqual(months(self.owner, self.cutoff, "CNY")["excluded"], 0)
        self.assertEqual(order.steps.count(), 11)
