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

    def test_legacy_prospecting_route_refuses_non_loopback_peers_before_service_calls(self):
        with patch.object(service, "start") as start:
            response = self.client.post(
                reverse("prospect-discovery"),
                {"mode": "retailer", "product": "ribbon", "market": "UK"},
                REMOTE_ADDR="192.0.2.44",
            )
        self.assertEqual(response.status_code, 403)
        start.assert_not_called()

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

    def test_local_buyer_terms_preserve_mode_and_exclude_private_notes(self):
        from workbench.prospecting.keywords import suggestions
        with patch.object(pages,"fetch") as fetch:
            response=self.post("", "", product="欧根纱缎带 A991",market="德国")
            self.assertContains(response,"Organzaband Einzelhandel Deutschland")
            self.assertContains(response,"satin ribbon retail store Germany")
            self.assertFalse(any("A991" in row["phrase"] for row in response.context["suggestions"]))
            fetch.assert_not_called()
        self.assertEqual(suggestions("缎带","FR","intermediary")[0]["phrase"],
                         "ruban de satin agent commercial France")
        self.assertEqual(suggestions("丝绒","墨西哥","retailer")[0]["phrase"],
                         "cinta de terciopelo tienda México")
        self.assertFalse(suggestions("flowers","DE","retailer"))
        self.assertEqual(len(suggestions("礼品蝴蝶结","未覆盖市场","retailer")),4)
        self.assertEqual([s["phrase"] for s in suggestions("彩带、蝴蝶结、彩带","UK","retailer")],
                         ["gift ribbon retail store United Kingdom","gift bows retail store United Kingdom"])

    def test_empty_direct_site_is_not_a_failed_connection(self):
        url="https://empty.example/"
        with patch.object(pages,"fetch",return_value=doc(url,"<title>Empty</title><script>data()</script>")):
            response=self.post("direct",url)
            self.assertContains(response,"已读取网页，但没有可提取的正文或入口")

    def test_same_site_published_business_mailbox(self):
        url = "https://ribbonstore.example/"
        p = doc(url, "<a href='mailto:ribbons@ribbonstore.example'>Contact our ribbon desk</a>")
        _, _, evidence = routes.inspect(p, {"kind": "shop"}, "retailer", "ribbon", "US")
        self.assertIn(routes.fact("contact", "ribbons@ribbonstore.example", url), evidence)

    def test_browser_challenge_http_status_body_and_negative(self):
        from email.message import Message
        from unittest.mock import MagicMock

        for status, marker, html, error in [
            (403, "challenge", "", pages.ChallengeError),
            (
                200,
                "",
                "<title>Just a moment...</title><p>Enable JavaScript and cookies to continue</p>",
                pages.ChallengeError,
            ),
            (403, "", "", pages.SourceError),
            (404, "", "", pages.SourceError),
            (200, "", "<title>Just a moment...</title><p>A short story.</p>", None),
        ]:
            con = MagicMock()
            resp = con.getresponse.return_value.__enter__.return_value
            resp.status = status
            resp.headers = Message()
            resp.headers["Content-Type"] = "text/html"
            resp.headers["cf-mitigated"] = marker
            resp.read.return_value = html.encode()
            with (
                patch.object(pages.http.client, "HTTPSConnection", return_value=con),
                patch.object(
                    pages.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]
                ),
            ):
                if error:
                    with self.assertRaises(error) as raised:
                        pages.fetch("https://shop.example/")
                    self.assertIs(type(raised.exception), error)
                    self.assertEqual(raised.exception.status, status)
                else:
                    self.assertEqual(pages.fetch("https://shop.example/")["title"], "Just a moment...")

    def test_transcription_distinguishes_wholesale_from_buyer_and_manufacturer(self):
        notes = "Relaxing - Xmasmore\nWholesale Ribbon & Handmade Ribbon Bows: Easter, Xmas and more what you want!\nCollections / About Us / Product Request\ninfo@xmasmore.com"
        for usage in ("direct", "reference"):
            with patch.object(pages, "fetch", side_effect=pages.ChallengeError(403)) as fetch:
                r = self.post(usage, "xmasmore.com", notes=notes, market="unknown")
                self.assertContains(r, "网站要求浏览器验证")
                self.assertContains(r, "批发销售定位")
                self.assertContains(r, "采购身份待核实")
                self.assertNotContains(r, "自述采购需求")
                self.assertNotContains(r, "自述生产或经营工厂")
                self.post(usage, "xmasmore.com", notes=notes, market="unknown")
                self.assertEqual(fetch.call_count, 1 if usage == "direct" else 0)
            q = ProspectSearch.objects.get(site__usage=usage)
            self.assertEqual(q.site["notes"], [notes])
            self.assertFalse(q.companies.exists())
            if usage == "reference":
                self.assertTrue(any("bows" in v["term"] for v in q.site["terms"]))

    def test_wholesale_official_site_mixed_seller_and_unrelated_mail(self):
        from workbench.prospecting import sites

        self.assertFalse(
            sites.operator_facts(
                dict(
                    url="https://ribbon.example/",
                    aliases=["ribbon.example"],
                    notes=["Product Request; sales@elsewhere.example"],
                )
            )
        )
        for extra, status in [
            ("", "待核实"),
            ("<p>Our retail store is open to the public in London.</p>", "匹配"),
        ]:
            page = doc(
                "https://ribbon.example/",
                "<title>Wholesale Ribbon</title><p>Add to cart in London</p>" + extra,
            )
            _, _, facts = routes.inspect(page, {"kind": "shop"}, "retailer", "ribbon", "GB")
            self.assertEqual(routes.assess("retailer", facts)[0], status)

    def test_transcribed_negative_buying_and_mixed_role_clauses(self):
        from workbench.prospecting import sites

        def labels(note):
            return {
                f["label"]
                for f in sites.operator_facts(
                    dict(notes=[note], aliases=["seller.example"], url="https://seller.example/")
                )
            }

        self.assertEqual(
            labels("We are not a manufacturer; not open to the public; 不自产；不面向个人零售"), set()
        )
        self.assertEqual(labels("Looking for wholesale suppliers"), set())
        self.assertEqual(
            labels("Wholesale ribbons; our retail store is open to the public"),
            {"批发销售定位", "自述面向个人零售"},
        )
        self.assertIn("自述生产或经营工厂，可能为上游供应商", labels("We are a ribbon manufacturer."))

    def test_legacy_challenge_cache_never_becomes_evidence(self):
        from workbench.models import ProspectPage

        url = "https://blocked.example/"
        ProspectPage.objects.create(
            identity=pages.digest(pages.canonical(url)),
            url=url,
            content=doc(url, "<title>Just a moment...</title><p>Checking your browser</p>"),
        )
        with patch.object(pages, "fetch") as fetch:
            r = self.post("direct", url)
            self.assertContains(r, "网站要求浏览器验证")
            self.assertNotContains(r, "Cloudflare")
            fetch.assert_not_called()
        self.assertFalse(ProspectSearch.objects.get().companies.exists())

    def test_explicit_site_recheck_recovers_challenge_without_resubmission_fetch(self):
        from email.message import Message
        from unittest.mock import MagicMock
        from workbench.models import ProspectPage

        for usage in ("direct", "reference"):
            url = f"https://{usage}.example/"
            con = MagicMock()
            reply = con.getresponse.return_value.__enter__.return_value
            reply.status = 403
            reply.headers = Message()
            reply.headers["cf-mitigated"] = "challenge"
            reply.headers["Content-Type"] = "text/html"
            with (
                patch.object(pages.http.client, "HTTPSConnection", return_value=con),
                patch.object(
                    pages.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]
                ),
            ):
                r = self.post(usage, url, notes="public ribbon note", market="unknown")
                self.assertContains(r, "Cloudflare 网站要求浏览器验证")
                self.assertContains(r, "重新检查此网站一次")
                self.post(usage, url, notes="public ribbon note", market="unknown")
                self.assertEqual(con.request.call_count, 1)
                q = ProspectSearch.objects.get(site__usage=usage)
                endpoint = reverse("prospect-discovery") + "?search=" + q.criteria

                def recheck():
                    return self.client.post(
                        endpoint, {"action": "recheck_site", "pass_id": q.passes.last().pk}, follow=True
                    )

                r = recheck()
                self.assertContains(r, "Cloudflare 网站要求浏览器验证")
                self.assertEqual(con.request.call_count, 2)
                current = q.passes.last().pk
                reply.status = 200
                del reply.headers["cf-mitigated"]
                reply.read.return_value = (
                    b"<title>Independent shop</title><p>Visit our shop for velvet ribbon in London.</p>"
                )
                r = recheck()
                self.assertContains(r, "已读取")
                self.assertNotContains(r, "重新检查此网站一次")
                self.client.post(endpoint, {"action": "recheck_site", "pass_id": current}, follow=True)
                self.assertEqual(con.request.call_count, 3)
                q.refresh_from_db()
                self.assertEqual(q.site["notes"], ["public ribbon note"])
                page = ProspectPage.objects.get(identity=pages.digest(pages.canonical(url)))
                self.assertEqual(page.content["title"], "Independent shop")
                self.assertEqual(q.companies.count(), 1 if usage == "direct" else 0)
