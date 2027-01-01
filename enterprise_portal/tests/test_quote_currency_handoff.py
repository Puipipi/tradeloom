"""A quote can name a currency the internal order does not support."""
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_quotes as quotes
from . import test_trade_handoff as flow


class QuoteOrderCurrencyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerQuoteTests.verified_client
    payload = quotes.OwnerQuoteTests.payload
    post = staticmethod(quotes.OwnerQuoteTests.post)

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)
        self.ops = reverse("enterprise-trade-operations")
        self.page = reverse("enterprise-owner-quote-drafts")
        response = self.post(self.client, dict(
            action="create", request_key=uuid4().hex, csrfmiddlewaretoken=self.csrf,
            **self.payload(quote_currency="KRW", basis_currency="KRW")))
        self.assertEqual(response.status_code, 302)
        self.detail = response.url
        self.draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        self.link = f"{self.ops}?new=1&quote={self.draft.pk}&version=1&tier=2"
        self.data = dict(number="CUR-1", due=flow.day(8), confirm_quote="on", csrfmiddlewaretoken=self.csrf)

    def test_quote_stays_copyable_without_a_dead_order_action(self):
        page = self.client.get(self.detail)
        self.assertContains(page, "给客户的报价文字")
        self.assertContains(page, "100 卷")
        self.assertNotContains(page, f"new=1&amp;quote={self.draft.pk}")
        self.assertContains(page, "内部单据暂不支持 KRW")
        self.assertFalse(TradeOrder.objects.exists())

    def test_saved_link_keeps_version_return_without_a_misleading_currency_selector(self):
        for method in ("get", "post"):
            with self.subTest(method=method):
                page = (self.client.get(self.link) if method == "get" else
                        self.client.post(self.link, dict(self.data, currency="CNY")))
                self.assertFalse(TradeOrder.objects.exists())
                self.assertContains(page, f'{self.page}?draft={self.draft.pk}&amp;revision=1')
                self.assertNotContains(page, 'name="confirm_quote"')
                self.assertNotContains(page, '<select name="currency"')
                self.assertContains(page, "内部单据暂不支持 KRW")
                if method == "post":
                    self.assertContains(page, self.data["number"])

    def test_revised_currency_requires_new_confirmation_and_preserves_old_quote(self):
        revised = self.post(self.client, dict(
            action="revise", request_key=uuid4().hex, csrfmiddlewaretoken=self.csrf,
            draft_id=str(self.draft.pk), expected_revision="1",
            **self.payload(quote_currency="EUR", basis_currency="EUR")))
        self.assertEqual(revised.status_code, 302)
        self.assertContains(self.client.get(revised.url), f"quote={self.draft.pk}&amp;version=2&amp;tier=2")
        self.assertEqual(self.client.post(self.link, self.data).status_code, 404)
        link = self.link.replace("version=1", "version=2")
        self.assertEqual(self.client.post(link, dict(self.data, confirm_quote="")).status_code, 200)
        self.assertFalse(TradeOrder.objects.exists())
        self.assertEqual(self.client.post(link, dict(self.data, currency="KRW")).status_code, 302)
        order = TradeOrder.objects.get()
        self.assertEqual((order.quote_revision.revision, order.quote_tier, order.currency), (2, 2, "EUR"))
        original = self.client.get(f"{self.page}?draft={self.draft.pk}&revision=1")
        self.assertContains(original, "KRW")
        self.assertNotContains(original, "内部单据暂不支持")
        self.assertNotContains(original, f"new=1&amp;quote={self.draft.pk}")
