from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from workbench.models import ProspectSearch
from workbench.prospecting import pages, routes, service
from workbench.tests.test_prospect_discovery import doc


class OrdinarySites(TestCase):
    def post(self, usage, url, notes="", product="ribbon", market="UK"):
        return self.client.post(
            reverse("prospect-discovery"),
            dict(usage=usage, url=url, notes=notes, product=product, market=market, mode="retailer"),
            follow=True,
        )

    def test_direct_physical_store_and_about_manufacturer(self):
        def load(url, **kwargs):
            if url.endswith("/about"):
                html = "<p>Our company is a ribbon and bow manufacturer in London.</p>"
            else:
                html = "<p>Satin ribbon</p><button>Add to cart</button><a href='/about'>About</a>"
            return doc(url, html)

        with patch.object(pages, "fetch", side_effect=load):
            self.assertContains(self.post("direct", "factory.example"), "排除")
        q = ProspectSearch.objects.get()
        self.assertEqual(q.companies.count(), 1)
        self.assertTrue(
            any(
                f["kind"] == "manufacturer" and f["url"].endswith("/about")
                for f in q.companies.get().evidence
            )
        )
        page = doc(
            "https://retail.example/",
            "<p>Visit our shop in London to see our wired velvet ribbon. Inquiries welcome.</p>",
        )
        _, _, facts = routes.inspect(page, {"kind": "shop"}, "retailer", "ribbon", "GB")
        self.assertEqual(routes.assess("retailer", facts)[0], "匹配")

    def test_blocked_reference_resume_uses_scoped_term_and_keeps_prior_search(self):
        origin = "https://sample.example/"
        target = "https://independent.example/"

        def load(url, **kwargs):
            if url == origin:
                raise pages.SourceError("来源返回 HTTP 403", 403)
            if url == routes.US_SHOPS:
                return doc(
                    url,
                    "<p><a href='https://irrelevant.example/'>Unrelated</a> -- Other fabrics</p>"
                    "<p><a href='"
                    + target
                    + "'>Supplier</a> -- French wired, vintage velvet, ombre ribbons.</p>",
                )
            return doc(url, "<p>Our retail store in Ohio sells wired velvet ribbon.</p>")

        prior = service.start("retailer", "ribbon", "US")
        with patch.object(pages, "fetch", side_effect=load) as fetch:
            self.post("reference", origin, market="US")
            self.post("reference", origin, market="US", notes="带铁丝边的丝绒彩带、手绑礼品蝴蝶结")
            response = self.post("reference", origin, market="US", notes="带铁丝边的丝绒彩带、手绑礼品蝴蝶结")
            self.assertContains(response, "wired velvet ribbon")
            self.assertContains(response, "hand tied gift bows")
            calls = [c.args[0] for c in fetch.call_args_list]
            self.assertEqual(calls.count(origin), 1)
            self.assertEqual(calls.count(target), 1)
            self.assertNotIn("https://irrelevant.example/", calls)
        self.assertEqual(ProspectSearch.objects.count(), 2)
        self.assertFalse(prior.companies.exists())
        q = ProspectSearch.objects.exclude(pk=prior.pk).get()
        self.assertEqual(q.companies.get().website, target)

    def test_partners_from_unknown_reference_and_no_platform_or_reference_lead(self):
        root = "https://maker.example/"
        partner = "https://newstore.example/"

        def load(u, **kwargs):
            if u == root:
                return doc(u, "<a href='/stockists'>Where to buy</a>")
            if u.endswith("/stockists"):
                return doc(
                    u,
                    "<header><a href='https://press.example/'>Press</a></header>"
                    "<a href='https://www.maker.example/'>Our company</a><a href='"
                    + partner
                    + "'>Local shop</a>"
                    "<footer><a href='https://designer.example/'>Designer</a></footer>",
                )
            return doc(u, "<p>Visit our shop in London. Velvet ribbon.</p>")

        with patch.object(pages, "fetch", side_effect=load) as fetch:
            self.post("reference", root, market="other market")
            self.assertEqual({c.args[0] for c in fetch.call_args_list}, {root, root + "stockists", partner})
        c = ProspectSearch.objects.get().companies.get()
        self.assertEqual(c.website, partner)
        self.assertTrue(any(f["url"] == root + "stockists" for f in c.evidence))

    def test_invalid_url_and_denied_direct_operator_notes(self):
        self.assertContains(self.post("direct", "http://127.0.0.1/"), "请输入有效")
        with patch.object(pages, "fetch", side_effect=pages.SourceError("来源返回 HTTP 403", 403)) as fetch:
            self.post("direct", "sample.example")
            self.assertContains(
                self.post("direct", "sample.example", notes="Factory providing OEM products"), "可能为上游"
            )
            self.assertEqual(fetch.call_count, 1)
            self.assertFalse(ProspectSearch.objects.get().companies.exists())

    def test_legacy_cgi_and_unsafe_redirect_never_dial(self):
        search = service.start("retailer", "ribbon", "US")
        search.frontier = [
            routes.task("https://www.020.co.uk/cgi-bin/search.cgi?q=ribbon", "directory", 99, "old")
        ]
        search.save()
        with patch.object(pages, "fetch") as fetch:
            service.advance(search.pk)
            fetch.assert_not_called()
        self.assertFalse(pages.safe_url("https://www.020.co.uk/cgi-bin/search.cgi?q=test"))

    def test_official_manufacturer_and_retailer_scope(self):
        for wording in (
            "Xmasmore is a manufacturer of gifts.",
            "We are a ribbon and bow manufacturer.",
            "Our own production lines produce gift ribbons.",
            "OEM/ODM services offered.",
        ):
            page = doc(
                "https://maker.example/",
                "<p>" + wording + "</p><p>Our sales agents supply gift shops in London.</p>",
            )
            for mode in ("intermediary", "retailer"):
                _, _, evidence = routes.inspect(page, {"kind": "shop"}, mode, "ribbon", "GB")
                self.assertEqual(routes.assess(mode, evidence)[0], "排除", (wording, mode))

    def test_direct_and_reference_child_redirect_boundary(self):
        from unittest.mock import MagicMock
        from email.message import Message

        transport = MagicMock()
        redirect = transport.getresponse.return_value.__enter__.return_value
        redirect.status = 302
        redirect.headers = Message()
        redirect.headers["Location"] = "https://other.example/"
        with (
            patch.object(pages.http.client, "HTTPSConnection", return_value=transport),
            patch.object(pages.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
        ):
            with self.assertRaisesMessage(pages.SourceError, "其他域名"):
                pages.fetch("https://retailer.example/about", allowed_hosts=("retailer.example",))
            self.assertEqual(transport.request.call_count, 1)

    def test_specific_notes_reassess_existing_without_model_or_refetch(self):
        q = service.start("retailer", "ribbon", "UK", "reference", "https://maker.example/")
        company = q.companies.create(
            name="Store",
            identity="a",
            website="https://shop.example/",
            evidence=[
                routes.fact(k, v, "https://shop.example/")
                for k, v in (
                    ("product", "satin ribbon"),
                    ("channel", "our retail store"),
                    ("territory", "London"),
                )
            ],
            assessment={"status": "匹配", "contact": False},
        )
        with patch.object(pages, "fetch") as fetch:
            service.start(
                "retailer", "ribbon", "UK", "reference", "https://maker.example/", "wired velvet ribbon"
            )
            fetch.assert_not_called()
        company.refresh_from_db()
        self.assertEqual(company.assessment["status"], "待核实")

    def test_same_site_published_business_mailbox(self):
        url = "https://ribbonstore.example/"
        p = doc(url, "<a href='mailto:ribbons@ribbonstore.example'>Contact our ribbon desk</a>")
        _, _, evidence = routes.inspect(p, {"kind": "shop"}, "retailer", "ribbon", "US")
        self.assertIn(routes.fact("contact", "ribbons@ribbonstore.example", url), evidence)
