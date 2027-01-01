from decimal import Decimal
from types import SimpleNamespace

from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from enterprise_portal.trade_actuals import actuals
from enterprise_portal.trade_forms import SECTIONS


class SplitReceiptActualsTests(SimpleTestCase):
    def review(self, paid, credited, *, currency="CNY", **changes):
        order = SimpleNamespace(pk="synthetic", revision=3, currency=currency)
        amount = SECTIONS["payment"][1]["amount"].clean(paid)
        snapshot = dict(contract={"amount": paid}, paid=amount, balance=0, pending_cash=[],
                        groups={"payment": []})
        form = QueryDict(mutable=True)
        form.update(dict(actual_order=order.pk, actual_currency=currency, revision="3", verified="on",
                         credited=credited, withheld="0", bank_extra="0", bank_basis="B1",
                         materials="100", loss="0", material_basis="M1", labor="0", labor_basis="L1",
                         freight="0", other="0", expense_basis="E1", budget="0", budget_basis="P1") | changes)
        return dict(actuals(order, snapshot, form), order=order, paid=amount)

    def test_split_cny_reconciles_exactly_without_rounding_a_small_loss_to_zero(self):
        for paid, credited, withheld, delta in (
            ("100.005", "100.005", "0", "0.005"),
            ("100.005", "100", "0.005", "0.00"),
            ("99.999999", "99.999999", "0", "-0.000001"),
        ):
            with self.subTest(paid=paid, withheld=withheld):
                ctx = self.review(paid, credited, withheld=withheld)
                self.assertFalse(ctx["actual_form"].errors)
                result = ctx["actual_result"]
                self.assertEqual(result["fx"], 1)
                self.assertEqual(result["difference"], Decimal(delta))
                self.assertEqual(result["cost_delta"], Decimal("100") + Decimal(withheld))
                markup = render_to_string("enterprise_portal/trade_actuals.html", ctx)
                self.assertIn(f"本单结算差额 {delta} 元", markup)

    def test_split_precision_never_waives_equality_evidence_or_other_cost_limits(self):
        for changes in ({"credited": "100.00"}, {"credited": "100.01"}, {"other": ""},
                        {"other": "0.005"}, {"labor_basis": ""}, {"verified": ""},
                        {"credited": "100.0049999", "withheld": "0.0000001"}):
            ctx = self.review("100.005", **({"credited": "100.005"} | changes))
            self.assertNotIn("actual_result", ctx)
        for currency, paid in (("CNY", "100.000000"), ("USD", "100.005")):
            ctx = self.review(paid, "99.995", withheld="0.005", currency=currency)
            self.assertIn("credited", ctx["actual_form"].errors)
            self.assertNotIn("actual_result", ctx)
