"""A buyer lookup should survive editing a card, including a third page."""
import re
from html import unescape
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from django.urls import reverse

from enterprise_portal.models import TradeContact
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class BuyerDirectoryReturnTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.directory = reverse("enterprise-trade-operations") + "?directory=buyers"
        self.term = "样品 A&B + 25%"
        card = dict(kind="buyers", specialty=self.term, source="模拟展位", status="已联系")
        TradeContact.objects.bulk_create([
            TradeContact(owner=self.owner, label=f"Fixture {i:02}", **card) for i in range(51)
        ])
        TradeContact.objects.create(owner=self.other_owner, label="Other owner", **card)
        TradeContact.objects.create(owner=self.owner, label="Outside filter", **dict(card, specialty="其他"))

    def link(self, response, label):
        match = re.search(r'href="([^"]+)">' + label + r'</a>', response.content.decode())
        self.assertIsNotNone(match, label)
        return urljoin(self.directory, unescape(match[1]))

    def assert_list(self, response, number):
        self.assertNotContains(response, "Outside filter")
        self.assertNotContains(response, "Other owner")
        self.assertEqual(response.context["q"], self.term)
        page = response.context["page"]
        self.assertEqual((page.number, page.paginator.count), (number, 51))

    def test_filtered_third_page_edit_and_cancel_keep_the_original_results(self):
        result = self.client.get(self.directory + "&" + urlencode({"q": self.term}))
        for page in (2, 3):
            result = self.client.get(self.link(result, "下一页"))
            self.assert_list(result, page)
        buyer = result.context["page"][0]
        edit = self.client.get(self.link(result, "查看与更新"))
        self.assertEqual(edit.context["selected"], buyer)
        self.assert_list(edit, 3)
        cancelled = self.client.get(self.link(edit, "取消"))
        self.assert_list(cancelled, 3)
        self.assertIsNone(cancelled.context["selected"])
        self.assertEqual(self.link(cancelled, "清除"), self.directory)
        buyer.refresh_from_db()
        self.assertEqual(buyer.version, 1)

    def test_filtered_second_page_save_and_retry_keep_only_the_list_filters(self):
        search = urlencode({"q": self.term, "page": 2})
        result = self.client.get(self.directory + "&" + search)
        buyer = result.context["page"][0]
        edit = f"{self.directory}&edit={buyer.pk}&{search}&ref=1&next=unused"
        fields = dict(label=buyer.label, specialty=self.term, source=buyer.source, notes="已对样",
                      status="洽谈中", version=buyer.version, csrfmiddlewaretoken=self.csrf)
        page = self.client.post(edit, fields)
        self.assertEqual(page.status_code, 302)
        self.assertEqual(set(parse_qs(urlsplit(page.url).query)),
                         {"directory", "q", "page", "saved", "save_receipt"})
        saved = self.client.get(page.url)
        self.assert_list(saved, 2)
        self.assertTrue(saved.context["saved"])
        self.assertFalse(self.client.get(page.url).context["saved"])
        self.assertIsNone(saved.context["selected"])
        stale = self.client.post(edit, dict(fields, notes="过期"))
        self.assertContains(stale, "资料已更新")
        self.assert_list(self.client.get(self.link(stale, "取消")), 2)
        buyer.refresh_from_db()
        self.assertEqual((buyer.version, buyer.notes), (2, "已对样"))
