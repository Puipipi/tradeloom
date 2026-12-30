"""Synthetic self-statements, site attribution, and explicit owner decisions."""
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.customer_buyer import BuyerEvidenceForm, MIXED_ROLE, recommend
from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, ProspectCompany, ProspectPage
from workbench.prospecting import local_model, pages


class BuyerLanguageTests(SimpleTestCase):
    def test_public_self_descriptions(self):
        examples = {
            "批发商": ["Wir sind ein Großhändler.", "Nous sommes un grossiste.", "Somos mayoristas.",
                    "我们是批发商。", "We are a wholesaler."],
            "连锁卖场或超市": ["Wir sind eine Supermarktkette.", "Somos un supermercado.",
                        "Nous sommes une chaîne de supermarchés."],
            "品牌或零售商": ["Nous sommes un détaillant.", "Nous sommes une marque.", "Wir sind Einzelhändler."],
            "贸易商或代理": ["We are a buying agent for supermarkets.", "我们是连锁超市的采购代理。",
                      "Wir sind eine Einkaufsagentur für Supermärkte.", "Nous sommes un agent commercial.",
                      "Somos agentes de compras para supermercados.", "We are a supermarket purchasing agent."],
            "同业生产商": ["Somos fabricantes.", "We are a manufacturer.", "Wir sind Hersteller.", "Nous sommes fabricants."],
            "个人买家": ["I am a private buyer.", "仅供自用", "Soy un particular.", "Ich bin Privatkunde.", "Je suis un particulier."],
            "待核实": ["Wir sind kein Großhändler.", "Nous ne sommes pas un détaillant.", "No somos fabricantes.",
                    "Wir sind Großhändler und Einzelhändler.", "Nous sommes grossistes et détaillants.",
                    "Somos mayoristas y minoristas.", "We are a retailer and a wholesaler.",
                    "We sell to supermarket chains.", "Wir sind Großhändler. Wir sind keine Großhändler.",
                    "Nous sommes détaillants. Nous ne sommes plus détaillants.",
                    "Somos minoristas. Ya no somos minoristas.", "Wir beliefern Supermärkte.",
                    "Nous travaillons avec des détaillants.", "Vendemos a supermercados.",
                    "We are supermarket suppliers.", "我们是超市供应商。", "We are a brand consultant.",
                    "We are not a supermarket buying agent.", "If we are retailers, send a quote.",
                    "We are retailers. We are not retailers.", "我司是工厂。我司不再是工厂。"],
        }
        for role, statements in examples.items():
            for text in statements:
                with self.subTest(text=text):
                    advice = recommend({"source": "官网", "statement": text})
                    self.assertEqual(advice["role"], role)
                    self.assertEqual(advice.get("grade"), None if role in ("待核实", "个人买家", "同业生产商") else "C")

    def test_temporal_leads_and_represented_parties(self):
        for text, expected in [
            ("Today we are a wholesaler.", "批发商"), ("Since 2001 we are a retailer.", "品牌或零售商"),
            ("目前我们是零售商。", "品牌或零售商"), ("From London, we are a retail chain.", "连锁卖场或超市"),
            ("We are retail chain buying agents.", "贸易商或代理"), ("We are a retailer's buying agent.", "贸易商或代理"),
            ("We are a manufacturer and a retail brand.", "待核实"),
            ("We are a trading company acting for a supermarket chain.", "贸易商或代理"),
            ("Wir sind Einkaufsagenten für Supermärkte.", "贸易商或代理"),
            ("Nous sommes des agents d'achat pour les supermarchés.", "贸易商或代理"),
            ("We are a retailer. We are no longer a retailer.", "待核实"),
            ("Wir sind ein Hersteller.", "同业生产商"), ("Nous sommes un fabricant.", "同业生产商"),
            ("Ich bin eine Privatperson.", "个人买家"), ("我们是超市的供应商。", "待核实"),
            ("我们是批发商和零售商。", "待核实"), ("Somos un mayorista y un minorista.", "待核实"),
            ("They claim we are retailers.", "待核实"), ("We are retailers and we are wholesalers.", "待核实"),
            ("Since 2001 we are a retailer. Today we are not a retailer.", "待核实"),
            ("我们是超市，采购代理另行联系。", "连锁卖场或超市"),
            ("我们是超市，采购代理。", "待核实"), ("Somos mayoristas, minoristas.", "待核实"),
        ]:
            with self.subTest(text=text):
                advice = recommend(dict(statement=text, source="官网"))
                self.assertEqual(advice["role"], expected)
                self.assertEqual(advice.get("grade"), None if expected in ("待核实", "个人买家", "同业生产商") else "C")

    def test_business_confirmation_and_personal_skip(self):
        for text in ("Ich bin Privatkunde.", "Soy un particular.", "Je suis un particulier."):
            for quantity in (1, 2):
                advice = recommend(dict(statement=text, quantity=quantity, demand="Order", inquiry="Enquiry"))
                self.assertIn("跳过", advice["reason"])
                self.assertNotIn("grade", advice)
        for text in ("Wir sind Hersteller.", "Nous sommes fabricants.", "Somos fabricantes."):
            fields = dict(source="原件 2026-01-08", statement=text, inquiry="Anfrage", external_purchase="confirmed")
            self.assertFalse(BuyerEvidenceForm(fields).is_valid())
            form = BuyerEvidenceForm(dict(fields, demand="已核对外采同类缎带采购单"))
            self.assertTrue(form.is_valid(), form.errors)
            advice = recommend(form.cleaned_data)
            self.assertEqual((advice["role"], advice["grade"]), (MIXED_ROLE, "A"))
        for demand, inquiry, grade in [("sin datos", "unbekannt", "C"), ("PO", "", "B"),
                                       ("", "RFQ", "B"), ("PO", "RFQ", "A")]:
            self.assertEqual(recommend(dict(statement="Somos minoristas.", demand=demand, inquiry=inquiry))["grade"], grade)


class BuyerSourceTests(EmailVerifiedTestCase):
    site = "https://intro.example/"
    name = "Synthetic Shop"

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("grade-owner")
        self.client.force_login(self.owner)
        self.customer = Customer.objects.create(display_name=self.name)
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer,
            details={"website": self.site, "name_en": self.name})
        self.url = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk]) + "?tab=profile"
        self.read = self.enterContext(patch.object(pages, "fetch", side_effect=self.parse))
        self.enterContext(patch.object(local_model, "assess", return_value=({}, None, "offline")))
        self.intro = "Wir sind ein Großhändler."
        response = self.client.post(reverse("enterprise-prospect-discovery"), dict(mode="retailer",
            product="satin ribbon", market="DE", usage="direct", url=self.site))
        self.assertEqual(response.status_code, 302)
        self.company = ProspectCompany.objects.get()
        self.assertEqual(self.company.name, self.name)

    def parse(self, url):
        self.assertEqual(url, self.site)
        parser = pages.PageParser(url)
        parser.feed(f'<meta property="og:site_name" content="{self.name}"><p>Public catalog</p>'
                    '<script type="application/ld+json">' + json.dumps(
                        {"@type": "Organization", "url": url, "description": self.intro}) + '</script>')
        parser.close()
        return parser.document()

    def test_public_hint_cannot_apply_or_replace_manual_grade(self):
        response = self.client.get(self.url)
        self.assertContains(response, "已存官网自述 · 批发商")
        self.assertContains(response, self.intro)
        self.assertContains(response, "仅按企业身份建议 C 级")
        self.assertNotContains(response, 'value="apply_buyer_grade"')
        self.assertNotContains(response, 'value="clear_buyer"')
        self.assertFalse(response.context["buyer_form"]["statement"].value())
        self.assertEqual(self.client.post(self.url, dict(operation="apply_buyer_grade",
                                                         revision=self.profile.revision)).status_code, 409)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.grade, "")
        self.assertNotIn("buyer_evidence", self.profile.details)
        self.profile.grade = "B"
        self.profile.save()
        self.assertNotContains(self.client.get(self.url), "仅按企业身份建议")
        original = self.profile.revision
        self.assertEqual(self.client.post(self.url, dict(operation="assess_buyer", revision=original, source="核实邮件",
            statement="Nous sommes détaillants.", demand="PO", inquiry="RFQ")).status_code, 302)
        current = self.client.get(self.url)
        self.assertNotContains(current, self.intro)
        self.assertContains(current, "采纳 A 级")
        self.assertEqual(self.client.post(self.url, dict(operation="apply_buyer_grade", revision=original)).status_code, 409)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.grade, "B")
        self.assertEqual(self.client.post(self.url, dict(operation="apply_buyer_grade",
                                                         revision=self.profile.revision)).status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.grade, "A")
        self.read.assert_called_once()

    def test_owner_company_site_and_latest_page_are_all_required(self):
        other = User.objects.create_superuser("grade-peer")
        OwnerCustomerProfile.objects.create(owner=other, customer=self.customer, details=self.profile.details)
        self.client.force_login(other)
        self.assertNotContains(self.client.get(self.url), self.intro)
        self.client.force_login(self.owner)
        for changes in ({"website": self.site + "other"}, {"name_en": "Other business"}):
            self.profile.details = {"website": self.site, "name_en": self.name, **changes}
            self.profile.save()
            self.assertNotContains(self.client.get(self.url), self.intro)
        self.profile.details = {"website": self.site, "name_en": self.name}
        self.profile.save()
        document = ProspectPage.objects.get()
        for replacement in ([], [["company_intro", "Wir sind kein Großhändler."]]):
            document.content["org_fields"] = replacement
            document.save()
            self.assertNotContains(self.client.get(self.url), self.intro)
        self.read.assert_called_once()

    def test_contradictory_saved_sources_or_cache_only_cannot_grade(self):
        other_url = self.site + "about"
        other = "Nous sommes une marque."
        self.company.evidence.append(dict(kind="company_intro", quote=other, url=other_url))
        self.company.save()
        ProspectPage.objects.create(identity=pages.digest(other_url), url=other_url,
                                     content={"url": other_url, "org_fields": [["company_intro", other]]})
        receipt = self.company.search.passes.get()
        receipt.receipt["steps"].append({"url": other_url, "cache": False})
        receipt.save()
        self.assertNotContains(self.client.get(self.url), self.intro)
        self.company.evidence.pop()
        self.company.save()
        receipt.receipt["steps"][0]["cache"] = True
        receipt.save()
        self.assertNotContains(self.client.get(self.url), self.intro)
        self.read.assert_called_once()

    def test_duplicate_active_profile_blocks_site_suggestion(self):
        second = Customer.objects.create(display_name="Another local label")
        duplicate = OwnerCustomerProfile.objects.create(owner=self.owner, customer=second,
            details={"website": self.site.rstrip("/"), "name_en": self.name})
        self.assertNotContains(self.client.get(self.url), self.intro)
        duplicate.archived = True
        duplicate.save()
        self.assertContains(self.client.get(self.url), self.intro)
        self.read.assert_called_once()
