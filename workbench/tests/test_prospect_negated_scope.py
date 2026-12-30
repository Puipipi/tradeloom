from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from workbench.prospecting import local_model, pages, service
from workbench.tests.test_prospect_discovery import doc


class NegatedScopeTests(TestCase):
    url = "https://ordinary-shop.example/"
    owner = SimpleNamespace(pk=761)

    def setUp(self):
        self.enterContext(patch.object(local_model, "assess", return_value=({}, None, "offline")))
        self.fetch = self.enterContext(patch.object(pages, "fetch"))

    def check(self, html, *, market="UK", mode="retailer", product="ribbon", matched=False):
        self.fetch.return_value = doc(self.url, html)
        search = service.start(mode, product, market, "direct", self.url, owner=self.owner)
        receipt = service.advance(search.pk, owner=self.owner).receipt
        company = search.companies.get()
        self.assertEqual(company.assessment["status"], "匹配" if matched else "待核实")
        self.assertEqual(sum(row["qualified"] for row in receipt["sources"].values()), int(matched))
        return {fact["kind"]: fact["quote"] for fact in company.evidence}

    def test_no_sale_does_not_supply_product_or_pack(self):
        html = "<p>Visit our retail store in London.</p><p>We do not sell 5-pack ribbon.</p>"
        self.assertNotIn("product", self.check(html))
        self.assertNotIn("pack", self.check(html, product="small packs ribbon"))
        self.fetch.assert_called_once_with(self.url)

    def test_excluded_territory_is_not_coverage_even_on_cached_page(self):
        html = ("<p>Ribbon</p><p>Add to basket</p>"
                "<p>We do not ship to the United Kingdom. We deliver to Canada.</p>")
        self.assertNotIn("territory", self.check(html))
        self.assertNotIn("United Kingdom", self.check(html, market="CA", matched=True)["territory"])
        self.fetch.assert_called_once_with(self.url)

    def test_positive_product_does_not_prove_denied_small_pack(self):
        html = ("<p>Ribbon by the spool.</p><p>Visit our retail store in London.</p>"
                "<p>We no longer stock 5-pack ribbon.</p>")
        self.assertNotIn("pack", self.check(html, product="small packs ribbon"))
        self.assertEqual(self.check(html, matched=True)["product"], "Ribbon by the spool.")
        self.fetch.assert_called_once_with(self.url)

    def test_affirmative_alternative_after_refusal_is_still_evidence(self):
        html = ("<p>We don’t sell paper, but we offer ribbon without wire.</p>"
                "<p>Visit our retail store in London.</p>")
        facts = self.check(html, matched=True)
        self.assertNotIn("paper", facts["product"])
        self.assertIn("ribbon without wire", facts["product"])

    def test_agency_sector_denial_does_not_qualify(self):
        html = ("<p>Buying agency serving independent retailers in London.</p>"
                "<p>We don't represent gift packaging brands.</p>")
        self.assertNotIn("sector", self.check(html, mode="intermediary"))

    def test_unrelated_negation_keeps_product_and_own_scope(self):
        html = ("<p>Ribbon with no minimum order.</p><p>Add to basket</p>"
                "<p>We do not ship to Canada, but we deliver to London.</p>")
        facts = self.check(html, matched=True)
        self.assertIn("Ribbon", facts["product"])
        self.assertNotIn("Canada", facts["territory"])
        self.assertNotIn("territory", self.check(html, market="CA"))
        self.fetch.assert_called_once_with(self.url)

    def test_independent_offer_is_not_lost_to_a_second_refusal(self):
        html = ("<p>We sell ribbon and we do not sell paper.</p>"
                "<p>Visit our retail store in London.</p>")
        self.assertIn("ribbon", self.check(html, matched=True)["product"])

    def test_one_refusal_over_a_list_does_not_approve_the_last_product(self):
        html = ("<p>We do not sell paper and ribbon.</p>"
                "<p>Visit our retail store in London.</p>")
        self.assertNotIn("product", self.check(html))
