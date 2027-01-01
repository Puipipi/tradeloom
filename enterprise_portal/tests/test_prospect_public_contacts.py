"""Owner discovery and contact review through the real parser and PostgreSQL models."""
from datetime import date
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ProspectCompany, ProspectPage, ProspectSearch
from workbench.prospecting import local_model, pages, service


def structured(*entities):
    return '<script type="application/ld+json">' + json.dumps({"@graph": entities}) + "</script>"


def public_catalog(label):
    root = f"https://{label}.example/"
    return (f"<title>{label} ribbons</title><p>Visit our retail shop for satin ribbon in London.</p>"
            + structured({"@type": "Store", "url": root, "description": label + " craft retailer"},
                         {"@type": "ProductGroup", "name": label + " satin", "category": "Ribbon",
                          "hasVariant": [{"@type": "Product", "color": "Blue", "size": "12 mm"}]},
                         {"@type": "Product", "url": "https://foreign.example/", "name": "Outside product"})
            + '<a href="/contact">Contact us</a>'
              '<a href="https://offsite.example/contact">Contact us</a>')


def public_contacts(label, phone):
    url = f"https://{label}.example/contact"
    return (f"<title>{label} desk</title><p>Public trade enquiries</p>"
            + structured({"@type": "ContactPage", "url": url, "mainEntity": {"@id": "#shop"}},
                         {"@type": "Organization", "@id": url + "#shop", "url": url,
                          "contactPoint": {"@type": "ContactPoint", "email": f"sales@{label}.example",
                                           "telephone": phone},
                          "sameAs": [f"https://instagram.com/{label}_store?ref=ignored",
                                     "https://facebook.com/share"]},
                         {"@type": "Organization", "@id": url + "#other", "url": url + "/other",
                          "email": f"info@{label}.example", "telephone": "1000009999",
                          "sameAs": "https://instagram.com/other_store"}))


class ContactFixture(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("enterprise-prospect-discovery")
        self.owner = User.objects.create_superuser("contacts", email="office@example.test")
        self.client = self.login(self.owner)
        self.sources = {}
        self.read = self.enterContext(patch.object(pages, "fetch", side_effect=self.synthetic_page))
        self.ranking = self.enterContext(patch.object(local_model, "assess", return_value=({}, None, "offline")))

    def login(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        self.assertEqual(client.get(self.url).status_code, 200)
        return client

    def synthetic_page(self, url, **kwargs):
        self.assertIn(url, self.sources)
        value = self.sources[url]
        if isinstance(value, pages.SourceError):
            raise value
        parser = pages.PageParser(url)
        parser.feed(value)
        parser.close()
        return parser.document()

    def post(self, path, client=None, **data):
        client = client or self.client
        return client.post(path, dict(data, csrfmiddlewaretoken=client.cookies["csrftoken"].value))

    def discover(self, url):
        result = self.post(self.url, mode="retailer", product="satin ribbon", market="UK", usage="direct", url=url)
        self.assertEqual(result.status_code, 302)
        search = ProspectSearch.objects.get(owner_key=str(self.owner.pk), site__url=url)
        self.assertEqual(result.url, self.url + "?search=" + search.criteria)
        return search, result.url


class PublicContactDiscoveryTests(ContactFixture):
    def test_two_catalogs_follow_only_their_own_contact_pages_and_keep_attribution(self):
        records = []
        for label, phone in (("alpha", "1000001111"), ("beta", "1000002222")):
            root = f"https://{label}.example/"
            contact = root + "contact"
            self.sources[root] = public_catalog(label)
            self.sources[contact] = public_contacts(label, phone)
            search, path = self.discover(root)
            company = search.companies.get()
            self.assertEqual(company.identity, pages.digest(label + ".example"))
            self.assertTrue(company.assessment["contact"])
            expected = {("company_intro", label + " craft retailer", root),
                        ("product_line", label + " satin · Ribbon · 规格示例 Blue / 12 mm", root),
                        ("contact_page", "Contact us", contact),
                        ("contact", f"sales@{label}.example", contact), ("phone", phone, contact),
                        ("social", f"https://instagram.com/{label}_store", contact)}
            observed = {(f["kind"], f["quote"], f["url"]) for f in company.evidence
                        if f["kind"] in {k for k, _, _ in expected}}
            self.assertEqual(observed, expected)
            self.assertEqual(search.passes.get().receipt["fetched"], 2)
            records.append((path, label, phone))
        self.assertEqual([call.args[0] for call in self.read.call_args_list], list(self.sources))
        self.assertEqual(ProspectCompany.objects.count(), 2)
        for path, label, phone in records:
            html = self.client.get(path)
            self.assertIn("no-store", html["Cache-Control"])
            for value in (f"sales@{label}.example", phone, label + " craft retailer",
                          "Blue / 12 mm", label + "_store", "归属待核实"):
                self.assertContains(html, value)
            # History titles can mention the other company, its evidence cannot.
            for unwanted in ("Outside product", "1000009999", "other_store", "ref=ignored",
                             "sales@beta.example" if label == "alpha" else "sales@alpha.example"):
                self.assertNotContains(html, unwanted)
            self.assertNotContains(html, 'name="email_version"')
        self.assertEqual(self.read.call_count, 4)

    def test_ambiguous_organizations_do_not_supply_guessed_contacts(self):
        url = "https://directory.example/"
        self.sources[url] = "<p>Multiple unrelated stores</p>" + structured(
            {"@type": "Store", "url": url + "shop", "email": "sales@directory.example",
             "sameAs": "https://instagram.com/shop_demo", "telephone": "1000003333"},
            {"@type": "Organization", "url": url + "agent", "email": "info@directory.example"},
            {"@type": "Product", "name": "Demo satin"})
        search, path = self.discover(url)
        company = search.companies.get()
        self.assertFalse(company.assessment["contact"])
        self.assertEqual([f["kind"] for f in company.evidence], ["product_line"])
        self.assertNotContains(self.client.get(path), "shop_demo")

    def test_refused_contact_page_stops_without_inferred_details_or_retry(self):
        root = "https://closed.example/"
        self.sources[root] = public_catalog("closed")
        self.sources[root + "contact"] = pages.SourceError("访问被拒绝", status=403)
        search, path = self.discover(root)
        self.assertFalse(search.frontier)
        self.assertEqual(self.read.call_count, 2)
        receipt = search.passes.get().receipt
        self.assertFalse(receipt.get("retry_urls"))
        self.assertIn("访问被拒绝", str(receipt["errors"]))
        kinds = {f["kind"] for f in search.companies.get().evidence}
        self.assertIn("contact_page", kinds)
        self.assertFalse(kinds.intersection({"contact", "phone", "social"}))
        self.assertNotContains(self.client.get(path), "sales@closed.example")
        self.assertEqual(self.read.call_count, 2)

    def test_direct_sales_page_removal_and_return_preserve_history_and_isolation(self):
        url = "https://desk.example/contact"
        self.sources[url] = '<p>Trade desk</p><a href="mailto:sales@desk.example">Sales</a>'
        with patch.object(service.timezone, "localdate", return_value=date(2026, 1, 1)):
            search, path = self.discover(url)
        company = search.companies.get()
        version = self.client.get(path).context["email_version"]
        peer = self.login(User.objects.create_superuser("peer", email="peer@example.test"))
        self.assertEqual(peer.get(path).status_code, 404)
        self.assertEqual(self.post(path, peer, action="recheck_email", email_version=version).status_code, 404)
        self.assertEqual(self.post(path, action="recheck_email", email_version=version, url=url).status_code, 400)
        self.assertEqual(self.client.post(path, {"action": "recheck_email", "email_version": version}).status_code, 403)
        self.assertEqual(self.read.call_count, 1)
        original = company.evidence
        self.sources[url] = pages.SourceError("拒绝访问", status=403)
        result = self.post(path, action="recheck_email", email_version=version)
        self.assertEqual(result.status_code, 302)
        self.assertContains(self.client.get(path), "保留上次记录")
        company.refresh_from_db()
        self.assertEqual(company.evidence, original)
        self.assertEqual(self.post(path, action="recheck_email", email_version=version).status_code, 409)
        self.assertEqual(self.read.call_count, 2)
        for day, content in ((2, "<p>Our trading hours have changed.</p>"),
                             (3, "<p>Trade enquiries sales@desk.example</p>")):
            self.sources[url] = content
            current = self.client.get(path).context["email_version"]
            with patch.object(service.timezone, "localdate", return_value=date(2026, 1, day)):
                self.assertEqual(self.post(path, action="recheck_email", email_version=current).status_code, 302)
            self.read.assert_called_with(url, allowed_hosts=("desk.example",), follow_redirects=False)
            company.refresh_from_db()
            email, = [f for f in company.evidence if f["kind"] == "contact"]
            self.assertEqual(email["quote"], "sales@desk.example")
            self.assertEqual(email["first_seen_on"], "2026-01-01")
            self.assertEqual(email["url"], url)
            self.assertEqual(company.assessment["contact"], day == 3)
            html = self.client.get(path)
            if day == 2:
                self.assertEqual(email["unconfirmed_on"], "2026-01-02")
                self.assertEqual(email["last_seen_on"], "2026-01-01")
                self.assertContains(html, "本次未再发现该邮箱")
            else:
                self.assertNotIn("unconfirmed_on", email)
                self.assertEqual(email["last_seen_on"], "2026-01-03")
                self.assertNotContains(html, "本次未再发现该邮箱")
        self.assertEqual(search.passes.count(), 4)
        self.assertEqual(ProspectPage.objects.count(), 1)
        self.assertEqual(self.ranking.call_count, 1)
        self.assertEqual(self.read.call_count, 4)

    def test_readable_access_denial_cannot_replace_a_sales_contact_snapshot(self):
        url = "https://blocked.example/contact"
        self.sources[url] = "<p>Trade enquiries sales@blocked.example</p>"
        search, path = self.discover(url)
        snapshot = ProspectPage.objects.get().content
        original = search.companies.get().evidence
        self.assertTrue(any(f["kind"] == "contact" for f in original))
        self.sources[url] = "<title>Access denied</title><p>You do not have permission to access this page.</p>"
        version = self.client.get(path).context["email_version"]
        self.assertEqual(self.post(path, action="recheck_email", email_version=version).status_code, 302)
        self.assertEqual(search.companies.get().evidence, original)
        self.assertEqual(ProspectPage.objects.get().content, snapshot)
        self.assertContains(self.client.get(path), "保留上次记录")
        self.assertEqual(self.read.call_count, 2)

    def test_readable_denial_on_first_visit_does_not_queue_a_contact_link(self):
        url = "https://first-denied.example/"
        self.sources[url] = ('<h1>Access denied</h1><p>sales@first-denied.example</p>'
                             '<a href="/contact">Contact us</a>')
        search, path = self.discover(url)
        self.assertFalse(search.frontier)
        self.assertFalse(search.companies.exists())
        self.assertFalse(ProspectPage.objects.exists())
        self.assertFalse(search.passes.get().receipt.get("retry_urls"))
        self.assertContains(self.client.get(path), "页面明确拒绝访问")
        self.read.assert_called_once_with(url)

    def test_ordinary_shop_name_with_forbidden_word_remains_readable(self):
        url = "https://flowers.example/"
        self.sources[url] = "<title>Forbidden Flowers</title><p>Trade enquiries sales@flowers.example</p>"
        search, _ = self.discover(url)
        self.assertEqual(search.site["status"], "已读取")
        emails = [f["quote"] for f in search.companies.get().evidence if f["kind"] == "contact"]
        self.assertEqual(emails, ["sales@flowers.example"])


class PublicContactHistoryTests(ContactFixture):
    def test_latest_source_observation_blocks_older_cached_crm_copy_then_recovers(self):
        from enterprise_portal.models import OwnerCustomerProfile
        from workbench.models import Customer

        site = "https://desk.example/"
        self.sources[site] = "<p>Sale enquiries SALES@desk.example</p>"
        with patch.object(service.timezone, "localdate", return_value=date(2026, 1, 1)):
            older, _ = self.discover(site)
        self.post(self.url, mode="retailer", product="gift ribbon", market="US", usage="direct", url=site)
        newer = ProspectSearch.objects.exclude(pk=older.pk).get()
        path = self.url + "?search=" + newer.criteria
        self.assertEqual(self.read.call_count, 1)
        customer = Customer.objects.create(display_name="Desk Test Store")
        profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=customer,
            details={"status": "lead", "website": site, "name_en": newer.companies.get().name})
        crm = reverse("enterprise-workbench-customer-detail", args=[customer.pk]) + "?tab=profile"
        self.assertContains(self.client.get(crm), "SALES@desk.example", count=1)
        self.sources[site] = "<p>Desk is closed for enquiries.</p>"
        version = self.client.get(path).context["email_version"]
        with patch.object(service.timezone, "localdate", return_value=date(2026, 1, 2)):
            self.post(path, action="recheck_email", email_version=version)
        self.assertNotIn("unconfirmed_on", str(older.companies.get().evidence))
        self.assertIn("unconfirmed_on", str(newer.companies.get().evidence))
        self.assertNotContains(self.client.get(crm), "SALES@desk.example")
        self.sources[site] = "<p>For orders sales@desk.example</p>"
        version = self.client.get(path).context["email_version"]
        with patch.object(service.timezone, "localdate", return_value=date(2026, 1, 3)):
            self.post(path, action="recheck_email", email_version=version)
        html = self.client.get(crm)
        self.assertEqual(html.content.lower().count(b"sales@desk.example"), 1)
        self.assertNotContains(html, "历史邮箱")
        profile.refresh_from_db()
        self.assertEqual(profile.contacts, [])

    def test_observations_do_not_cross_owner_company_or_source_and_dates_beat_search_order(self):
        from enterprise_portal.customer_procurement import _leads
        from enterprise_portal.models import OwnerCustomerProfile

        site = "https://counter.example"
        profile = OwnerCustomerProfile(owner=self.owner, details={"website": site, "name_en": "Ribbon Counter"})

        def fact(source, quote="sales@counter.example", **kw):
            return dict(kind="contact", url=site + source, quote=quote, **kw)

        def record(facts, name="Ribbon Counter", owner=None):
            search = ProspectSearch.objects.create(owner_key=str((owner or self.owner).pk),
                mode="retailer", product="ribbon", market="UK", criteria=pages.digest(str(ProspectSearch.objects.count())))
            return ProspectCompany.objects.create(search=search, name=name, website=site,
                identity=pages.digest("counter.example"), evidence=facts)

        def hints():
            return list(_leads(profile, "Ribbon Counter"))

        record([fact("/shop", unconfirmed_on="2026-01-02")])
        record([fact("/shop", " SALES@COUNTER.example ", last_seen_on="2026-01-01")])
        self.assertEqual(hints(), [])
        record([fact("/desk", last_seen_on="2026-01-01")])
        record([fact("/desk", unconfirmed_on="2026-01-03")], name="Other Counter")
        record([fact("/desk", unconfirmed_on="2026-01-03")], owner=User.objects.create_user("outside"))
        self.assertEqual([r["url"] for r in hints()], [site + "/desk"])
        record([fact("/desk", unconfirmed_on="2026-01-01")])
        self.assertEqual(hints(), [])
        record([fact("/shop", last_seen_on="2026-01-04")])
        self.assertEqual([r["url"] for r in hints()], [site + "/shop"])

    def test_shared_page_allows_only_explicit_primary_contacts(self):
        site = "https://shared.example/contact"
        self.sources[site] = (public_contacts("shared", "1000001111")
            + '<p>Other desk info@shared.example</p><a href="mailto:trade@shared.example">Other agent</a>'
              '<a href="tel:1000007777">Other line</a><footer>'
              '<a href="https://instagram.com/wrong_shop">Other</a></footer>'
              '<a href="/other">Contact us</a>')
        self.sources["https://shared.example/other"] = "<p>Contact hello@shared.example</p>"
        search, _ = self.discover(site)
        facts = search.companies.get().evidence
        self.assertCountEqual([f["quote"] for f in facts if f["kind"] in
                               ("contact", "phone", "social", "contact_page")],
                              ["sales@shared.example", "1000001111", "https://instagram.com/shared_store"])
        self.assertEqual(self.read.call_count, 1)

    def test_ambiguous_or_truncated_contact_pages_do_not_replace_saved_sources(self):
        site = "https://mixed.example/"
        self.sources[site] = "<p>Trade enquiries sales@mixed.example</p>"
        search, path = self.discover(site)
        before = search.companies.get().evidence
        cached = ProspectPage.objects.get().content
        for graph in (structured({"@type": "Store", "url": site}, {"@type": "Store", "url": site + "other"}),
                      structured(*[{"@type": "Thing"}] * 51),
                      '<script type="application/ld+json">{broken</script>',
                      '<script type="application/ld+json">' + "x" * 262145 + "</script>"):
            self.sources[site] = graph + "<p>Other desk info@mixed.example</p>"
            version = self.client.get(path).context["email_version"]
            result = self.post(path, action="recheck_email", email_version=version)
            self.assertEqual(result.status_code, 302)
            self.assertEqual(search.companies.get().evidence, before)
            self.assertEqual(ProspectPage.objects.get().content, cached)
            self.assertContains(self.client.get(path), "保留上次记录")

    def test_unambiguous_page_still_reads_business_links(self):
        url = "https://solo.example/"
        self.sources[url] = (structured({"@type": "Store", "url": url}) +
            '<p>Sales desk sales@solo.example</p><a href="tel:1000004444">Telephone</a>'
            '<footer><a href="https://instagram.com/solo_shop">Profile</a></footer>')
        search, _ = self.discover(url)
        self.assertCountEqual([f["quote"] for f in search.companies.get().evidence
                               if f["kind"] in ("contact", "phone", "social")],
                              ["sales@solo.example", "1000004444", "https://instagram.com/solo_shop"])

    def test_initial_valid_block_plus_malformed_sibling_is_not_company_proof(self):
        site = "https://partial.example/"
        self.sources[site] = (structured({"@type": "Organization", "url": site,
                                          "email": "sales@partial.example", "telephone": "1000005555",
                                          "description": "Unresolved firm", "sameAs": "https://instagram.com/partial"},
                                         {"@type": "Product", "name": "Published ribbon"})
                              + '<script type="application/ld+json">{broken</script>'
                              + '<p>General sales@partial.example</p><a href="/contact">Contact us</a>')
        search, path = self.discover(site)
        evidence = search.companies.get().evidence
        self.assertTrue(any(f["kind"] == "product_line" for f in evidence))
        self.assertFalse({f["kind"] for f in evidence}.intersection(
            {"contact", "phone", "social", "contact_page", "company_intro"}))
        self.assertNotContains(self.client.get(path), 'name="email_version"')
        self.read.assert_called_once_with(site)
