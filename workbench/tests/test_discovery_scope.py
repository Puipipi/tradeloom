from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from workbench.prospecting import keywords, local_model, pages, service
from workbench.tests.test_prospect_discovery import doc


class DiscoveryScopeTests(TestCase):
    url = "https://scope.example/"
    owner = SimpleNamespace(pk=321)

    def setUp(self):
        self.enterContext(patch.object(local_model, "assess", return_value=({}, None, "offline")))
        self.fetch = self.enterContext(patch.object(pages, "fetch"))

    def check(self, product, market, mode, *, matched, cached):
        search = service.start(mode, product, market, "direct", self.url, owner=self.owner)
        receipt = service.advance(search.pk, owner=self.owner).receipt
        company = search.companies.first()
        self.assertEqual(receipt["cached"], int(cached))
        self.assertEqual(bool(company and company.assessment["status"] == "匹配"), matched)
        self.assertEqual(sum(row["qualified"] for row in receipt["sources"].values()), int(matched))
        return {f["kind"]: f["quote"] for f in company.evidence} if company else {}

    def test_region_and_role_recheck_the_same_cached_page(self):
        self.fetch.return_value = doc(self.url, (
            "<p>Wir sind eine Handelsvertretung für Satinbänder.</p>"
            "<p>Wir betreuen den Einzelhandel in Deutschland.</p>"
        ))
        facts = self.check("缎带", "DE", "intermediary", matched=True, cached=False)
        self.assertIn("Handelsvertretung", facts["role"])
        self.assertIn("Einzelhandel", facts["channel"])
        self.assertIn("Satinbänder", facts["product"])
        self.assertNotIn("channel", self.check("缎带", "DE", "retailer", matched=False, cached=True))
        self.assertNotIn("territory", self.check("缎带", "AT", "intermediary", matched=False, cached=True))
        self.fetch.assert_called_once_with(self.url)

    def test_gift_sector_does_not_qualify_an_unrelated_agency_search(self):
        self.fetch.return_value = doc(self.url, (
            "<p>Buying agency for gift packaging, serving independent retailers in London.</p>"
            "<p>We also represent coffee machines.</p>"
        ))
        self.assertIn("sector", self.check("ribbon", "UK", "intermediary", matched=True, cached=False))
        self.assertIn("product", self.check("coffee machines", "UK", "intermediary", matched=True, cached=True))
        facts = self.check("industrial pumps", "UK", "intermediary", matched=False, cached=True)
        self.assertEqual(set(facts), {"channel", "role", "territory"})
        self.fetch.assert_called_once_with(self.url)

    def test_a_material_is_not_a_ribbon_when_the_product_changes(self):
        self.fetch.return_value = doc(self.url, (
            "<p>Samtband</p><p>Wir verkaufen an Privatkunden.</p><p>Wir liefern nach Deutschland.</p>"
        ))
        self.assertIn("product", self.check("velvet ribbon", "DE", "retailer", matched=True, cached=False))
        for product in ("velvet sofas", "丝绒沙发", "canapé en velours", "sofá de terciopelo"):
            with self.subTest(product=product):
                self.assertNotIn("product", self.check(product, "DE", "retailer", matched=False, cached=True))
        self.fetch.assert_called_once_with(self.url)

    def test_a_shared_word_is_not_product_evidence(self):
        self.fetch.return_value = doc(self.url, (
            "<p>Wired ribbon for your office.</p><p>Visit our retail store in London.</p>"
            "<p>We sell a coffee machine.</p>"
        ))
        facts = self.check("coffee machines", "UK", "retailer", matched=True, cached=False)
        self.assertEqual(facts["product"], "We sell a coffee machine.")
        for product in ("office chairs", "wired headphones", "coffee beans"):
            with self.subTest(product=product):
                self.assertNotIn("product", self.check(product, "UK", "retailer", matched=False, cached=True))
        self.fetch.assert_called_once_with(self.url)

    def test_pending_specification_does_not_promote_a_different_term(self):
        html = ('<p>Wired ribbon</p><p>Visit our retail store in London.</p>'
                '<a href="/wired">Wired ribbon</a>')
        self.fetch.side_effect = lambda url, **kwargs: doc(url, html if url == self.url else "<p>Wired ribbon</p>")
        search = service.start("retailer", "satin ribbon", "UK", "direct", self.url, owner=self.owner)
        receipt = service.advance(search.pk, owner=self.owner).receipt
        self.assertEqual(search.companies.get().assessment["status"], "待核实")
        self.assertEqual(receipt["terms"], [])
        self.assertEqual(sum(row["qualified"] for row in receipt["sources"].values()), 0)
        self.assertIn(self.url + "wired", [call.args[0] for call in self.fetch.call_args_list])

    def test_reference_partner_does_not_count_until_the_specific_product_matches(self):
        def page(url, **kwargs):
            if url == self.url:
                return doc(url, '<a href="/stockists">Where to buy</a>')
            if url == self.url + "stockists":
                return doc(url, '<a href="https://partner.example/">Local shop</a>')
            return doc(url, '<p>Visit our retail store in London.</p><p>Wired ribbon</p>')

        self.fetch.side_effect = page
        search = service.start("retailer", "ribbon", "UK", "reference", self.url, "satin ribbon", owner=self.owner)
        receipt = service.advance(search.pk, owner=self.owner).receipt
        self.assertEqual(search.companies.get(website="https://partner.example/").assessment["status"], "待核实")
        self.assertEqual(sum(row["qualified"] for row in receipt["sources"].values()), 0)
        self.assertEqual(receipt["terms"], [])

    def test_reusing_a_local_product_name_preserves_the_family(self):
        for product, family in (("丝绒带", "velvet ribbon"), ("雪纱带", "organza ribbon"),
                                ("铁丝边带", "wired ribbon"), ("缎面带", "satin ribbon")):
            with self.subTest(product=product):
                self.assertEqual(keywords.product_names(product)[0][0], family)
        for _, names in keywords.PRODUCTS:
            for label in names:
                with self.subTest(label=label):
                    self.assertEqual(keywords.product_names(label), (names,))

    def test_local_phrases_keep_the_buyer_type_and_product_scope(self):
        for product, market, mode, expected in (
            ("缎带 PRIVATE-49", "DE", "intermediary", "Satinband Handelsvertretung Deutschland"),
            ("Samtbänder", "AT", "retailer", "Samtband Einzelhandel Österreich"),
            ("ruban de velours", "FR", "intermediary", "ruban de velours agent commercial France"),
            ("cinta de terciopelo", "MX", "retailer", "cinta de terciopelo tienda México"),
        ):
            self.assertEqual(keywords.suggestions(product, market, mode)[0]["phrase"], expected)
        for product in ("wired headphones", "velvet sofas", "丝绒沙发", "canapé en velours", "sofá de terciopelo"):
            with self.subTest(product=product):
                self.assertEqual(keywords.suggestions(product, "ES", "intermediary"), [])
        self.fetch.assert_not_called()
