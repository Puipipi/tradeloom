"""Do not blend organizations merely because a directory hosts both profiles."""
import json

from django.test import TestCase

from workbench.prospecting import pages, routes, service


class OrganizationAttributionTests(TestCase):
    url = "https://listing.example/buyer"

    def setUp(self):
        self.buyer = {"@type": "Store", "@id": self.url + "#buyer", "url": self.url,
                      "description": "Buyer store", "email": "sales@listing.example",
                      "contactPoint": {"telephone": "1000001111"},
                      "sameAs": "https://instagram.com/buyer_store"}
        self.agent = {"@type": "Organization", "@id": self.url + "#agency", "url": self.url + "/agency",
                      "description": "Intermediary profile", "email": "info@listing.example",
                      "telephone": "1000002222", "sameAs": "https://instagram.com/agency_profile"}
        self.page = {"@type": "WebPage", "url": self.url, "mainEntity": {"@id": "#buyer"}}

    @staticmethod
    def ld(*nodes):
        return '<script type="application/ld+json">' + json.dumps({"@graph": nodes}) + '</script>'

    def read(self, html, mode="retailer", origin=None):
        parser = pages.PageParser(self.url)
        parser.feed(html)
        job = routes.task(origin or self.url, "shop" if mode == "retailer" else "agency", 90,
                          "合成页面", website=origin or self.url)
        return routes.inspect(parser.document(), job, mode, "ribbon", "GB")

    def test_explicit_main_organization_limits_saved_contacts_across_graphs_and_scripts(self):
        for html in (
            self.ld(self.page, self.agent, self.buyer),
            "<main>" + self.ld(self.buyer, self.page) + "</main><footer>" + self.ld(self.agent) + "</footer>",
        ):
            with self.subTest(html=html[:50]):
                name, website, facts = self.read(html)
                self.assertCountEqual([f["quote"] for f in facts], [
                    "Buyer store", "sales@listing.example", "1000001111", "https://instagram.com/buyer_store"])
                self.assertTrue(all(f["url"] == self.url for f in facts))
                self.assertEqual(routes.assess("retailer", facts, "ribbon")[0], "待核实")
                search = service.start("retailer", "ribbon", "GB")
                company, _ = service.record_company(search, name, website, pages.host(website), facts, {})
                company.refresh_from_db()
                self.assertEqual(company.evidence, facts)

    def test_unresolved_or_contradictory_entities_preserve_products_without_guessing_contacts(self):
        product = {"@type": "Product", "name": "Synthetic satin"}
        other = dict(self.page, mainEntity={"@id": "#agency"})
        for declarations in ([], [dict(self.page, url="https://listing.example/elsewhere")],
                             [self.page, other], [dict(self.page, mainEntity={"@id": "#unknown"})],
                             [dict(self.page, mainEntity=[self.page["mainEntity"], other["mainEntity"]])],
                             [self.page, dict(self.agent, **{"@id": self.buyer["@id"]})]):
            with self.subTest(declarations=declarations):
                _, _, facts = self.read(self.ld(self.agent, self.buyer, product, *declarations))
                self.assertEqual(facts, [routes.fact("product_line", "Synthetic satin", self.url)])

    def test_final_page_selects_intermediary_by_explicit_reference_independent_of_retailer_mode(self):
        page = dict(self.page, mainEntity={"@id": self.agent["@id"]})
        html = self.ld(self.buyer, self.agent, page)
        for mode in ("retailer", "intermediary"):
            _, website, facts = self.read(html, mode, "https://previous.example/")
            self.assertEqual(website, self.url)
            self.assertCountEqual([f["quote"] for f in facts if f["kind"] != "listing"], [
                "Intermediary profile", "info@listing.example", "1000002222", "https://instagram.com/agency_profile"])
            self.assertTrue(all(f["url"] == self.url for f in facts if f["kind"] != "listing"))
            self.assertEqual(routes.assess(mode, facts, "ribbon")[0], "待核实")

    def test_partial_graph_does_not_promote_the_only_organization_read(self):
        for extra in (self.ld(*([{"@type": "Thing"}] * 49), self.agent),
                      self.ld(dict(self.agent, description="x" * 262144))):
            with self.subTest(length=len(extra)):
                _, _, facts = self.read(self.ld(self.buyer) + extra)
                self.assertEqual(facts, [])

    def test_unrelated_footer_cannot_supply_offsite_contact_data(self):
        other = dict(self.agent, url="https://vendor.example/")
        html = ("<main>" + self.ld(self.buyer) + "</main>"
                '<footer><a href="mailto:info@vendor.example">Vendor</a>' + self.ld(other) + "</footer>")
        _, _, facts = self.read(html)
        self.assertEqual([f["quote"] for f in facts if f["kind"] == "contact"], ["sales@listing.example"])
        self.assertEqual([f["quote"] for f in facts if f["kind"] == "phone"], ["1000001111"])
        self.assertNotIn("agency_profile", str(facts))
