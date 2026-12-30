"""Synthetic form and ZIP round trips for dispatch SLA and confidentiality revisions."""
from datetime import date, timedelta
from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from enterprise_portal.deadlines import summary, today
from enterprise_portal.models import PurchaseAgreementRecord, PurchaseReturn, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase


class SignedReturnTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("synthetic-clock", email="clock@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Clock", customer="模拟",
                                                  due=today(), currency="USD")
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
                                     details={"item": "A", "name": "织带", "qty": 100, "per_box": 25})
        line = TradeStep.objects.create(order=self.order, actor=self.owner, kind="material",
            details=dict(vendor="模拟工厂", material="M", purchase="PO-QA", item="A", usage=1,
                         spare=0, unit="米", arrival=today().isoformat()))
        self.create = f"{self.url}?order={self.order.pk}&line={line.pk}"
        self.friday = date(2024, 5, 10)
        self.data = dict(action="save", sent=self.friday, contact="经办", workdays=1, start_basis="sent",
                         confidentiality_scope="restricted", secret_from=self.friday, terms="INTERNAL-001")
        image = BytesIO()
        Image.new("RGB", (5, 7), "red").save(image, "PNG")
        self.raw = image.getvalue()

    def save(self, **extra):
        self.assertEqual(self.client.post(self.create, dict(self.data, **extra)).status_code, 302)
        self.contract = PurchaseReturn.objects.get(order=self.order)
        self.link = self.url + f"?contract={self.contract.pk}"

    def sign(self, stamp, **extra):
        data = dict(action="file", revision=self.contract.revision, verified="on", received=stamp,
                    attachment=SimpleUploadedFile("review.png", self.raw))
        return self.client.post(self.link, dict(data, **extra))

    def test_sent_default_clock_signed_without_separate_confirmation(self):
        form = self.client.get(self.create).context["form"]
        self.assertEqual(form["start_basis"].value(), "sent")
        self.assertEqual(form["workdays"].value(), 1)
        self.save()
        self.assertEqual(self.contract.due, date(2024, 5, 13))
        self.assertIsNone(self.contract.confirmed)
        self.assertEqual(summary(self.owner)["follow"], 1)
        self.assertContains(self.sign("2024-05-09T23:59"), "不能早于发出日")
        self.assertContains(self.sign("2024-05-13T23:59", verified="false"), "归档前请勾选")
        self.assertEqual(self.contract.agreements.count(), 1)
        self.assertEqual(self.sign("2024-05-13T23:59").status_code, 302)
        self.contract.refresh_from_db()
        self.assertEqual(bytes(self.contract.receipt.content), self.raw)
        self.assertEqual(summary(self.owner)["follow"], 0)
        page = self.client.get(self.link)
        self.assertContains(page, "发出后 1 个工作日参考 · 2024-05-13 · 按期签回")
        self.assertContains(page, "严禁向第三方泄露或展示合同与款式")
        self.assertContains(page, "经办人已勾选核对签字和盖章")
        self.assertEqual(self.contract.agreements.first().event, "file")

    def test_two_clocks_are_independent_in_summary_and_owner_export(self):
        del self.data["start_basis"]
        self.save(confirmed="2024-05-13")
        self.assertEqual((self.contract.start_basis, self.contract.due), ("confirmed", date(2024, 5, 14)))
        self.assertEqual(self.sign("2024-05-14T00:00").status_code, 302)
        page = self.client.get(self.link)
        self.assertContains(page, "供应商确认次日起算 · 1 个工作日 · 按期签回")
        self.assertContains(page, "发出后 1 个工作日参考 · 2024-05-13 · 逾期签回")
        bundle = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=documents"
        response = self.client.post(bundle, dict(action="evidence", revision=self.order.revision))
        with ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
            index = archive.read("01-先看这里.txt").decode("utf-8-sig")
            self.assertIn("发出后 1 个工作日参考　2024-05-13 · 逾期签回", index)
            self.assertIn("供应商确认次日起算 · 1 个工作日 · 指定截止日 无 · 按期签回", index)
            self.assertIn("保密生效日　2024-05-10", index)
            self.assertIn("严禁向第三方泄露或展示合同与款式", index)
        self.client.force_login(User.objects.create_superuser("outsider", email="outsider@example.test"))
        self.assertEqual(self.client.get(self.link).status_code, 404)
        self.assertEqual(self.client.get(self.url + f"?file={self.contract.pk}").status_code, 404)
        self.assertEqual(self.client.post(bundle, dict(action="evidence", revision=self.order.revision)).status_code, 404)

    def test_calendar_override_and_no_implicit_scope_changes(self):
        self.assertEqual(self.client.post(self.create, dict(self.data, start_basis=["sent", "confirmed"])).status_code, 400)
        self.assertContains(self.client.post(self.create, dict(self.data, terms="")), "请记录实际")
        self.save(days_off="2024-05-13", days_on="2024-05-11", override="2024-05-16")
        self.assertEqual(self.contract.due, date(2024, 5, 16))
        self.assertContains(self.client.get(self.link), "发出后 1 个工作日参考 · 2024-05-11")
        self.assertEqual(self.sign("2024-05-14T08:00").status_code, 302)
        self.contract.refresh_from_db()
        fields = dict(action="save", revision=2, terms="NEW-002", secret_from=today()+timedelta(days=1))
        self.assertContains(self.client.post(self.link, dict(fields, confidentiality_scope="")), "不能直接清空")
        self.assertEqual(self.client.post(self.link, fields).status_code, 302)
        self.assertEqual(self.client.post(self.link, fields).status_code, 409)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.confidentiality_scope, "restricted")
        self.assertEqual(bytes(self.contract.receipt.content), self.raw)
        self.assertEqual([r.snapshot["terms"] for r in self.contract.agreements.all()],
                         ["NEW-002", "INTERNAL-001", "INTERNAL-001"])
        self.assertContains(self.client.get(self.link), "尚未生效")
        self.assertEqual(self.client.get(self.url + f"?file={self.contract.pk}&contract={self.contract.pk}").status_code, 400)
        with self.assertRaises(ValidationError):
            PurchaseAgreementRecord.objects.first().delete()

    def test_legacy_initial_terms_snapshotted_before_edit(self):
        record = PurchaseReturn.objects.create(order=self.order, sent=self.friday, vendor="旧厂",
                                               purchase="OLD", contact="经办", terms="OLD-1", revision=8)
        url = self.url + f"?contract={record.pk}"
        self.assertFalse(record.agreements.exists())
        self.assertContains(self.client.get(url), "等供应商确认")
        self.assertFalse(record.agreements.exists())
        self.assertEqual(self.client.post(url, dict(self.data, revision=8)).status_code, 302)
        self.assertEqual([(r.revision, r.event, r.snapshot["terms"]) for r in record.agreements.all()],
                         [(9, "save", "INTERNAL-001"), (8, "legacy", "OLD-1")])
