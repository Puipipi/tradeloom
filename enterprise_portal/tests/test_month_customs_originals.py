"""Only specifically filed customs originals belong to a declaration's booked month."""
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models import QuerySet
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import OrderAttachment
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_month_evidence as monthly
from . import test_trade_handoff as workflow
from .test_trade_handoff import day


class DeclarationOriginalTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(monthly.MonthEvidenceTests.setUpTestData.__func__)
    verified_client = monthly.MonthEvidenceTests.verified_client
    make_order = monthly.MonthEvidenceTests.make_order
    post = monthly.MonthEvidenceTests.post
    pack = monthly.MonthEvidenceTests.pack
    file = monthly.MonthEvidenceTests.file
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url
    first = b"%PDF-1.5\nFIRST\n%%EOF"
    last = b"%PDF-1.5\nLAST\n%%EOF"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.url = self.shipping = reverse("enterprise-trade-shipping")
        self.ops = reverse("enterprise-trade-operations")
        self.fields = dict(action="month_evidence", month="2024-02", csrfmiddlewaretoken=self.csrf)
        self.order = self.make_order(self.owner, "A")

    def ship(self, ref="D1", date="2024-02-29", stage="已报关", order=None):
        order = order or self.order
        return order.steps.create(actor=order.owner, kind="ship",
                                  details=dict(stage=stage, ref=ref, day=date, note="模拟"))

    def submit(self, raw=first, **changes):
        fields = dict(action="file_original", csrfmiddlewaretoken=self.csrf, category="报关单",
                      reference="D1", confirm_file="on", revision=self.order.revision,
                      attachment=SimpleUploadedFile("scan.pdf", raw))
        return self.client.post(self.step_url("documents"), fields | changes)

    def test_confirmed_owner_shipment_to_filed_replacement_and_month_pack(self):
        plan, = workflow.TradeHandoffTests.prepare_reports(self)
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=day(10), terms="模拟")
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=8, good=100, bad=0, waste=0, used=100)
        self.step("quality", item="A", day=day(), checked=10, defects=0, decision="通过", note="模拟")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        self.step("ship", stage="已订舱", day=day(), ref="BOOK", note="模拟")
        event = self.step("ship", stage="已报关", day=day(), ref="D1", note="模拟")
        page = self.client.get(self.step_url("documents"))
        self.assertContains(page, '<option value="报关单">报关单</option>', html=True)
        self.assertContains(page, "已报关")
        self.assertContains(self.client.get(self.shipping), "报关号")
        before = self.order.revision
        self.assertEqual(self.submit().status_code, 302)
        self.order.refresh_from_db()
        original = self.order.steps.last()
        self.assertEqual(original.details["declaration_step"], event.pk)
        self.assertContains(self.submit(), "文件内容与上次相同")
        self.assertContains(self.submit(self.last, revision=before), "订单有新记录")
        self.assertEqual(self.submit(self.last).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before + 2)
        self.assertEqual(self.order.steps.last().details["edition"], 2)
        old = self.client.get(self.step_url("documents") + f"&original={original.pk}")
        self.assertEqual(b"".join(old.streaming_content), self.first)
        month = str(day())[:7]
        data, index = self.pack(month=month)
        self.assertEqual(data.read("originals/0001.pdf"), self.last)
        self.assertEqual(set(data.namelist()), {"index.txt", f"tradeloom-{month}.xlsx", "originals/0001.pdf"})
        self.assertIn("报关单 第 2 版", index)
        self.assertIn("出运凭证索引 第 3 行", index)
        book = load_workbook(BytesIO(data.read(f"tradeloom-{month}.xlsx")))
        self.assertEqual(book["出运凭证索引"]["D3"].value, "D1")
        self.assertEqual(self.order.steps.filter(kind="stock").count(), 2)

    def test_wrong_owner_cross_order_same_number_and_month_isolation(self):
        self.ship()
        peer = self.make_order(self.other_owner, "A")
        other = self.make_order(self.owner, "B")
        self.ship(order=peer)
        self.ship(order=other, date="2024-03-01")
        foreign = self.file(peer, "D1", self.last, "报关单")
        self.file(other, "D1", self.last, "报关单")
        url = self.ops + f"?order={peer.pk}&tab=documents"
        self.assertEqual(self.client.post(url, dict(action="file_original", category="报关单", reference="D1",
            confirm_file="on", attachment=SimpleUploadedFile("doc.pdf", self.first),
            csrfmiddlewaretoken=self.csrf, revision=peer.revision)).status_code, 404)
        self.assertEqual(self.client.get(url + f"&original={foreign.pk}").status_code, 404)
        self.assertEqual(self.submit().status_code, 302)
        data, index = self.pack()
        self.assertEqual(data.read("originals/0001.pdf"), self.first)
        self.assertIn("共附 1 份，未附 0 条", index)
        data, index = self.pack(month="2024-03")
        self.assertEqual(data.read("originals/0001.pdf"), self.last)
        self.assertIn("共附 1 份，未附 0 条", index)

    def test_declared_reference_is_explicit_and_existing_upload_guards_still_apply(self):
        self.ship(stage="已订舱")
        self.assertContains(self.submit(), "唯一的同号“已报关”记录")
        self.ship()
        self.assertContains(self.submit(reference="D10"), "唯一的同号“已报关”记录")
        self.assertEqual(self.submit(csrfmiddlewaretoken="").status_code, 403)
        self.assertIn("confirm_file", self.submit(confirm_file="").context["file_form"].errors)
        self.assertContains(self.submit(b"not a PDF"), "无法识别")
        self.assertContains(self.submit(b"x" * (8 * 1024**2 + 1)), "超过 8 MB")
        self.assertFalse(self.order.steps.filter(kind="attachment").exists())
        self.assertEqual(self.submit().status_code, 302)
        data, index = self.pack()
        self.assertEqual(data.read("originals/0001.pdf"), self.first)
        self.assertIn("共附 1 份，未附 1 条", index)

    def test_rejected_declaration_pack_releases_cursor_before_workbook_retry(self):
        self.ship()
        self.assertEqual(self.submit().status_code, 302)

        iterator = QuerySet.iterator

        def tracked(query, *args, **kwargs):
            # Keep the real iterator alive so collection timing cannot mask a leaked cursor.
            rows = iterator(query, *args, **kwargs)
            self.addCleanup(rows.close)
            return rows

        def opened():
            if connection.vendor != "postgresql":
                return set()
            with connection.cursor() as cursor:
                cursor.execute("SELECT name FROM pg_cursors")
                return set(cursor.fetchall())

        before = opened()
        with patch("enterprise_portal.trade_month_evidence.MAX_ROWS", 0), patch.object(QuerySet, "iterator", tracked):
            self.assertContains(self.post(), "单独下载核对表", status_code=400)
            self.assertEqual(opened(), before)
            self.assertEqual(self.post(action="month_book").status_code, 200)

    def test_legacy_unlinked_steps_and_file_names_do_not_establish_document_type(self):
        self.ship()
        for category in ("收付款", "提单", "销售合同"):
            reply = self.submit(category=category, attachment=SimpleUploadedFile("报关单-D1.pdf", self.last))
            self.assertEqual(reply.status_code, 302)
            self.order.refresh_from_db()
        data, index = self.pack()
        self.assertFalse(any(n.startswith("originals/") for n in data.namelist()))
        self.assertIn("报关单", index)
        self.assertNotIn("无独立归档类别", index)
        self.assertEqual(self.submit().status_code, 302)
        for edition, extra in [(2, {}), (3, {"declaration_step": 99999999}), (4, {})]:
            row = self.order.steps.create(actor=self.owner, kind="attachment",
                details=dict(reference="D1", category="报关单", edition=edition, filename="scan.pdf", **extra))
            if edition < 4:
                OrderAttachment.objects.create(step=row, content=self.last)
            data, index = self.pack()
            self.assertFalse(any(n.startswith("originals/") for n in data.namelist()))
            self.assertIn("未附", index)
            self.assertIn("原件缺失" if edition == 4 else "未核对", index)

    def test_ambiguous_undated_and_invalid_shipments_are_never_assigned_by_upload_date(self):
        self.ship()
        self.assertEqual(self.submit().status_code, 302)
        self.order.refresh_from_db()
        self.ship(date="2024-03-01")
        self.ship(ref="BAD", date="2024-02-30")
        self.ship(ref="NONE", date=None)
        self.assertContains(self.submit(self.last), "唯一的同号“已报关”记录")
        self.assertContains(self.submit(reference="BAD"), "报关日期无效")
        self.assertContains(self.submit(reference="NONE"), "报关日期无效")
        for month in ("2024-02", "2024-03"):
            data, index = self.pack(month=month)
            self.assertIn("同号记录不唯一", index)
            self.assertFalse(any(n.startswith("originals/") for n in data.namelist()))
            if month == "2024-02":
                self.assertIn("日期无效", index)
        self.assertEqual(self.order.steps.filter(kind="attachment").count(), 1)
