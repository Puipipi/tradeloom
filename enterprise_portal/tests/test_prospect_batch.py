"""Offline review only. No public client or real prospect data."""
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal import prospect_batch
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ProspectCompany, ProspectSearch
from workbench.prospecting import pages, service


class ProspectBatchTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("enterprise-prospect-discovery")
        self.owner = User.objects.create_superuser("batch-owner", email="one@example.test")
        self.peer = User.objects.create_superuser("batch-peer", email="two@example.test")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        page = self.client.get(self.url)
        self.assertContains(page, 'id="batch-search"')
        self.assertNotContains(page, 'href="https://www.google.com/')
        self.data = {"batch-mode": "retailer", "batch-markets": ["DE", "FR"], "batch-products": ["缎带", "丝绒带"],
                     "batch-crafts": ["print", "foil"], "batch-engines": ["Google", "Bing"],
                     "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value, "batch-approved": "on"}
        for module, name in ((service, "start"), (service, "advance"), (pages, "fetch")):
            guard = patch.object(module, name, side_effect=AssertionError("Unexpected search"))
            guard.start()
            self.addCleanup(guard.stop)

    def plan(self, **kw):
        return self.client.post(self.url, {**self.data, **{"batch-" + k: v for k, v in kw.items()}})

    def test_language_variants_engine_urls_and_role_isolation(self):
        page = self.plan()
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertNotIn("checked", str(page.context["batch_form"]["approved"]))
        terms = page.context["plan"]["terms"]
        self.assertEqual(len({t["url"] for t in terms}), 32)
        self.assertContains(page, 'rel="noopener noreferrer" href="https://www.google.com/search?', count=16)
        self.assertContains(page, "Satinband Einzelhandel Deutschland bedruckt")
        self.assertContains(page, "ruban de velours magasin France marquage à chaud")
        self.assertContains(page, "velvet ribbon retail store Germany foil stamped")
        self.assertNotContains(page, "Handelsvertretung")
        for term in terms:
            query = parse_qs(urlsplit(term["url"]).query)
            self.assertEqual(query["q"], [term["phrase"]])
            region = "de" if term["region"] == "德国" else "fr"
            if term["engine"] == "Google":
                self.assertEqual(query["gl"], [region])
                self.assertEqual(query["hl"], ["en" if term["language"] == "英语" else region])
            else:
                self.assertEqual(query["cc"], [region])
        other = self.plan(mode="intermediary", engines=["Qwant"])
        self.assertContains(other, "Satinband Handelsvertretung Deutschland bedruckt")
        self.assertNotContains(other, "Einzelhandel")
        self.assertContains(other, 'href="https://www.qwant.com/?q=')
        self.assertFalse(ProspectSearch.objects.exists())

    def test_all_products_regions_have_usable_queries_and_large_selection_is_refused(self):
        for code in prospect_batch.REGIONS:
            page = self.plan(markets=[code], products=prospect_batch.PRODUCTS, crafts=[], engines=["Google"])
            self.assertIn(len(page.context["plan"]["terms"]), [7, 14])
            self.assertGreaterEqual(len(set(t["phrase"] for t in page.context["plan"]["terms"])), 7)
        page = self.plan(engines=["Google", "Bing", "Qwant"])
        self.assertContains(page, "组合超过 36 条")
        self.assertNotContains(page, 'href="https://www.google.com/')

    def test_image_queue_no_url_in_link_or_image_no_local_upload(self):
        urls = "https://IMG.example/red.png\nhttps://img.example/red.png\nhttps://img.example/blue.JPG"
        page = self.plan(products=[], engines=[], photos=urls)
        self.assertEqual(page.context["plan"]["photos"], ["https://img.example/red.png", "https://img.example/blue.JPG"])
        self.assertContains(page, 'href="https://images.google.com/"', count=2)
        self.assertContains(page, 'href="https://www.bing.com/visualsearch"', count=2)
        self.assertContains(page, "可能保存")
        self.assertNotContains(page, 'src="https://img.example/')
        self.assertNotContains(page, 'href="https://img.example/')
        self.assertNotContains(page, "img.example%2F")
        self.assertFalse(ProspectSearch.objects.exists())
        for invalid in ("file:///C:/local.jpg", "https://localhost/a.jpg", "https://127.0.0.1/p.jpg",
                        "https://app.local/private.jpg", "https://name:pass@img.example/p.jpg",
                        "https://img.example/p.png?token=x", "https://img.example/../p.png",
                        "https://img.example/%20.jpg", "https://img.example/admin/p.jpg",
                        "https://img.example/p.png#x", "https://img.example/p.svg", "http://img.example/x.jpg",
                        "\n".join(f"https://img.example/{i}.png" for i in range(11))):
            with self.subTest(invalid=invalid):
                rejected = self.plan(photos=invalid)
                self.assertTrue(rejected.context["batch_form"].errors)
                self.assertNotContains(rejected, 'href="https://images.google.com/"')
                self.assertNotContains(rejected, 'href="https://www.google.com/')

    def test_ecosia_local_review_and_saved_german_channel(self):
        page = self.plan(mode="intermediary", markets=["DE"], products=["缎带"],
                         crafts=["foil"], engines=["Ecosia"])
        self.assertContains(page, 'rel="noopener noreferrer" href="https://www.ecosia.org/search?q=', count=2)
        self.assertNotContains(page, 'name="provider-token"')
        german, english = page.context["plan"]["terms"]
        self.assertEqual(german["phrase"], "Satinband Handelsvertretung Deutschland Folienprägung")
        self.assertEqual(english["phrase"], "satin ribbon sales representative Germany foil stamped")
        for term in (german, english):
            url = urlsplit(term["url"])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "www.ecosia.org", "/search"))
            self.assertEqual(parse_qs(url.query), {"q": [term["phrase"]]})
        saved = self.client.post(self.url, {
            "manual-channel": "Ecosia", "manual-market": german["region"], "manual-mode": "intermediary",
            "manual-language": german["language"], "manual-phrase": german["phrase"],
            "csrfmiddlewaretoken": self.data["csrfmiddlewaretoken"]})
        page = self.client.get(saved.url)
        self.assertEqual(page.context["batch_form"].initial,
                         {"mode": "intermediary", "markets": ["DE"], "engines": ["Ecosia"]})
        self.assertNotContains(page, 'href="https://www.ecosia.org/')
        self.assertEqual(page.context["history"].paginator.count, 0)
        self.assertEqual(page.context["channel_form"]["phrase"].value(), german["phrase"])

    def test_saved_engine_reuse_separate_from_history(self):
        term = self.plan().context["plan"]["terms"][0]
        post = {"manual-" + key: val for key, val in dict(mode="retailer", market=term["region"],
                phrase=term["phrase"], language=term["language"], channel=term["engine"]).items()}
        post["csrfmiddlewaretoken"] = self.data["csrfmiddlewaretoken"]
        saved = self.client.post(self.url, post)
        self.assertEqual(self.client.post(self.url, post).url, saved.url)
        page = self.client.get(saved.url)
        self.assertEqual(page.context["batch_form"].initial,
                         {"mode": "retailer", "markets": ["DE"], "engines": ["Google"]})
        self.assertNotContains(page, 'href="https://www.google.com/')
        self.assertEqual(page.context["history"].paginator.count, 0)
        self.assertEqual(ProspectSearch.objects.count(), 1)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(saved.url).status_code, 404)

    def test_same_domain_different_languages_original_records_and_sources_preserved(self):
        def record(owner, code, role="retailer", host="shop.example"):
            search = ProspectSearch.objects.create(owner_key=str(owner.pk), criteria=pages.digest(code),
                                                   mode=role, market=code, product="gift ribbon")
            url = f"https://{host}/{code}/"
            service.record_company(search, code, url, pages.host(url),
                                   [{"kind": "product", "url": url, "quote": code}], {})
            return search

        first = record(self.owner, "DE")
        second = record(self.owner, "EN", host="www.shop.example")
        record(self.owner, "FR", "intermediary")
        record(self.peer, "ES")
        record(self.owner, "US", host="other.example")
        page = self.plan()
        self.assertEqual(list(page.context["same_sites"]), ["shop.example"])
        grouped = page.context["same_sites"]["shop.example"]
        self.assertEqual([row.search for row in grouped], [first, second])
        self.assertEqual([row.evidence[0]["url"] for row in grouped],
                         ["https://shop.example/DE/", "https://www.shop.example/EN/"])
        self.assertEqual(ProspectCompany.objects.count(), 5)
        self.assertContains(page, "<strong>shop.example</strong>", count=1)
        self.assertFalse(self.plan(mode="intermediary").context["same_sites"])

    def test_consent_authority_and_action_isolation(self):
        for extra in ({"batch-approved": ""}, {"batch-approved": ["on", "on"]},
                      {"batch-products": ["缎带", "缎带"]}, {"action": "retry"}, {"email_version": "v"},
                      {"mode": "retailer"}, {"manual-remove": "1"}, {"upload": SimpleUploadedFile("a.jpg", b"x")}):
            self.assertEqual(self.client.post(self.url, {**self.data, **extra}).status_code, 400)
        self.assertEqual(self.client.post(self.url + "?history_page=1", self.data).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.data, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.client.post(self.url, {**self.data, "csrfmiddlewaretoken": ""}).status_code, 403)
        for kw in ({"products": ["PRIVATE"]}, {"markets": ["unapproved"]}, {"engines": ["https://untrusted.example/"]}):
            self.assertNotContains(self.plan(**kw), 'href="https://www.google.com/')
        self.client.force_login(User.objects.create_user("unscoped"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertFalse(ProspectSearch.objects.exists())
