"""Owner dashboard links on an empty ledger and after recording a lead."""
import re
from urllib.parse import urljoin

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow


class RiskNavigationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.ops + "?report=risks&level=1"

    def test_funds_fragment_targets_closed_forecast_content_and_preserves_bound_form(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'href="' + reverse("enterprise-workbench-overview") + '"', count=1)
        self.assertContains(page, 'href="' + self.ops + '">全部单据</a>', count=1)
        self.assertContains(page, 'href="#funds"', count=1)
        self.assertContains(page, 'id="funds"', count=1)
        before, after = page.content.decode().split('id="funds"')
        self.assertRegex(before[-120:], r'<details\s*>\s*<summary>收支试算[^<]*</summary>\s*<p\s+$')
        self.assertIn('name="opening"', after.split("</details>", 1)[0])
        self.assertNotContains(self.client.get(reverse("enterprise-trade-shipping")), 'id="funds"')

        page = self.client.post(self.url, dict(action="forecast", currency="CNY", opening="77",
                                               expenses="明天 8 租金", csrfmiddlewaretoken=self.csrf))
        self.assertContains(page, 'id="funds"', count=1)
        self.assertContains(page, "明天 8 租金")
        self.assertContains(page, "<details open>\n<summary>收支试算")

    def test_every_business_question_has_one_direct_route_to_the_business_overview(self):
        for query in ("report=readiness", "report=channels", "report=styles", "directory=buyers",
                      "report=turnover", "report=recall", "step=cost"):
            with self.subTest(query=query):
                page = self.client.get(self.ops + "?" + query)
                self.assertEqual(page.status_code, 200)
                links = re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', page.content.decode(), re.S)
                parents = [(url, label) for url, label in links if urljoin(self.url, url) == self.ops + "?report=risks"]
                self.assertEqual(len(parents), 1, query)
                self.assertIn("经营总览", parents[0][1])
                self.assertContains(page, 'href="' + reverse("enterprise-workbench-overview") + '"', count=1)
                if query in ("report=readiness", "report=channels", "report=styles"):
                    self.assertContains(page, 'href="' + self.ops + '">全部单据</a>', count=1)

    def test_buyer_directory_and_channel_history_are_distinct_even_without_leads(self):
        page = self.client.get(self.url)
        nav = page.content.decode().split('aria-label="经营问题">', 1)[1].split("</nav>", 1)[0]
        links = dict(re.findall(r'<a href="([^"]+)">([^<]+)</a>', nav))
        self.assertEqual(links.get("?directory=buyers"), "从哪找客户")
        self.assertEqual(links.get("?report=channels"), "获客渠道与费用")
        directory = self.client.get(urljoin(self.url, "?directory=buyers"))
        self.assertContains(directory, 'href="' + reverse("enterprise-prospect-discovery") + '"')
        report = urljoin(self.url, "?report=channels")
        empty = self.client.get(report)
        self.assertContains(empty, "哪些渠道带来了新客户")
        self.assertFalse(any(row["inquiries"] for row in empty.context["channel_report"]["rows"]))

        self.order = TradeOrder.objects.create(owner=self.owner, number="D1", customer="模拟",
                                               currency="CNY", due=workflow.day(10))
        self.step("lead", channel="展会", segment="批发商", source="模拟", stage="已寄样",
                  next_date=workflow.day(2), action="跟进")
        self.assertContains(self.client.get(report), "展会</strong>　询盘 1 条")
