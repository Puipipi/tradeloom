"""Owner-selected quantity breaks and historical quote links, using synthetic drafts."""
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from enterprise_portal.models import TradeOrder
from enterprise_portal.owner_quotes import create_quote, revise_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_quote import linked_source
from . import test_owner_quotes as quotes
from . import test_trade_handoff as flow


class RelayQuoteTiers(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerQuoteTests.verified_client
    payload = quotes.OwnerQuoteTests.payload
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.raw = self.payload(quote_unit="pc")
        self.draft, self.original, _ = create_quote(self.owner, self.raw, uuid4().hex)
        self.link = f"{self.ops}?new=1&quote={self.draft.pk}&version=1&tier=2"
        self.fields = dict(number="Q36", due=flow.day(9), confirm_quote="on", csrfmiddlewaretoken=self.csrf)

    def open_second(self):
        self.assertEqual(self.client.post(self.link, self.fields).status_code, 302)
        self.order = TradeOrder.objects.get()
        self.assertEqual(self.order.quote_tier, 2)
        self.assertEqual(self.order.quote_revision, self.original)
        self.assertEqual(self.client.get(self.step_url("design")).context["form"].initial["qty"], 100)

    def test_relay_quantity_change_preserves_reference_without_seeding_other_breaks(self):
        self.open_second()
        design = dict(item="A", name="样带", request="模拟", spec="卷带", color="蓝", per_box=5, sample="样")
        self.step("design", qty=100, **design)
        self.assertEqual(self.client.get(self.step_url("contract")).context["form"].initial["amount"], "294")
        self.step("design", qty=10, **design)
        page = self.client.get(self.step_url("contract"))
        self.assertIn("第 2 档", page.context["form"].initial["quote"])
        self.assertNotIn("amount", page.context["form"].initial)
        self.step("contract", contract="C", amount="35.6", deposit=0, balance_date=flow.day(5),
                  terms="模拟议价", quote="人工确认")
        self.assertEqual(self.order.steps.last().details["amount"], "35.6")
        self.assertEqual(self.original.snapshot, self.draft.revisions.get(revision=1).snapshot)

    def test_relay_old_version_remains_attached_and_expiry_blocks_new_orders(self):
        self.open_second()
        _, revision, _ = revise_quote(self.owner, self.draft.pk, dict(self.raw, cost_2="5"), 1, uuid4().hex)
        self.assertEqual(self.client.get(self.link).status_code, 404)
        self.assertEqual(self.client.post(self.link, dict(self.fields, number="stale")).status_code, 404)
        latest = self.link.replace("version=1", "version=2")
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(latest).status_code, 404)
        self.assertEqual(self.client.get(latest).context["source"]["revision"], revision)
        with patch("enterprise_portal.trade_quote.timezone.localdate", return_value=flow.day(8)):
            denied = self.client.post(latest, dict(self.fields, number="expired"))
            self.assertContains(denied, "报价已过期")
            self.assertEqual(denied.context["new"]["number"].value(), "expired")
            self.assertEqual(linked_source(self.order)["revision"], self.original)
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertEqual(self.draft.revisions.count(), 2)
        self.assertEqual(linked_source(self.order)["tier"]["quantity"], "100")

    def test_relay_malformed_numeric_selectors_do_not_select_a_tier(self):
        for invalid in ("tier=0_2", "version=0_1", "tier=%2B2", "tier=2.0", "tier=0", "tier=3"):
            with self.subTest(invalid=invalid):
                key = "tier=2" if invalid.startswith("tier") else "version=1"
                self.assertEqual(self.client.post(self.link.replace(key, invalid), self.fields).status_code, 404)
        self.assertFalse(TradeOrder.objects.exists())

    def test_relay_same_tier_from_other_owner_cannot_prefill_an_existing_order(self):
        self.order = TradeOrder.objects.create(owner=self.other_owner, number="Other", due=flow.day(7),
                                               customer=self.raw["customer_label"], currency="CNY",
                                               quote_revision=self.original, quote_tier=2)
        self.assertIsNone(linked_source(self.order))
        other, _ = self.verified_client(self.other_owner)
        page = other.get(self.step_url("design"))
        self.assertContains(page, "原报价无法核对")
        self.assertNotIn("qty", page.context["form"].initial)
        self.assertNotContains(page, self.raw["item_label"])

    def test_relay_piece_break_does_not_multiply_per_item_usage_after_reduction(self):
        from enterprise_portal.owner_supplier_quotes import add_supplier_reply, create_customer_quote, create_sourcing
        from .test_owner_supplier_quotes import OwnerSupplierQuoteTests

        request = dict(self.raw, request_key=uuid4().hex, quantity_1="100", quantity_2="",
                       mode="stock", specification="38mm 酒红")
        sourcing, _ = create_sourcing(self.owner, request)
        terms = OwnerSupplierQuoteTests.reply_fields(self, self.csrf, sourcing, quantity="100", unit="pc")
        reply, _ = add_supplier_reply(self.owner, sourcing.pk, terms, ["100"])
        draft, _, _ = create_customer_quote(self.owner, sourcing.pk, dict(request, request_key=uuid4().hex),
                                             selected_replies={"100": str(reply.pk)})
        link = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertEqual(self.client.post(link, self.fields).status_code, 302)
        self.order = TradeOrder.objects.get()
        design = dict(item="A", name="样带", request="模拟", spec="卷带", color="蓝", per_box=5, sample="样")
        self.step("design", qty=100, **design)
        self.assertEqual(self.client.get(self.step_url("material")).context["form"].initial["usage"], "1")
        self.step("design", qty=10, **design)
        initial = self.client.get(self.step_url("material")).context["form"].initial
        self.assertNotIn("usage", initial)
        self.assertNotIn("unit_price", initial)
