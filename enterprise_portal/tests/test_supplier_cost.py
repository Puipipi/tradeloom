"""Equivalent supplier offers must tie before rounding a customer price."""
from decimal import Decimal
import json

from django.test import SimpleTestCase
from django.utils import timezone

from enterprise_portal.owner_quotes import OwnerQuoteError, normalize_quote
from enterprise_portal.owner_supplier_quotes import supplier_tier_cost
from enterprise_portal.supplier_history import display_cost


class SupplierCostRoundTripTests(SimpleTestCase):
    def cost(self, *, target="m", qty="100", **changes):
        terms = dict(unit="yd", unit_price="1.8288", min_quantity="1", moq_per_color="1",
                     tax_basis="included", tax_rate="", freight="0", sample_fee="0",
                     sample_fee_included_in_quote=True)
        terms.update(changes)
        return supplier_tier_cost({"quote_unit": target}, terms, qty)

    def test_equivalent_length_offers_tie_in_history(self):
        # 1 yd is exactly 0.9144 m. A price of 1.8288 per yard is exactly 2 per metre.
        yard = self.cost()
        metre = self.cost(unit="m", unit_price="2")
        self.assertEqual(display_cost(yard), "2.000000")
        self.assertEqual(yard, metre)
        self.assertEqual(self.cost(unit="m", unit_price=str(yard), target="yd"), Decimal("1.8288"))

    def test_exact_cost_does_not_add_a_cent_at_the_margin_boundary(self):
        day = timezone.localdate().isoformat()
        raw = dict(customer_label="Fixture", item_label="Ribbon", quote_unit="m", quote_currency="CNY",
                   basis_currency="CNY", quote_date=day, valid_until=day, basis_date=day,
                   basis_valid_until=day, basis_evidence="Synthetic rate", price_precision="2",
                   quantity_1="100", margin_1="20", cost_1=format(self.cost(), "f"))
        snapshot = normalize_quote(json.loads(json.dumps(raw)), server_computed_costs=True)
        tier, = snapshot["calculation"]["tiers"]
        self.assertEqual(tier["unit_price"], "2.50")
        self.assertEqual(tier["tier_total"], "250.00")

    def test_tax_and_batch_charges_use_their_original_units(self):
        # 100 m costs 200 before tax. Add 20 tax, 10 freight and 5 sample fee exactly once.
        gross = self.cost(unit="m", unit_price="2.20", freight="10", sample_fee="5")
        net = self.cost(tax_basis="excluded", tax_rate="0.10", freight="10", sample_fee="5")
        self.assertEqual(gross, Decimal("2.35"))
        self.assertEqual(net, gross)
        self.assertEqual(self.cost(target="pc", unit="pc", unit_price="2", freight="4"), Decimal("2.04"))

    def test_keep_moq_and_cost_ceiling_without_assuming_pack_conversions(self):
        self.assertEqual(self.cost(qty="91.44", min_quantity="100", moq_per_color="100"), Decimal("2"))
        with self.assertRaises(OwnerQuoteError):
            self.cost(qty="91.43999999", moq_per_color="100")
        for target, unit in (("pc", "yd"), ("m", "pc"), ("pc", "pack"), ("pack", "pc")):
            with self.subTest(target=target, unit=unit), self.assertRaises(OwnerQuoteError):
                self.cost(target=target, unit=unit)
        with self.assertRaises(OwnerQuoteError):
            self.cost(tax_basis="excluded", tax_rate="")
        with self.assertRaises(OwnerQuoteError):
            self.cost(sample_fee="1", sample_fee_included_in_quote=False)
        cost = self.cost(unit="m", unit_price="1", qty="3", freight="1")
        self.assertEqual(cost, Decimal("1.3333333333333333333333333334"))
        self.assertEqual(display_cost(cost), "1.333334")
