"""Measured trial waste remains independent of order costing and stock."""
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_trial import record_trial
from . import test_trade_handoff as flow


class RelayTrialArithmetic(SimpleTestCase):
    def test_relay_independent_fraction_grid_for_yield_and_thresholds(self):
        snapshot = dict(items={"X": SimpleNamespace(pk=8)}, groups={"stock": [], "plan": []})
        for passed in (1, 2, 3, 7, 100, 99999):
            for unit in ("0.000001", "0.333333", "1", "19.99"):
                for waste in ("0", "0.000001", "0.005", "1", "11.1"):
                    for allowance in ("0", "0.000001", "5", "10", "100"):
                        net = Decimal(unit)
                        used = net * passed + Decimal(waste)
                        data = dict(item="X", passed=passed, tested=passed, downstream="通过", unit="米",
                                    net=net, input_qty=used + 3, leftover=Decimal(3), allowance=Decimal(allowance))
                        record_trial(data, snapshot)
                        standard = Fraction(unit) * passed
                        exact = Fraction(waste) * 100 / standard
                        self.assertEqual(data["excess"], exact > Fraction(allowance))
                        self.assertEqual(Fraction(data["per_good"]), round(Fraction(used) / passed, 6))
                        self.assertEqual(Fraction(data["extra"]), round(exact, 6))


class RelayTrialReports(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.trial = dict(action="trial", item="A", route="织带", unit="米", input_qty="110", leftover=0,
                          net=1, allowance=10, tested=100, passed=100, downstream="通过", evidence="模拟试制")

    def test_relay_visible_thresholds_do_not_contradict_exact_warning(self):
        for used, allowed, count, expected, over in (
            ("110", "10", 100, "10.00%", False),
            ("110.000001", "10", 100, "10.000001%", True),
            ("109.996", "9.997", 100, "9.996000%", False),
            ("100.000001", "0", 100, "0.000001%", True),
            ("1100.000001", "10", 1000, "高于 10.000000%", True),
        ):
            with self.subTest(used=used):
                row = self.step("design", **dict(self.trial, input_qty=used, allowance=allowed,
                                                 passed=count, tested=count))
                self.assertEqual(row.details["excess"], over)
                self.assertIn(expected, row.details["result"])
                self.assertContains(self.client.get(self.step_url("design")), expected)

    def test_relay_zero_and_partial_yield_use_only_accepted_units(self):
        peer = TradeOrder.objects.create(owner=self.other_owner, number="Other", customer="模拟",
                                         currency="CNY", due=flow.day(3))
        self.step("design", "没有合格件", **dict(self.trial, passed=0))
        zero = self.step("design", **dict(self.trial, passed=0, downstream="需整改"))
        self.assertNotIn("extra", zero.details)
        self.assertNotIn("per_good", zero.details)
        partial = self.step("design", **dict(self.trial, tested=12, passed=8, input_qty=13, leftover=3))
        self.assertEqual((partial.details["per_good"], partial.details["extra"]), ("1.250000", "25.000000"))
        self.assertIn("通过 8/12 件", partial.details["result"])
        self.assertFalse(self.order.steps.filter(kind__in=("stock", "cost", "proof", "offer")).exists())
        foreign = self.client.post(f"{self.ops}?order={peer.pk}&tab=design",
                                   dict(self.trial, revision=0, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(foreign.status_code, 404)
        self.assertFalse(peer.steps.exists())
