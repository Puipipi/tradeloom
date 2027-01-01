"""Offline prospecting with supplied sites. Never contact a search engine or create a buyer."""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from workbench.models import ProspectSearch
from workbench.prospecting import local_model, pages, service
from workbench.tests.test_prospect_discovery import doc


class GermanProspectingTests(TestCase):
    def setUp(self):
        model = patch.object(local_model, "assess", return_value=({}, None, "offline"))
        model.start()
        self.addCleanup(model.stop)

    def test_german_terms_without_a_supplied_site_never_claim_a_search(self):
        with patch.object(pages, "fetch") as read:
            response = self.client.post(reverse("prospect-discovery"), {
                "mode": "retailer", "market": "德国", "product": "缎带 PRIVATE-49",
            }, follow=True)
        read.assert_not_called()
        self.assertContains(response, "Satinband Einzelhandel Deutschland")
        self.assertContains(response, "未接入德国搜索引擎")
        result = ProspectSearch.objects.get()
        self.assertEqual(result.passes.get().receipt["fetched"], 0)
        self.assertFalse(result.companies.exists())

    def test_direct_site_uses_translated_terms_without_query_or_other_domains(self):
        root = "https://synthetic.example/"
        leaf = root + "satin"
        home = """
          <a href="/satin">Satinbänder</a><a href="/wrong">Samtband</a>
          <a href="/satin">Satinbänder</a><a href="/shop?q=1">Satinband</a>
          <a href="https://outside.example/">Satinband</a>
          <a href="/account">Satinband</a><form action="/search"><input name="q"></form>"""
        body = """<p>Satinband aus Polyester</p><p>Wir verkaufen an Privatkunden.</p>
                  <p>Wir liefern nach Deutschland.</p>"""
        def load(url, **kwargs):
            self.assertIn(url, (root, leaf))
            if url == leaf:
                self.assertEqual(kwargs["allowed_hosts"], ("synthetic.example",))
            return doc(url, home if url == root else body)

        with patch.object(pages, "fetch", side_effect=load) as read:
            result = service.start("retailer", "缎带 PRIVATE-49", "德国", "direct", root)
            receipt = service.advance(result.pk).receipt
            self.assertEqual([c.args[0] for c in read.call_args_list], [root, leaf])
            self.assertEqual(receipt["fetched"], 2)
            self.assertNotIn("PRIVATE-49", str(receipt["steps"]))
            self.assertIn("德语", receipt["steps"][1]["reason"])
            company = result.companies.get()
            self.assertEqual(company.assessment["status"], "匹配")
            self.assertTrue(any(f["kind"] == "product" and f["url"] == leaf
                                and f["quote"] == "Satinband aus Polyester" for f in company.evidence))
            service.advance(result.pk)
            self.assertEqual(read.call_count, 2)

    def check_site(self, text, *, mode="retailer", product="satin ribbon", market="DE"):
        url = f"https://fixture{ProspectSearch.objects.count()}.example/"
        with patch.object(pages, "fetch", return_value=doc(url, text)):
            result = service.start(mode, product, market, "direct", url)
            service.advance(result.pk)
        return result.companies.first()

    def test_retailer_and_sales_agent_need_different_positive_evidence(self):
        agency = ("<p>Wir sind eine Handelsvertretung für Satinbänder.</p>"
                  "<p>Wir betreuen den Einzelhandel in Deutschland.</p>")
        sale = ("<p>Organzaband</p><p>Verkauf an Endverbraucher.</p>"
                "<p>Versand innerhalb Deutschlands.</p>")
        agent = self.check_site(agency, mode="intermediary", market="Deutschland")
        self.assertIsNotNone(agent)
        self.assertEqual(agent.assessment["status"], "匹配")
        self.assertEqual(self.check_site(sale, product="欧根纱", market="Germany").assessment["status"], "匹配")
        for page, mode in ((agency, "retailer"), (sale, "intermediary")):
            record = self.check_site(page, mode=mode, product="ribbon")
            self.assertTrue(record is None or record.assessment["status"] != "匹配")

    def test_restricted_or_negative_evidence_is_not_a_match(self):
        retail = "<p>Wir verkaufen an Privatkunden.</p>"
        geo = "<p>Wir liefern nach Deutschland.</p>"
        goods = "<p>Satinband</p>"
        for html in (
            goods + retail + "<p>Land auswählen: Deutschland</p>",
            goods + retail + "<p>Wir liefern nicht nach Deutschland.</p>",
            goods + geo + "<p>Kein Verkauf an Privatkunden.</p>",
            goods + geo + "<p>Verkauf an Privatkunden ausgeschlossen.</p>",
            goods + geo + "<p>Wir sind Großhändler.</p><button>Add to cart</button>",
            goods + geo + "<p>Nur für Gewerbekunden.</p><button>In den Warenkorb</button>",
            "<p>Kein Satinband verfügbar.</p>" + retail + geo,
            "<p>Samtband</p>" + retail + geo,
            "<p><a href='https://outside.example/'>Satinband</a></p>" + retail + geo,
            goods + "<p>Wir sind Hersteller.</p><button>In den Warenkorb</button>" + geo,
        ):
            with self.subTest(html=html):
                record = self.check_site(html)
                self.assertTrue(record is None or record.assessment["status"] != "匹配")
        agent = self.check_site(goods + "<p>Wir suchen eine Handelsvertretung.</p>"
                                "<p>Wir betreuen den Einzelhandel in Deutschland.</p>", mode="intermediary")
        self.assertTrue(agent is None or agent.assessment["status"] != "匹配")
        for product, market in (("wired satin ribbon", "DE"), ("satin ribbon", "UK")):
            record = self.check_site(goods + geo + retail, product=product, market=market)
            self.assertTrue(record is None or record.assessment["status"] != "匹配")

    def test_explicit_negation_is_not_recovered_as_a_literal_product_hit(self):
        record = self.check_site("<p>Kein Satinband verfügbar.</p><p>Verkauf an Privatkunden.</p>"
                                 "<p>Versand nach Deutschland.</p>", product="Satinband")
        self.assertTrue(record is None or record.assessment["status"] != "匹配")

    def test_agent_role_can_be_proved_on_a_separate_same_site_page(self):
        root = "https://representation.example/"
        about = root + "about"
        home = "<p>Ripsbänder</p><a href='/about'>Über uns</a>"
        role = "<p>Wir sind eine Handelsagentur.</p><p>Wir beliefern den Einzelhandel in Deutschland.</p>"
        with patch.object(pages, "fetch", side_effect=[doc(root, home), doc(about, role)]) as read:
            result = service.start("intermediary", "Ripsbänder", "德国", "direct", root)
            receipt = service.advance(result.pk).receipt
            self.assertEqual([c.args[0] for c in read.call_args_list], [root, about])
            self.assertEqual(receipt["fetched"], 2)
            agency = result.companies.get()
            self.assertEqual(agency.assessment["status"], "匹配")
            self.assertIn(("role", about), {(f["kind"], f["url"]) for f in agency.evidence})

    def test_failed_read_is_never_reported_as_verified_or_retried_by_translation(self):
        with patch.object(pages, "fetch", side_effect=pages.SourceError("offline", 403)) as read:
            result = service.start("retailer", "Satinband", "DE", "direct", "https://limited.example/")
            receipt = service.advance(result.pk).receipt
            self.assertEqual(read.call_count, 1)
            self.assertEqual(receipt["fetched"], 0)
            self.assertFalse(receipt["steps"])
            self.assertNotIn("已核对", receipt["next"])
            self.assertFalse(result.companies.exists())

    def test_owner_scope_and_operator_notes_do_not_supply_public_evidence(self):
        owner, stranger = SimpleNamespace(pk=101), SimpleNamespace(pk=202)
        root = "https://notes.example/"
        notes = "Satinband. Wir verkaufen an Privatkunden. Wir liefern nach Deutschland."
        with patch.object(pages, "fetch", return_value=doc(root, "<p>Willkommen.</p>")) as read:
            result = service.start("retailer", "satin ribbon", "DE", "direct", root, notes, owner=owner)
            with self.assertRaises(ProspectSearch.DoesNotExist):
                service.advance(result.pk, owner=stranger)
            read.assert_not_called()
            service.advance(result.pk, owner=owner)
            read.assert_called_once_with(root)
            self.assertFalse(result.companies.exists())
