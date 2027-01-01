"""Owner-only reuse of text search channels without starting a public search."""
import re
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ProspectSearch
from workbench.prospecting import service


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class ProspectChannelTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        cls.owner = User.objects.create_user("local-search-owner")
        cls.other = User.objects.create_user("local-search-peer")
        cls.owner.groups.add(group)
        cls.other.groups.add(group)

    def setUp(self):
        super().setUp()
        self.url = reverse("enterprise-prospect-discovery")
        self.client, self.csrf = self.visit(self.owner)
        self.data = {"manual-channel": "Regional Katalog", "manual-language": "德语",
                     "manual-mode": "retailer", "manual-market": "德国",
                     "manual-phrase": "Satinband Einzelhandel Deutschland"}
        for name in ("start", "advance", "retry"):
            blocker = patch.object(service, name, side_effect=AssertionError("Unexpected public search"))
            blocker.start()
            self.addCleanup(blocker.stop)

    def visit(self, owner):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(owner)
        page = client.get(self.url)
        self.assertEqual(page.status_code, 200)
        return client, re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)[1].decode()

    def save(self, **changes):
        return self.client.post(self.url, dict(self.data, csrfmiddlewaretoken=self.csrf, **changes))

    def test_reuse_localized_suggestion_in_new_session_without_touching_the_public_search(self):
        source = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="a"*64,
            product="缎带 INTERNAL-991", market="德国", mode="retailer")
        result = self.client.get(self.url + "?search=" + source.criteria)
        self.assertContains(result, self.data["manual-phrase"])
        self.assertTrue(b"&amp;word=1#channels" in result.content, "A generated phrase can only be copied")
        chosen = self.client.get(self.url + "?search=" + source.criteria + "&word=1")
        self.assertEqual(chosen.status_code, 200)
        local = chosen.content.decode().split('id="channels"')[1].split("</form>")[0]
        self.assertIn(f'action="{self.url}#channels"', local)
        self.assertEqual(set(re.findall(r'name="([^"]+)"', local)), set(self.data) | {"csrfmiddlewaretoken"})
        for key, value in self.data.items():
            if key != "manual-channel":
                self.assertEqual(chosen.context["channel_form"][key[7:]].value(), value)
        stored = self.save()
        self.assertEqual(stored.status_code, 302)
        client, _ = self.visit(self.owner)
        home = client.get(self.url)
        self.assertContains(home, "Regional Katalog")
        self.assertEqual(home.context["history"].paginator.count, 1)
        link = re.search(rb'href="(\?reuse=\d+#channels)"', home.content)[1].decode()
        draft = client.get(self.url + link)
        self.assertEqual(draft.status_code, 200)
        self.assertContains(draft, "已带入保存的检索词")
        for key, value in self.data.items():
            self.assertEqual(draft.context["channel_form"][key[7:]].value(), value)
        self.assertFalse(draft.context["form"].is_bound)
        self.assertFalse(draft.context["form"]["url"].value())
        self.assertFalse(draft.context["form"]["notes"].value())
        self.assertIn("no-store", draft["Cache-Control"])
        source.refresh_from_db()
        self.assertEqual(source.site, {})
        self.assertEqual(source.passes.count(), 0)
        self.assertEqual(source.companies.count(), 0)

    def test_new_phrase_offers_saved_channels_for_the_same_region_and_buyer_type(self):
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(**{"manual-channel": "Agency Only", "manual-mode": "intermediary"}).status_code, 302)
        self.assertEqual(self.save(**{"manual-channel": "Other Region", "manual-market": "奥地利"}).status_code, 302)
        source = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="b"*64,
            product="丝绒", market="DE", mode="retailer")
        page = self.client.get(self.url + "?search=" + source.criteria + "&word=1")
        self.assertContains(page, "Samtband Einzelhandel Deutschland")
        self.assertTrue(b'<datalist id="regional-channels">' in page.content,
                        "Choosing another phrase requires typing the preferred channel again")
        hints = page.content.decode().split('<datalist id="regional-channels">')[1].split("</datalist>")[0]
        self.assertContains(page, 'list="regional-channels"')
        self.assertIn("Regional Katalog", hints)
        self.assertNotIn("Agency Only", hints)
        self.assertNotIn("Other Region", hints)
        self.assertEqual(self.save(**{"manual-phrase": "Samtband Einzelhandel Deutschland"}).status_code, 302)
        self.assertEqual(self.client.get(self.url).context["channels"].paginator.count, 4)

    def test_duplicate_reuse_paging_and_removal_are_private_and_separate_from_online_history(self):
        first = self.save()
        duplicate = self.save(**{"manual-channel": " regional   KATALOG "})
        self.assertEqual(duplicate.url, first.url)
        record = ProspectSearch.objects.get()
        self.assertNotIn("url", record.site)
        self.assertEqual((record.frontier, record.visited, record.terms), ([], [], []))
        self.assertEqual(self.client.get(self.url + "?search=" + record.criteria).status_code, 400)
        for n in range(10):
            self.assertEqual(self.save(**{"manual-channel": f"Annuaire {n}", "manual-market": "France",
                "manual-mode": "intermediary", "manual-phrase": "ruban de satin agent commercial France",
                "manual-language": "Français"}).status_code, 302)
        home = self.client.get(self.url)
        self.assertEqual(home.context["history"].paginator.count, 0)
        self.assertEqual(home.context["channels"].paginator.count, 11)
        self.assertContains(home, "?channel_page=2#channels")
        self.assertContains(self.client.get(self.url + "?channel_page=2"), "Regional Katalog")
        peer, token = self.visit(self.other)
        self.assertNotContains(peer.get(self.url), "Regional Katalog")
        self.assertEqual(peer.get(first.url).status_code, 404)
        self.assertEqual(peer.post(self.url, {"manual-remove":record.pk, "csrfmiddlewaretoken":token}).status_code, 404)
        online = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="c"*64, mode="retailer",
                                               product="ribbon", market="US")
        def remove(pk):
            return self.client.post(self.url, {"manual-remove":pk, "csrfmiddlewaretoken":self.csrf})
        self.assertEqual(remove(online.pk).status_code, 404)
        self.assertEqual(remove(record.pk).status_code, 302)
        self.assertEqual(self.client.get(first.url).status_code, 404)
        self.assertEqual(self.client.get(self.url + "?search=" + online.criteria).status_code, 200)

    def test_unsafe_text_mixed_commands_and_revoked_access_never_start_a_search(self):
        for field, bad in [("channel", "bad.example"), ("channel", "https：／／invalid．example"),
                           ("language", "name@example.test"), ("market", "DE/US"),
                           ("phrase", "javascript:alert(1)"), ("phrase", "<a>test</a>"),
                           ("phrase", "a"*101), ("mode", "company")]:
            with self.subTest(field=field, bad=bad):
                page = self.save(**{"manual-" + field: bad})
                self.assertEqual(page.status_code, 200)
                self.assertIn(field, page.context["channel_form"].errors)
        for more in ({"action":"retry"}, {"manual-channel":["one","two"]}, {"manual-remove":1},
                     {"mode":"retailer", "product":"ribbon", "market":"UK"}):
            self.assertEqual(self.save(**more).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.data, csrfmiddlewaretoken=self.csrf),
                                          HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertFalse(ProspectSearch.objects.exists())
        saved = self.save()
        self.owner.groups.clear()
        self.assertEqual(self.client.get(saved.url).status_code, 403)
        self.assertEqual(self.save().status_code, 403)

    def test_trial_and_public_site_context_cannot_be_saved_as_an_offline_channel(self):
        from enterprise_portal.models import OwnerMarketTrial
        from workbench.models import OwnerSku

        sku = OwnerSku.objects.create(owner=self.owner, sku="LOCAL-1")
        trial = OwnerMarketTrial.objects.create(owner=self.owner, sku=sku, country="DE",
            window_start="2026-12-01", window_end="2026-12-31", request_key="1"*32, payload_digest="c"*64)
        row = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="d"*64,
            market_trial=trial, mode="retailer", product="ribbon", market="DE")
        url = self.url + "?search=" + row.criteria
        self.assertNotContains(self.client.get(url), "manual-channel")
        self.assertEqual(self.client.get(url + "&word=1").status_code, 400)
        self.assertEqual(self.client.post(url, dict(self.data, csrfmiddlewaretoken=self.csrf)).status_code, 400)
        direct = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="e"*64,
            mode="intermediary", product="缎带 PRIVATE-SKU", market="FR",
            site={"usage":"direct", "url":"https://synthetic.example/", "notes":["PRIVATE-NOTE"]})
        page = self.client.get(self.url + "?search=" + direct.criteria + "&word=1")
        local = page.content.decode().split('id="channels"')[1].split("</form>")[0]
        self.assertIn("ruban de satin agent commercial France", local)
        self.assertNotIn("synthetic.example", local)
        self.assertNotIn("PRIVATE-", local)
        self.assertNotIn("data-prospect-search-form", local)
        self.assertEqual(ProspectSearch.objects.count(), 2)
