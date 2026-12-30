"""Local buyer assessment must not turn the represented party into the sender."""
from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.customer_buyer import recommend
from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer


class AgencyEvidenceTests(EmailVerifiedTestCase):
    def assess(self, statement):
        return recommend(dict(source="Synthetic letter 2026-01-03", statement=statement,
                              demand="Sample purchase record", inquiry="Ribbon enquiry"))

    def test_english_agency_principals(self):
        statements = ["We are a supermarket buying agent.", "We are a brand sourcing agent.",
                      "We are retail chain buying agents.", "We are a retailer's buying agent."]
        self.assertEqual([self.assess(text)["role"] for text in statements], ["贸易商或代理"] * len(statements))

    def test_chinese_agency_principals(self):
        statements = ["我们是超市采购代理。", "我司是一家连锁超市采购代理", "本公司是零售商的采购代理"]
        self.assertEqual([self.assess(text)["role"] for text in statements], ["贸易商或代理"] * len(statements))

    def test_direct_and_indirect_mentions(self):
        for text, expected in [
            ("We are a supermarket.", "连锁卖场或超市"),
            ("We are a supermarket buying ribbon.", "连锁卖场或超市"),
            ("我们是超市，采购代理另行联系。", "连锁卖场或超市"),
            ("We are a buying agent for retailers.", "贸易商或代理"),
            ("We are a brand.", "品牌或零售商"),
            ("We supply supermarket buying agents.", "待核实"),
            ("We are not a supermarket buying agent.", "待核实"),
            ("We are a retailer and a buying agent.", "待核实"),
            ("We are a retailer. We are a brand sourcing agent.", "待核实"),
            ("我们是批发商。我们不是超市采购代理。", "批发商"),
        ]:
            with self.subTest(text=text):
                result = self.assess(text)
                self.assertEqual(result["role"], expected)
                if expected == "待核实":
                    self.assertNotIn("grade", result)

    def test_reopen_keeps_original_evidence_and_requires_current_grade_consent(self):
        owner = User.objects.create_superuser("agency-fixture-owner")
        other = User.objects.create_superuser("agency-fixture-other")
        buyer = Customer.objects.create(display_name="Synthetic intermediary")
        url = reverse("enterprise-workbench-customer-detail", args=[buyer.pk])
        self.client.force_login(owner)
        words = "We are a supermarket buying agent."
        fields = dict(operation="assess_buyer", revision=0, source="Letter 2026-01-03",
                      statement=words, inquiry="Requested 200 rolls")
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        profile = OwnerCustomerProfile.objects.get(owner=owner)
        self.assertEqual(profile.details["buyer_evidence"]["statement"], words)
        self.assertEqual(profile.grade, "")
        page = self.client.get(url, {"tab": "profile"})
        self.assertEqual(page.context["buyer_advice"]["role"], "贸易商或代理")
        self.assertContains(page, "贸易商或代理")
        consent = dict(operation="apply_buyer_grade", revision=0)
        self.assertEqual(self.client.post(url, consent).status_code, 409)
        self.assertEqual(self.client.post(url, dict(consent, revision=1)).status_code, 302)
        profile.refresh_from_db()
        self.assertEqual(profile.grade, "B")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(url, {"tab": "profile"}), words)
