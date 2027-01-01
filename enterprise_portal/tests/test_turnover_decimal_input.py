from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.trade_forms import step_form
from enterprise_portal.trade_logic import state, validate
from enterprise_portal.trade_turnover import months


class TurnoverDecimalInputTests(TestCase):
    day = date(2024, 6, 3)

    def setUp(self):
        self.owner = get_user_model().objects.create(username="turnover-decimal")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SIM", currency="GBP",
                                               customer="测试", due=self.day)
        self.entry("contract", dict(amount="120", deposit="0", balance_date=self.day.isoformat()))

    def entry(self, kind, details):
        TradeStep.objects.create(actor=self.owner, order=self.order, kind=kind, details=details)

    def test_months_counts_validated_decimal_as_posted(self):
        for direction, value in (("客户到账", "1e2"), ("客户退款", "5"), ("实际支出", "6")):
            form = step_form("payment", {}, dict(direction=direction, day=self.day.isoformat(),
                             ref=direction, amount=value, note="测试"), allow_allocation=True)
            self.assertTrue(form.is_valid(), form.errors)
            self.entry("payment", validate(self.order, form.cleaned_data, "payment", state(self.order)))
        self.assertEqual(state(self.order)["net"], 89)
        with self.assertNumQueries(1):
            result = months(self.owner, self.day, "GBP")
        self.assertEqual(result["excluded"], 0)
        self.assertEqual(result["series"][-1]["amounts"], ["100", "5", "6", "89"])
        self.assertEqual(dict(result["totals"])["收支净额"], "89")

    def test_power_bounds_and_malformed_entries(self):
        bad = ("1E+9", "0E+2", "1E-7", "1.00000001E+1", "1E+999999", "1E+", "NaN", "-1E+2")
        for raw in ("1E+1", "9.9999999E+8", *bad):
            self.entry("payment", dict(day=self.day.isoformat(), direction="客户到账", amount=raw))
        result = months(self.owner, self.day, "GBP")
        self.assertEqual(result["excluded"], len(bad))
        self.assertEqual(result["series"][-1]["count"], 2)
        self.assertEqual(dict(result["totals"])["收支净额"], "1000000000")
