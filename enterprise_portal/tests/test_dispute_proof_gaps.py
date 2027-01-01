"""Local dispute exports: document gaps within a category without changing the payload."""
from io import BytesIO
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class DisputeProofTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = self.new_order(self.owner, "Local")
        self.docs = self.step_url("documents")
        self.step("contract", contract="Synthetic", amount=100, deposit=0, balance_date=flow.day(6), terms="Test")

    def new_order(self, owner, number):
        return TradeOrder.objects.create(owner=owner, number=number, customer="Synthetic", currency="CNY", due=flow.day(5))

    def file(self, category, reference, marker, other=None):
        order = other or self.order
        client, csrf = self.verified_client(order.owner)
        raw = b"%PDF-1.5\n" + marker.encode("ascii") + b"\n%%EOF"
        response = client.post(f"{self.ops}?order={order.pk}&tab=documents", dict(
            action="file_original", revision=order.revision, category=category, reference=reference,
            csrfmiddlewaretoken=csrf, confirm_file="on", attachment=SimpleUploadedFile("proof.pdf", raw)))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        return f"其他原件/记录-{order.steps.last().pk}.pdf", raw

    def packet(self, include):
        result = self.client.post(self.docs, dict(action="evidence", revision=self.order.revision,
            csrfmiddlewaretoken=self.csrf, originals="on" if include else ""))
        self.assertEqual(result["Content-Type"], "application/zip")
        self.assertIn("no-store", result["Cache-Control"])
        with ZipFile(BytesIO(b"".join(result.streaming_content))) as archive:
            self.assertIsNone(archive.testzip())
            index = archive.read("01-先看这里.txt").decode("utf-8-sig")
            return index, {name: archive.read(name) for name in archive.namelist() if "/" in name}

    def test_each_payment_needs_its_own_exact_file_reference(self):
        first = self.step("payment", direction="客户到账", day=flow.day(), amount=50, ref="R1", note="Paid")
        second = self.step("payment", direction="实际支出", day=flow.day(), amount=10, ref="R2", note="Expense",
                           evidence="file:///unused/private.png")
        expected = dict([self.file("收付款", "R1", "First"), self.file("收付款", "R20", "Similar"),
                         self.file("销售合同", "R2", "WrongCategory")])
        self.file("收付款", "R2", "Sibling", self.new_order(self.owner, "Sibling"))
        self.file("收付款", "R2", "Foreign", self.new_order(self.other_owner, "Local"))
        before = self.order.revision
        for include in (False, True):
            with self.subTest(originals=include):
                index, files = self.packet(include)
                self.assertEqual(files, expected if include else {})
                self.assertNotIn("file://", index)
                self.assertNotIn(f"待核对　收付款记录 #{first.pk}　", index)
                self.assertIn(f"待核对　收付款记录 #{second.pk}　未找到同类同号的归档原件", index)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before)
        expected.update([self.file("收付款", "R2", "Second")])
        index, files = self.packet(True)
        self.assertNotIn(f"待核对　收付款记录 #{second.pk}　", index)
        self.assertEqual(files, expected)

    def test_only_bill_copy_stage_requires_a_bill_and_repeated_numbers_need_review(self):
        def ship(stage, ref):
            return self.order.steps.create(actor=self.owner, kind="ship",
                details=dict(stage=stage, day=flow.day().isoformat(), ref=ref, note="Checked"))
        booked = ship("已订舱", "BOOK")
        ship("已出运", "BL-2")
        copy = ship("已交提单副本", "BL-2")
        expected = dict([self.file("提单", "BL-20", "Similar")])
        index, files = self.packet(True)
        self.assertNotIn(f"待核对　提单记录 #{booked.pk}　", index)
        self.assertIn(f"待核对　提单记录 #{copy.pk}　未找到同类同号的归档原件", index)
        self.assertEqual(files, expected)
        expected.update([self.file("提单", "BL-2", "Copy")])
        index, files = self.packet(True)
        self.assertIn(f"待核对　提单记录 #{copy.pk}　同号记录不唯一", index)
        self.assertEqual(files, expected)

    def test_bill_and_payment_numbers_are_independent_and_blank_numbers_need_review(self):
        payment = self.step("payment", direction="客户到账", day=flow.day(), amount=20, ref="B1", note="Test")
        copy = self.order.steps.create(actor=self.owner, kind="ship",
            details=dict(stage="已交提单副本", day=flow.day().isoformat(), ref="B1", note="Checked"))
        legacy = self.order.steps.create(actor=self.owner, kind="payment",
            details=dict(day=flow.day().isoformat(), direction="实际支出", amount="2", ref=""))
        self.file("提单", "B1", "Original")
        index, files = self.packet(False)
        self.assertEqual(files, {})
        self.assertIn("本次不附签章或其他原件", index)
        self.assertNotIn(f"待核对　提单记录 #{copy.pk}　", index)
        self.assertIn(f"待核对　收付款记录 #{payment.pk}　未找到同类同号的归档原件", index)
        self.assertIn(f"待核对　收付款记录 #{legacy.pk}　未填编号", index)

    def test_no_silent_fallback_to_earlier_file_when_latest_bytes_missing(self):
        row = self.step("payment", direction="客户到账", day=flow.day(), amount=10, ref="Final", note="Test")
        old = dict([self.file("收付款", "Final", "Old")])
        self.order.steps.create(actor=self.owner, kind="attachment",
            details=dict(category="收付款", reference="Final", edition=2, filename="missing.pdf"))
        index, files = self.packet(True)
        self.assertEqual(files, old)
        self.assertIn(f"待核对　收付款记录 #{row.pk}　最新归档记录缺少原件", index)
        self.assertIn("第 2 版　原件缺失", index)
