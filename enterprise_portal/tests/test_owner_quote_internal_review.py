"""Owner readback must distinguish saved amounts, audit evidence and unsaved edits."""
import re
from html import unescape

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_quote_copy as copy
from . import test_supplier_yard_budget as budget


class InternalQuoteReviewTests(EmailVerifiedTestCase):
    fixture = budget.SupplierYardBudgetTests
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    verified_client = fixture.verified_client
    post = staticmethod(fixture.post)
    reply_fields = fixture.reply_fields
    add_reply = fixture.add_reply
    quote_fields = fixture.quote_fields
    _source = fixture._source
    _save = fixture._save
    revision_fields = copy.OwnerQuoteCopyTests.revision_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.route = reverse("enterprise-owner-quote-drafts")

    def two_tiers(self):
        self._source(unit="pc", first="100", second="200")
        reply = self.add_reply(self.client, self.csrf, self.source, applies_to=["100", "200"],
                               unit="pc", unit_price="4.30", tax_basis="included", tax_rate="",
                               source="模拟<凭据>", freight="0", sample_fee="0")
        data = self.quote_fields(self.csrf, self.source, reply)
        data.update(quantity_1="100", quantity_2="200", margin_2="25", reply_2=str(reply.pk))
        self.first, self.first_url = self._save(data)
        self.page = self.client.get(self.first_url)

    def sections(self, page):
        block = page.content.decode().split("<h2>内部核算 · 版本 ", 1)[1]
        block = block.split("基于当前版本填写", 1)[0].split("ERPNext 报价草稿", 1)[0]
        first_table, end, _ = block.partition("</table>")
        self.assertTrue(end)
        self.assertFalse(any(value in first_table for value in
                             ("SHA-256", "ROUND_CEILING", "explicitly_allocated", "4.300000000000000000")),
                         "Supplier IDs, policy strings or raw precision preceded the saved prices.")
        audit = re.search(r"<details([^>]*)>\s*<summary>核对成本原值[^<]*</summary>(.*?)</details>", block, re.S)
        self.assertIsNotNone(audit, "Original cost and audit values need their own disclosure.")
        self.assertNotIn("open", audit[1])
        face = block[:audit.start()] + block[audit.end():]
        self.assertIn("</table>", block[:audit.start()])
        return unescape(face), unescape(audit[2])

    def test_supplier_prices_first_and_exact_values_reachable(self):
        self.two_tiers()
        snapshot = self.first.snapshot
        basis = snapshot["supplier_basis"]
        raw = snapshot["calculation"]["tiers"][0]["unit_cost"]
        self.assertEqual(raw.rstrip("0"), "4.3")
        face, audit = self.sections(self.page)
        self.assertEqual(face.count("4.3 CNY"), 2)
        for private in (raw, basis["sample_fee_policy"], basis["cost_rounding"], basis["sourcing_id"],
                        basis["tiers"][0]["reply_id"], basis["tiers"][0]["reply_digest"],
                        snapshot["basis_evidence"], "模拟<凭据>"):
            self.assertNotIn(private, face)
            self.assertIn(private, audit)
        self.assertContains(self.page, "模拟&lt;凭据&gt;")
        self.assertNotContains(self.page, "模拟<凭据>")
        customer = re.search(r'<textarea aria-label="给客户的报价文字"[^>]*>(.*?)</textarea>',
                             self.page.content.decode(), re.S)[1]
        for value in ("5.38 CNY / pc", "538.00 CNY", "5.74 CNY / pc", "1148.00 CNY"):
            self.assertIn(value, customer)
            self.assertIn(value, face)
        for private in ("4.3", "合成供应商甲", "SHA-256", "核算"):
            self.assertNotIn(private, customer)
        self.assertEqual(self.first.draft.revisions.get().snapshot, snapshot)

    def test_working_form_cannot_replace_saved_cost_or_historical_provenance(self):
        self.two_tiers()
        fields = self.revision_fields()
        invalid = self.post(self.client, self.route, dict(fields, cost_1="9.99", margin_1="101"))
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.context["initial"]["cost_1"], "9.99")
        saved, _ = self.sections(invalid)
        self.assertIn("4.3 CNY", saved)
        self.assertNotIn("9.99", saved)
        revised = self.post(self.client, self.route, dict(fields, cost_1="5.2500"))
        self.assertEqual(revised.status_code, 302)
        current, audit = self.sections(self.client.get(revised.url))
        snapshot = self.first.draft.revisions.get(revision=2).snapshot
        self.assertIn("手工成本依据", current)
        self.assertIn("5.25 CNY", current)
        digest = snapshot["pricing_basis"]["prior_supplier_basis_sha256"]
        self.assertNotIn(digest, current)
        self.assertIn(digest, audit)
        self.assertIn(snapshot["basis_evidence"], audit)
        old = self.client.get(self.first_url)
        self.assertNotContains(old, 'aria-label="给客户的报价文字"')
        previous, records = self.sections(old)
        self.assertIn("4.3 CNY", previous)
        self.assertIn(self.first.snapshot["supplier_basis"]["tiers"][0]["reply_id"], records)
        self.assertEqual(self.first.draft.revisions.get(revision=1).snapshot, self.first.snapshot)

    def test_budget_flag_visible_with_full_physical_and_budgeted_costs_on_demand(self):
        self._source()
        reply = self.add_reply(self.client, self.csrf, self.source)
        version, url = self._save(dict(self.quote_fields(self.csrf, self.source, reply), budget_yards_per_metre="1.1"))
        tier, = version.snapshot["supplier_basis"]["tiers"]
        visible, audit = self.sections(self.client.get(url))
        self.assertIn("预算系数 1.1 码/米", visible)
        self.assertIn(tier["unit_cost"][:10] + "…", visible)
        for cost in (tier["unit_cost"], tier["physical_unit_cost"]):
            self.assertNotIn(cost, visible)
            self.assertIn(cost, audit)

    def test_small_nonzero_cost_must_not_look_like_zero(self):
        self._source(unit="yd", first="200")
        reply = self.add_reply(self.client, self.csrf, self.source, quantity="200", unit="m", unit_price="0.00000001",
                               tax_basis="included", tax_rate="", freight="0", sample_fee="0")
        version, url = self._save(dict(self.quote_fields(self.csrf, self.source, reply), quantity_1="200"))
        visible, audit = self.sections(self.client.get(url))
        self.assertIn("<0.00000001 CNY", visible)
        self.assertIn(version.snapshot["calculation"]["tiers"][0]["unit_cost"], audit)
