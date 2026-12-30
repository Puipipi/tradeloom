"""Customer copy is distinct from the internal costing record of each revision."""
import re
from datetime import timedelta
from decimal import Decimal
from html import unescape
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, OwnerQuoteSourcing
from enterprise_portal.owner_quotes import quote_snapshot_digest
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as existing


class OwnerQuoteCopyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(existing.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = existing.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(existing.OwnerSupplierQuoteTests.post)
    reply_fields = existing.OwnerSupplierQuoteTests.reply_fields
    add_reply = existing.OwnerSupplierQuoteTests.add_reply
    quote_fields = existing.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, csrf = self.verified_client()
        self.route = reverse("enterprise-owner-quote-drafts")
        start = self.post(self.client, reverse("enterprise-owner-quote-sourcing"), {
            "action": "create_sourcing", "csrfmiddlewaretoken": csrf, "request_key": uuid4().hex,
            "customer_label": "Sample Buyer", "item_label": "Sample Ribbon", "specification": "25 mm blue",
            "mode": "stock", "quote_unit": "yd", "quantity_1": "100", "quantity_2": "200",
            "quantity_3": "", "quantity_4": "", "quantity_5": ""})
        self.assertEqual(start.status_code, 302)
        record = OwnerQuoteSourcing.objects.get()
        common = dict(applies_to=["100", "200"], specification="25 mm blue",
                      sample_status="passed", delivery_status="possible")
        a = self.add_reply(self.client, csrf, record, **common, supplier="Sample Mill A", reference="R234-A",
            source="Private evidence A", unit_price="1.30", tax_basis="included", tax_rate="", freight="6",
            sample_fee="0", valid_until=(timezone.localdate() + timedelta(days=5)).isoformat())
        b = self.add_reply(self.client, csrf, record, **common, supplier="Sample Mill B", reference="R234-B",
            source="Private evidence B", unit="m", unit_price="1.20", min_quantity="90", moq_per_color="91.44",
            freight="14", sample_fee="6", valid_until=(timezone.localdate() + timedelta(days=10)).isoformat())
        quote = self.quote_fields(csrf, record, a)
        quote.update(quantity_1="100", quantity_2="200", reply_2=str(b.pk), margin_2="25")
        saved = self.post(self.client, start.url, quote)
        self.assertEqual(saved.status_code, 302)
        self.first_url = saved.url
        self.draft = BusinessQuoteDraft.objects.get()
        self.first = self.draft.revisions.get().snapshot
        self.page = self.client.get(self.first_url)

    def revision_fields(self):
        form, = [f for f in re.findall(r"<form\b.*?</form>", self.page.content.decode(), re.S)
                 if 'name="action" value="revise"' in f]
        data = {name: unescape(value) for name, value in re.findall(r'<input [^>]*name="([^"]+)"[^>]*value="([^"]*)"', form)}
        self.assertEqual(data["manual_basis_confirmed"], "yes")
        data.update(basis_evidence="Private manual notes", margin_1="15", margin_2="20")
        return data

    def check_copy(self, page, first, second):
        text, = re.findall(r'<textarea aria-label="给客户的报价文字"[^>]*>(.*?)</textarea>', page.content.decode(), re.S)
        self.assertEqual(unescape(text).splitlines(), [
            "Sample Buyer · Sample Ribbon",
            f"100 yd　单价 {first} CNY / yd　合计 {Decimal(first) * 100:.2f} CNY",
            f"200 yd　单价 {second} CNY / yd　合计 {Decimal(second) * 200:.2f} CNY",
            "有效至 " + self.first["valid_until"],
        ])

    def test_confirmed_revision_can_reuse_exact_costs_from_supplier_form(self):
        self.check_copy(self.page, "1.70", "1.75")
        data = self.revision_fields()
        self.assertEqual((data["cost_1"], data["cost_2"]), ("1.36", "1.307008"))
        unconfirmed = data.copy()
        del unconfirmed["manual_basis_confirmed"]
        self.assertEqual(self.post(self.client, self.route, unconfirmed).status_code, 409)
        self.assertEqual(self.draft.revisions.count(), 1)
        saved = self.post(self.client, self.route, data)
        self.assertEqual(saved.status_code, 302, saved.context["error"] if saved.context else "")
        self.check_copy(self.client.get(saved.url), "1.60", "1.64")
        second = self.draft.revisions.get(revision=2).snapshot
        self.assertNotIn("supplier_basis", second)
        self.assertEqual(second["pricing_basis"]["prior_supplier_basis_sha256"],
                         quote_snapshot_digest(self.first["supplier_basis"]))

    def test_supplier_cost_with_significant_extra_places_requires_owner_input(self):
        from enterprise_portal.owner_quote_views import _initial
        cost = "1.2345678912345678912345678912"
        self.first["calculation"]["tiers"][0]["unit_cost"] = cost
        self.assertEqual(_initial(self.first)["cost_1"], cost)
        self.assertContains(self.page, "手工单位成本最多填 8 位小数")
        invalid = self.post(self.client, self.route, dict(self.revision_fields(), cost_1=cost))
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("第 1 档单位成本", invalid.context["error"])
        self.assertEqual(self.draft.revisions.count(), 1)

    def test_historical_quote_keeps_supplier_evidence_without_copying_superseded_prices(self):
        data = dict(self.revision_fields(), cost_1="1.36", cost_2="1.307008")
        saved = self.post(self.client, self.route, data)
        self.assertEqual(saved.status_code, 302)
        self.check_copy(self.client.get(saved.url), "1.60", "1.64")
        old = self.client.get(self.first_url)
        self.assertEqual(self.draft.revisions.get(revision=1).snapshot, self.first)
        for private in ("R234-A", "R234-B", "Private evidence A", "Private evidence B", "内部核算 · 版本 1"):
            self.assertContains(old, private)
        self.assertFalse('aria-label="给客户的报价文字"' in old.content.decode())
        self.assertContains(old, f'href="?draft={self.draft.pk}"')
        self.assertContains(old, "查看最新版本 2")

    def test_expiry_stops_customer_copy_after_the_inclusive_end(self):
        today = timezone.localdate()
        with patch("django.utils.timezone.localdate", return_value=today + timedelta(days=5)):
            self.check_copy(self.client.get(self.first_url), "1.70", "1.75")
        with patch("django.utils.timezone.localdate", return_value=today + timedelta(days=6)):
            expired = self.client.get(self.first_url)
            self.assertContains(expired, "供应商成本来源（不可变快照）")
            self.assertContains(expired, "基于当前版本填写并保存新版本")
            self.assertFalse('aria-label="给客户的报价文字"' in expired.content.decode())
            self.assertContains(expired, "报价已过期")
