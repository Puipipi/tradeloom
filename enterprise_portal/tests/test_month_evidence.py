"""Owner-only accounting pack, exercised through the real monthly export and filing routes."""
from datetime import date
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import OrderAttachment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures


class MonthEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.url = reverse("enterprise-trade-shipping")
        self.ops = reverse("enterprise-trade-operations")
        self.fields = dict(action="month_evidence", month="2024-02", csrfmiddlewaretoken=self.csrf)
        self.order = self.make_order(self.owner, "A")

    def make_order(self, owner, number):
        return TradeOrder.objects.create(owner=owner, number=number, currency="CNY",
                                         customer="仅供模拟", due=date(2025, 1, 1))

    def post(self, **changes):
        return self.client.post(self.url, self.fields | changes)

    def payment(self, order, reference, day="2024-02-29"):
        return order.steps.create(actor=order.owner, kind="payment", details=dict(day=day, ref=reference,
            amount="12", direction="实际支出", note="模拟", evidence="file:///unused/ignored.png"))

    def file(self, order, reference, payload, category="收付款"):
        client, csrf = self.verified_client(order.owner)
        url = self.ops + f"?order={order.pk}&tab=documents"
        reply = client.post(url, dict(action="file_original", csrfmiddlewaretoken=csrf, revision=order.revision,
            category=category, reference=reference, confirm_file="on",
            attachment=SimpleUploadedFile("sample.pdf", payload)))
        self.assertEqual(reply.status_code, 302)
        order.refresh_from_db()
        return order.steps.last()

    def pack(self, **changes):
        response = self.post(**changes)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        data = ZipFile(BytesIO(b"".join(response.streaming_content)))
        self.addCleanup(data.close)
        self.assertIsNone(data.testzip())
        index = data.read("index.txt").decode("utf-8-sig")
        return data, index

    def test_month_pack_only_exact_owner_order_category_and_booked_dates(self):
        peer = self.make_order(self.other_owner, "A")
        same = self.make_order(self.owner, "B")
        for order, ref, day in ((self.order, "R1", "2024-02-29"), (peer, "R1", "2024-02-29"),
                                (same, "R1", "2024-03-01"), (self.order, "OLD", "2024-01-31")):
            self.payment(order, ref, day)
        raw = b"%PDF-1.5\nRIGHT\n%%EOF"
        self.file(self.order, "R1", raw)
        for order, ref, category in ((peer, "R1", "收付款"), (same, "R1", "收付款"),
                                     (self.order, "OLD", "收付款"), (self.order, "R1", "销售合同"),
                                     (self.order, "R10", "收付款"), (self.order, "未关联", "收付款")):
            self.file(order, ref, b"%PDF-1.5\nEXCLUDED\n%%EOF", category)
        before = TradeStep.objects.count()
        data, index = self.pack()
        self.assertEqual(set(data.namelist()), {"index.txt", "tradeloom-2024-02.xlsx", "originals/0001.pdf"})
        self.assertEqual(data.read("originals/0001.pdf"), raw)
        self.assertIn("收支流水 第 2 行", index)
        self.assertIn("originals/0001.pdf", index)
        self.assertNotIn("file://", index)
        self.assertEqual(TradeStep.objects.count(), before)
        book = load_workbook(BytesIO(data.read("tradeloom-2024-02.xlsx")))
        self.assertEqual(book["收支流水"].max_row, 2)
        self.assertEqual(book["收支流水"]["A2"].value, "2024-02-29")

    def test_month_pack_skips_ambiguous_undated_invalid_and_missing_revisions(self):
        for ref, day in (("X", "2024-03-01"), ("Y", None), ("Z", "2024-02-30")):
            self.payment(self.order, ref, day)
            if ref != "Z":
                self.payment(self.order, ref)
            self.file(self.order, ref, b"%PDF-1.5\nambiguous\n%%EOF")
        self.payment(self.order, "")
        self.payment(self.order, "NO-FILE")
        self.payment(self.order, "MISSING")
        self.file(self.order, "MISSING", b"%PDF-1.5\nOLD\n%%EOF")
        self.order.steps.create(kind="attachment", actor=self.owner,
            details=dict(reference="MISSING", category="收付款", edition=2, filename="missing.pdf"))
        data, index = self.pack()
        self.assertEqual(set(data.namelist()), {"index.txt", "tradeloom-2024-02.xlsx"})
        self.assertEqual(index.count("同号记录不唯一"), 2)
        for reason in ("日期无效", "未填编号", "未找到同号原件", "最新版原件缺失"):
            self.assertIn(reason, index)

    def test_month_pack_shipment_and_latest_version_use_generated_names(self):
        for stage, ref in (("已报关", "CUSTOMS"), ("已交提单副本", "BL"), ("已订舱", "BOOK")):
            self.order.steps.create(actor=self.owner, kind="ship", details=dict(
                stage=stage, day="2024-02-01", ref=ref, note="模拟"))
            self.file(self.order, ref, b"%PDF-1.5\nFIRST\n%%EOF", "提单")
        row = self.order.steps.create(actor=self.owner, kind="attachment",
            details=dict(category="提单", reference="BL", edition=2, filename="../../unsafe\r\nname.PDF"))
        raw = b"%PDF-1.5\nLATEST\n%%EOF"
        OrderAttachment.objects.create(step=row, content=raw)
        data, index = self.pack()
        self.assertEqual(set(data.namelist()), {"index.txt", "tradeloom-2024-02.xlsx", "originals/0001.pdf"})
        self.assertEqual(data.read("originals/0001.pdf"), raw)
        self.assertIn("出运凭证索引 第 3 行", index)
        self.assertIn("第 2 版", index)
        self.assertIn("报关单", index)
        self.assertNotIn("unsafe", index)

    def test_month_pack_retains_workbook_and_optional_wages(self):
        report = self.order.steps.create(actor=self.owner, kind="report", details=dict(
            plan="A", day="2024-02-01", operator="模拟", hours="1", good=2, bad=0))
        self.order.steps.create(actor=self.owner, kind="work_rate", details=dict(
            day="2024-02-01", report_id=str(report.pk), payee="仅供核对", shift="早", method="按人时",
            quantity="1", wage_rate="17", amount="17", evidence="核对"))
        for rates in ({}, {"include_rates": "on"}):
            normal = self.post(action="month_book", **rates)
            expected = load_workbook(BytesIO(normal.content))
            data, index = self.pack(**rates)
            book = load_workbook(BytesIO(data.read("tradeloom-2024-02.xlsx")))
            self.assertEqual([(s.title, list(s.values)) for s in book], [(s.title, list(s.values)) for s in expected])
            self.assertEqual("按人或班组汇总" in book, bool(rates))
            self.assertNotIn("仅供核对", index)
            self.assertIn("没有可核对的收支或出运记录", index)

    def test_month_exports_reject_ambiguous_selections(self):
        for action, other in (("month_book", "month_evidence"), ("month_evidence", "month_book")):
            for changes in ({"month": ["2024-02", "2024-03"]}, {"month": ["2024-02"] * 2},
                            {"include_rates": ["off", "on"]}, {"include_rates": ["on", "on"]},
                            {"include_rates": "unexpected"}, {"action": [action, action]},
                            {"action": [action, "forecast"]}, {"action": [other, action]}):
                with self.subTest(action=action, changes=changes):
                    response = self.post(**({"action": action} | changes))
                    self.assertEqual(response.status_code, 400)

    def test_month_pack_requires_explicit_owner_post_and_valid_month(self):
        for url in (self.url, self.ops + "?report=risks"):
            page = self.client.get(url)
            self.assertContains(page, 'value="month_evidence"', count=1)
            self.assertContains(page, 'action="' + self.url + '"')
        self.assertNotEqual(self.client.get(self.url, self.fields)["Content-Type"], "application/zip")
        for month in ("2024-2", "2024-13", "2024-02/..", ["2024-02", "2024-03"]):
            self.assertEqual(self.post(month=month).status_code, 400)
        self.assertEqual(self.post(action=["month_book", "month_evidence"]).status_code, 400)
        self.assertEqual(self.post(include_rates=["off", "on"]).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.fields, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.client.post(self.url, self.fields | {"csrfmiddlewaretoken": ""}).status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.post(self.url, self.fields).status_code, 403)
        user = get_user_model().objects.create_user(username="month-pack-reader")
        for role in (None, "工厂登记员", "服务运维员"):
            if role:
                user.groups.set([Group.objects.get_or_create(name=role)[0]])
            client = EmailVerifiedClient()
            client.force_login(user)
            self.assertEqual(client.post(self.url, self.fields).status_code, 403)

    def test_month_pack_year_boundary_and_large_filed_original(self):
        self.payment(self.order, "DEC", "2023-12-31")
        self.payment(self.order, "JAN", "2024-01-01")
        self.file(self.order, "DEC", b"%PDF-1.5\nold\n%%EOF")
        # Exercise the on-disk spool without depending on any external files.
        raw = b"%PDF-1.5\n" + b"x" * (2 * 1024**2) + b"\n%%EOF"
        self.file(self.order, "JAN", raw)
        data, index = self.pack(month="2024-01")
        self.assertEqual(data.read("originals/0001.pdf"), raw)
        self.assertEqual(set(data.namelist()), {"index.txt", "tradeloom-2024-01.xlsx", "originals/0001.pdf"})
        self.assertIn("共附 1 份，未附 0 条", index)
        empty, notes = self.pack(month="2024-03")
        self.assertEqual(set(empty.namelist()), {"index.txt", "tradeloom-2024-03.xlsx"})
        self.assertIn("没有可核对的收支或出运记录", notes)

    def test_month_pack_limits_fail_closed_and_leave_standalone_book_available(self):
        self.payment(self.order, "R")
        self.file(self.order, "R", b"%PDF-1.5\nA\n%%EOF")
        for key in ("MAX_ROWS", "MAX_FILES", "MAX_BYTES"):
            with self.subTest(key=key), patch("enterprise_portal.trade_month_evidence." + key, 0):
                response = self.post()
                self.assertContains(response, "单独下载核对表", status_code=400)
                self.assertNotEqual(response["Content-Type"], "application/zip")
                self.assertEqual(self.post(action="month_book").status_code, 200)
