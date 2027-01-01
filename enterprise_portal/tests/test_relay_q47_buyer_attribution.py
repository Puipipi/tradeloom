"""Only attributed self-statements can support an optional buyer-grade suggestion."""
from django.contrib.auth.models import User
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.customer_buyer import BuyerEvidenceForm, recommend
from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer


class RelayBuyerStatements(SimpleTestCase):
    def advice(self, text, source="官网", **fields):
        form = BuyerEvidenceForm(dict(source=source, statement=text, **fields))
        self.assertTrue(form.is_valid(), form.errors)
        return recommend(form.cleaned_data)

    def test_relay_intermediary_is_not_a_downstream_retailer(self):
        for text, role in (("We are a buying agent for brands and retailers.", "贸易商或代理"),
                           ("We are sourcing agents for retail chains.", "贸易商或代理"),
                           ("我们是采购代理，为超市和零售商选品。", "贸易商或代理"),
                           ("We are a retailer.", "品牌或零售商"),
                           ("We are a retailer and a wholesaler.", "待核实"),
                           ("我们是批发商兼零售商", "待核实")):
            with self.subTest(text=text):
                self.assertEqual(self.advice(text)["role"], role)
        for text in ("We are a retailer's buying agent.", "我们是零售商的供应商", "我是品牌方的采购代理"):
            with self.subTest(text=text):
                self.assertNotEqual(self.advice(text)["role"], "品牌或零售商")

    def test_relay_direct_denial_cannot_disappear_behind_an_older_statement(self):
        for statement in ("We are retailers. We are no longer retailers.",
                          "我们是批发商。我们不是批发商。", "We are a retail chain. We are a buying agent."):
            with self.subTest(statement=statement):
                result = self.advice(statement, demand="模拟采购凭据", inquiry="模拟询价")
                self.assertEqual(result["role"], "待核实")
                self.assertNotIn("grade", result)
        self.assertEqual(self.advice("We are not manufacturers. We are retailers.")["role"], "品牌或零售商")

    def test_relay_unknown_sources_and_undated_mail_do_not_support_grading(self):
        for source in ("N/A", "unknown", "来源不详", "未提供", "来信", "来信（日期不详）", "email"):
            with self.subTest(source=source):
                advice = self.advice("我们是零售商", source, demand="模拟采购单", inquiry="模拟询价")
                self.assertNotIn("grade", advice)
        self.assertEqual(self.advice("我们是零售商", "12月来信", demand="模拟采购单")["grade"], "B")
        self.assertEqual(self.advice("我们是零售商", "官网", demand="未提供", inquiry="not available")["grade"], "C")
        self.assertFalse(BuyerEvidenceForm(dict(statement="我们是零售商", source="")).is_valid())


class RelayBuyerAttribution(EmailVerifiedTestCase):
    def test_relay_same_name_and_owner_boundaries_manual_decision_only(self):
        owner = User.objects.create_superuser("relay47")
        peer = User.objects.create_superuser("relay47-peer")
        first, second = [Customer.objects.create(display_name="同名样例") for _ in range(2)]
        one, two = [reverse("enterprise-workbench-customer-detail", args=[c.pk]) for c in (first, second)]
        self.client.force_login(owner)
        data = dict(operation="assess_buyer", statement="We are a buying agent.", source="unknown",
                    demand="模拟证据 Q47", inquiry="模拟询价", revision=0)
        self.assertEqual(self.client.post(one, data).status_code, 302)
        self.assertNotContains(self.client.get(two + "?tab=profile"), "模拟证据 Q47")
        self.client.force_login(peer)
        self.assertNotContains(self.client.get(one + "?tab=profile"), "模拟证据 Q47")
        self.client.force_login(owner)
        self.assertEqual(self.client.post(one, dict(operation="apply_buyer_grade", revision=1)).status_code, 409)
        self.assertEqual(self.client.post(one, dict(data, source="官网企业介绍", revision=1)).status_code, 302)
        profile = OwnerCustomerProfile.objects.get(owner=owner, customer=first)
        self.assertEqual(profile.grade, "")
        self.assertEqual(profile.details["buyer_evidence"]["demand"], "模拟证据 Q47")
        self.assertContains(self.client.get(one + "?tab=profile"), "采纳 A 级")
        self.assertFalse(OwnerCustomerProfile.objects.filter(customer=second).exists())
