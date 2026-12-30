"""Synthetic quote amounts must not silently lose separators during Decimal parsing."""
from uuid import uuid4

from enterprise_portal.models import BusinessQuoteRevision, OwnerSupplierReply
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from . import test_owner_quotes as quotes
from . import test_owner_supplier_quotes as supply
from .test_trade_fair_cost_gaps import fair
from .test_sheet_review_context import workbook


class ManualSeparatorTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerQuoteTests.verified_client
    payload = quotes.OwnerQuoteTests.payload
    post = staticmethod(quotes.OwnerQuoteTests.post)

    def test_bad_line_never_creates_or_revises_then_correction_works(self):
        client, csrf = self.verified_client(self.owner)
        fields = dict(action="create", csrfmiddlewaretoken=csrf, request_key=uuid4().hex, **self.payload())
        for key, raw in (("cost_1", "2__50"), ("quantity_1", "1_0"), ("margin_1", "2_0")):
            response = self.post(client, {**fields, key: raw})
            self.assertContains(response, raw, status_code=400)
            self.assertFalse(BusinessQuoteRevision.objects.exists())
        self.assertEqual(self.post(client, fields).status_code, 302)
        saved = BusinessQuoteRevision.objects.get()
        self.assertEqual(saved.snapshot["calculation"]["tiers"][0]["tier_total"], "31.30")
        update = dict(fields, action="revise", draft_id=str(saved.draft_id),
                      expected_revision="1", request_key=uuid4().hex)
        self.assertEqual(self.post(client, dict(update, cost_1="2__50")).status_code, 400)
        self.assertEqual(BusinessQuoteRevision.objects.count(), 1)
        self.assertEqual(self.post(client, dict(update, cost_1="2.60")).status_code, 302)
        self.assertEqual(BusinessQuoteRevision.objects.count(), 2)


class SupplierSeparatorTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(supply.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = supply.OwnerSupplierQuoteTests.verified_client
    create_sourcing = supply.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = supply.OwnerSupplierQuoteTests.reply_fields
    post = staticmethod(supply.OwnerSupplierQuoteTests.post)

    def test_invalid_supplier_price_and_correction(self):
        client, csrf = self.verified_client()
        inquiry, url = self.create_sourcing(client, csrf)
        fields = self.reply_fields(csrf, inquiry, unit_price="2__50")
        self.assertEqual(self.post(client, url, fields).status_code, 400)
        self.assertFalse(OwnerSupplierReply.objects.exists())
        self.assertEqual(self.post(client, url, dict(fields, unit_price="2.50")).status_code, 302)
        self.assertEqual(OwnerSupplierReply.objects.count(), 1)

    def test_fair_cost_keeps_only_valid_sibling_cells(self):
        first, second = preview(fair(F4="2__50", AB4=2, F5=3, AB5="1__25"), "cost")
        self.assertEqual(first["values"], {"item": "A", "usage": "2"})
        self.assertEqual(second["values"], {"item": "B", "old": "3"})
        self.assertIn("F4 历史价无效", first["context"])
        self.assertIn("AB5 用量无效", second["context"])

    def test_whole_cell_must_be_valid_before_loading_prices_and_usage(self):
        for text in ("2__50", "0" * 179 + "25"):
            cells = dict(A12="序号", B12="参考图片", C12="规格", D12="采购量（米）", E12="单价",
                         A13=1, C13="蓝", D13=2, E13=text, F13=5, A14=2, C14="红", D14=3, E14="1.25")
            first, second = preview(workbook(cells), "material")
            self.assertEqual(first["values"], {"name": "蓝", "unit": "米"})
            self.assertIn("E13", first["context"])
            self.assertNotIn("数量乘单价", first["context"])
            self.assertIn("需补单价", " ".join(first["contract_checks"]))
            self.assertNotIn("按明细计算合计", " ".join(first["contract_checks"]))
            self.assertEqual(second["values"]["unit_price"], "1.25")
            cells["E13"] = "2.50"
            corrected, _ = preview(workbook(cells), "material")
            self.assertIn("按明细计算合计 8.75 元", " ".join(corrected["contract_checks"]))
            a, b = preview(fair(F4=text, AB4=2, F5=3, AB5=text), "cost")
            self.assertNotIn("old", a["values"])
            self.assertNotIn("usage", b["values"])
            self.assertIn("F4 历史价无效", a["context"])
            self.assertIn("AB5 用量无效", b["context"])
