"""Owner choice when one quote revision and quantity tier already has an order."""
import re
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.owner_quotes import create_quote, revise_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_relay_q36_quote_tiers as tiers
from . import test_trade_handoff as flow


class QuoteConversionConfirmationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(tiers.RelayQuoteTiers.setUpTestData.__func__)
    verified_client = tiers.RelayQuoteTiers.verified_client
    payload = tiers.RelayQuoteTiers.payload

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)
        self.ops = reverse("enterprise-trade-operations")
        self.raw = self.payload(quote_unit="pc")
        self.draft, self.revision, _ = create_quote(self.owner, self.raw, uuid4().hex)
        self.link = f"{self.ops}?new=1&quote={self.draft.pk}&version=1&tier=2"
        self.fields = dict(number="ORIGINAL", due=flow.day(9), confirm_quote="on", csrfmiddlewaretoken=self.csrf)

    def panel(self, response):
        self.assertEqual(response.status_code, 200)
        return response.content.decode().split("＋ 新建询盘或订单", 1)[1].split("</details>", 1)[0]

    def decision(self, panel):
        field = re.search(r'<input [^>]*name="confirm_separate"[^>]*>', panel)
        self.assertIsNotNone(field)
        self.assertIn('type="checkbox"', field[0])
        self.assertNotIn("checked", field[0])
        self.assertIn("required", field[0])
        return re.search(r'value="([^"]+)"', field[0])[1]

    def test_reopening_links_the_exact_order_and_requires_a_separate_decision(self):
        self.assertNotIn("confirm_separate", self.panel(self.client.get(self.link)))
        self.assertEqual(self.client.post(self.link, self.fields).status_code, 302)
        first = TradeOrder.objects.get()
        repeat = dict(self.fields, number="REPEAT")
        blocked = self.client.post(self.link, repeat)
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertContains(blocked, "另建")
        self.assertEqual(blocked.context["new"]["number"].value(), "REPEAT")
        self.assertContains(self.client.post(self.link, self.fields), "单号已使用")
        panel = self.panel(self.client.get(self.link + "&q=unrelated"))
        self.assertIn(first.number, panel)
        self.assertIn(f'href="?order={first.pk}&amp;tab=design"', panel)
        self.assertEqual(self.client.get(f"{self.ops}?order={first.pk}&tab=design").context["order"], first)
        decision = self.decision(panel)
        self.assertEqual(self.client.post(self.link, dict(repeat, confirm_separate=decision)).status_code, 302)
        orders = TradeOrder.objects.filter(owner=self.owner, quote_revision=self.revision, quote_tier=2)
        self.assertCountEqual(orders.values_list("number", flat=True), ["ORIGINAL", "REPEAT"])
        panel = self.panel(self.client.get(self.link))
        for order in orders:
            self.assertIn(order.number, panel)
            self.assertIn(f'href="?order={order.pk}&amp;tab=design"', panel)

    def test_stale_first_and_repeat_windows_must_review_new_links(self):
        second, csrf = self.verified_client(self.owner)
        old = dict(self.fields, number="ANOTHER", csrfmiddlewaretoken=csrf)
        self.assertNotIn("confirm_separate", self.panel(second.get(self.link)))
        self.assertEqual(self.client.post(self.link, self.fields).status_code, 302)
        stale = second.post(self.link, old)
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertIn("ORIGINAL", self.panel(stale))
        old_decision = self.decision(self.panel(stale))
        for choice in ("off", "on", "", [old_decision, old_decision]):
            with self.subTest(choice=choice):
                denied = second.post(self.link, dict(old, confirm_separate=choice))
                self.assertEqual(denied.status_code, 200)
                self.assertEqual(TradeOrder.objects.count(), 1)
        confirmed = self.decision(self.panel(self.client.get(self.link)))
        committed = self.client.post(self.link, dict(self.fields, number="NEXT", confirm_separate=confirmed))
        self.assertEqual(committed.status_code, 302)
        stale = second.post(self.link, dict(old, confirm_separate=old_decision))
        self.assertEqual(TradeOrder.objects.count(), 2)
        self.assertIn("NEXT", self.panel(stale))
        self.assertEqual(stale.context["new"]["number"].value(), "ANOTHER")
        current = self.decision(self.panel(stale))
        missing = second.post(self.link, dict(old, confirm_quote="", confirm_separate=current))
        self.assertIn("confirm_quote", missing.context["new"].errors)
        self.assertEqual(TradeOrder.objects.count(), 2)
        accepted = second.post(self.link, dict(old, confirm_separate=current))
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(TradeOrder.objects.count(), 3)

    def test_matches_require_owner_customer_currency_revision_and_tier(self):
        other, other_csrf = self.verified_client(self.other_owner)
        for number, override in [
            ("OTHER-OWNER", {"owner": self.other_owner}),
            ("OTHER-CUSTOMER", {"customer": "另一客户"}),
            ("OTHER-CURRENCY", {"currency": "USD"}),
        ]:
            data = dict(owner=self.owner, customer=self.raw["customer_label"], currency=self.raw["quote_currency"],
                        quote_revision=self.revision, quote_tier=2, due=flow.day(9))
            TradeOrder.objects.create(number=number, **(data | override))
        self.assertEqual(other.get(self.link).status_code, 404)
        self.assertEqual(other.post(self.link, dict(self.fields, csrfmiddlewaretoken=other_csrf)).status_code, 404)
        self.assertNotIn("confirm_separate", self.panel(self.client.get(self.link)))
        self.assertEqual(self.client.post(self.link, self.fields).status_code, 302)
        tier_one = self.link.replace("tier=2", "tier=1")
        self.assertNotIn("confirm_separate", self.panel(self.client.get(tier_one)))
        self.assertEqual(self.client.post(tier_one, dict(self.fields, number="OTHER-TIER")).status_code, 302)
        panel = self.panel(self.client.get(self.link))
        self.assertIn("ORIGINAL", panel)
        self.assertNotIn("OTHER-", panel)
        decision = self.decision(panel)
        _, revision, _ = revise_quote(self.owner, self.draft.pk, dict(self.raw, cost_2="5"), 1, uuid4().hex)
        self.assertEqual(self.client.post(self.link, dict(self.fields, number="OLD",
                                                       confirm_separate=decision)).status_code, 404)
        revised = self.link.replace("version=1", "version=2")
        new_panel = self.panel(self.client.get(revised))
        self.assertNotIn("confirm_separate", new_panel)
        self.assertNotIn("ORIGINAL", new_panel)
        self.assertEqual(self.client.post(revised, dict(self.fields, number="NEW")).status_code, 302)
        self.assertEqual(TradeOrder.objects.get(number="NEW").quote_revision, revision)
        self.assertFalse(TradeOrder.objects.filter(number="OLD").exists())
