"""Ordinary partial evidence must not turn into a stronger assertion in a report."""
from datetime import date
from io import BytesIO

from django.contrib.auth.models import User
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import CompanyProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as owners


class WorksheetEvidenceTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("worksheet-owner")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines") + "?prepare="
        self.order = TradeOrder.objects.create(owner=self.owner, number="QA-01", customer="模拟",
                                               currency="USD", due=date(2026, 10, 3), revision=2)
        profile = CompanyProfile.objects.create(owner=self.owner, name_en="TEST", name_cn="企业")
        self.order.steps.create(actor=self.owner, kind="design", details={"item": "003", "name": "新版缎带"})
        self.chosen = {"source_order": str(self.order.pk), "source_revision": self.order.revision,
                       "revision": profile.revision, "reviewed": "on"}

    def export(self, kind, edit=None):
        url = self.url + kind
        lookup = self.client.post(url, {"bring_order": self.order.number})
        initial = lookup.context["worksheet"].initial
        # Browser form encoders serialize textarea line endings as CRLF.
        data = {key: value.replace("\n", "\r\n") for key, value in initial.items()}
        response = self.client.post(url, data | self.chosen | (edit or {}))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        return list(load_workbook(BytesIO(response.content)).active.values)

    def test_unsigned_order_currency_is_only_an_order_reference(self):
        self.assertFalse(self.order.steps.filter(kind="contract").exists())
        rows = self.export("forex")
        self.assertIn(("订单币种（非实收实付）", "USD", "所选订单"), rows)
        self.assertNotIn("合同币种", str(rows))
        self.assertIn(("实际币种、金额和日期", None, "待核对"), rows)

    def test_multiline_goods_keep_origin_on_browser_roundtrip_but_edits_are_manual(self):
        self.order.steps.create(actor=self.owner, kind="design", details={"item": "009", "name": "新款"})
        label = "订单款号和品名（按实发复核）"
        expected = "003 · 新版缎带\n009 · 新款"
        self.assertIn((label, expected, "所选订单"), self.export("booking"))
        changed = self.export("origin", {"order_goods": expected.replace("009", "008")})
        self.assertIn((label, expected.replace("009", "008"), "本次填写"), changed)
        self.assertIn((label, None, "待核对"), self.export("declaration", {"order_goods": ""}))

    def test_valid_long_order_is_not_rejected_by_transport_line_endings(self):
        for i in range(10):
            self.order.steps.create(actor=self.owner, kind="design",
                                    details={"item": str(i), "name": "织带" * 45})
        rows = self.export("declaration")
        chunks = [text for label, text, origin in rows if origin == "所选订单" and label != "内部订单号"]
        expected = "\n".join(["003 · 新版缎带"] + [f"{i} · " + "织带" * 45 for i in range(10)])
        self.assertEqual("".join(chunks), expected)
        data = self.chosen | {"order_goods": expected.replace("\n", "\r\n") + "X"}
        response = self.client.post(self.url + "declaration", data)
        self.assertIn("order_goods", response.context["worksheet"].errors)


class MarketEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(owners.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = owners.OwnerSupplierQuoteTests.verified_client

    def post(self, market="甲地", code="A1", **overrides):
        client, token = self.verified_client()
        data = dict(action="market_sample", source="公开样本 01", coverage="同渠道同规格",
                    start="2025-01-01", end="2025-02-01", comparable="on", csrfmiddlewaretoken=token,
                    samples=f"{market}\t{code}\t缎带\t未知\t涤纶\t红\t标准\t卷\t8\n"
                            f"{market}\tA2\t缎带\t未知\t涤纶\t蓝\t标准\t卷\t2")
        return client.post(reverse("enterprise-trade-operations") + "?report=styles", data | overrides)

    def test_explicit_missing_identity_never_produces_a_regional_leader(self):
        for changes in ({"market": "未知"}, {"code": "-"}, {"market": "未披露"},
                        {"market": "未提供"}, {"code": " 未提供 "}, {"source": "未提供"},
                        {"coverage": "Not Provided"}, {"code": "Ｎｏｔ　Ｐｒｏｖｉｄｅｄ"},
                        {"source": "未知"}, {"coverage": "－"}, {"market": "Unknown"},
                        {"code": "Ｎ／Ａ"}, {"coverage": "—"}, {"source": "？"}):
            with self.subTest(changes=changes):
                response = self.post(**changes)
                self.assertTrue(response.context["market_form"].errors)
                self.assertNotIn("market_regions", response.context)
        self.assertFalse(TradeStep.objects.exists())

    def test_unknown_attribute_is_allowed_and_does_not_replace_the_sample_identity(self):
        page = self.post(market="NA", code="A-01")
        region, = page.context["market_regions"]
        self.assertEqual(region["leaders"], ["A-01"])
        self.assertEqual(dict(region["dimensions"])["风格"], [("未知", 2, 10)])
        region, = self.post(code="NA").context["market_regions"]
        self.assertEqual(region["leaders"], ["NA"])
        self.assertFalse(TradeStep.objects.exists())
