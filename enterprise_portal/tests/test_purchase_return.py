from datetime import date, timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from enterprise_portal.deadlines import CN, summary, today, workday
from enterprise_portal.models import PurchaseReceipt, PurchaseReturn, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class PurchaseReturnBoundaries(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("return-owner", email="return-owner@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")
        self.order = TradeOrder.objects.create(owner=self.owner, number="R12", customer="模拟", due=today(), currency="USD")
        self.day = today() - timedelta(days=5)
        buf = BytesIO()
        Image.new("RGB", (9, 7), "blue").save(buf, "PNG")
        self.raw = buf.getvalue()

    def record(self, reference):
        return PurchaseReturn.objects.create(
            order=self.order, vendor="模拟厂", purchase=reference, contact="模拟跟进人",
            sent=self.day, confirmed=self.day, workdays=1, due=workday(self.day, 1),
            secret_from=self.day, terms="模拟保密记录 R12",
        )

    def file(self, record, verified, **changes):
        data = dict(action="file", revision=record.revision, received=f"{self.day}T00:05",
                    attachment=SimpleUploadedFile("signed.png", self.raw), **changes)
        if verified is not None:
            data["verified"] = verified
        return self.client.post(f"{self.url}?contract={record.pk}", data)

    def test_purchase_save_rejects_conflicting_contracts_and_repeated_scalar_fields(self):
        a, b = self.record("R-A"), self.record("R-B")
        url = f"{self.url}?contract={a.pk}"
        for filed in (False, True):
            if filed:
                for record in (a, b):
                    self.assertEqual(self.file(record, "on").status_code, 302)
                    record.refresh_from_db()
            fields = dict(action="save", revision=a.revision, terms="New terms", secret_from=self.day)
            if not filed:
                fields.update(contact="Updated", sent=self.day, confirmed=self.day, workdays=1, override="",
                              days_on="", days_off="")
            before = list(PurchaseReturn.objects.order_by("pk").values())
            for suffix in (f"&contract={b.pk}", f"&order={self.order.pk}", "&line=1"):
                self.assertEqual(self.client.post(url + suffix, fields).status_code, 400)
            for key, value in fields.items():
                with self.subTest(filed=filed, key=key):
                    bad = dict(fields, **{key: ["other", value]})
                    self.assertEqual(self.client.post(url, bad).status_code, 400)
            self.assertEqual(list(PurchaseReturn.objects.order_by("pk").values()), before)
        self.assertEqual(self.client.post(url + "&pending=1&p=2", fields).status_code, 302)
        a.refresh_from_db()
        self.assertEqual((a.terms, bytes(a.receipt.content)), ("New terms", self.raw))

    def test_receipt_requires_one_positive_signature_check(self):
        for index, value in enumerate((None, "false", "0", "off", "no", "unknown", ["off", "on"], ["on", "on"])):
            with self.subTest(value=value):
                record = self.record(f"R-{index}")
                pending = summary(self.owner)["follow"]
                reply = self.file(record, value)
                record.refresh_from_db()
                archived = PurchaseReceipt.objects.filter(record=record).exists()
                self.assertEqual((reply.status_code, archived, record.revision, summary(self.owner)["follow"]),
                                 (200, False, 1, pending))
                self.assertIn("verified", reply.context["receipt_form"].errors)
                self.assertFalse(reply.context["receipt_form"]["verified"].value())

    def test_filing_preserves_original_and_does_not_grant_confidentiality_approval(self):
        record = self.record("R-signed")
        edit = f"{self.url}?contract={record.pk}"
        download = f"{self.url}?file={record.pk}"
        self.assertEqual(self.file(record, "on", approved="on", terms="ignored", contact="ignored").status_code, 302)
        record.refresh_from_db()
        stamp = record.receipt
        self.assertEqual(timezone.localtime(stamp.received, CN).strftime("%Y-%m-%d %H:%M"), f"{self.day} 00:05")
        self.assertEqual((record.terms, record.secret_from, record.contact), ("模拟保密记录 R12", self.day, "模拟跟进人"))
        self.assertEqual(summary(self.owner)["follow"], 0)
        self.assertEqual(self.file(record, "on").status_code, 400)
        saved = self.client.post(edit, dict(action="save", revision=record.revision, terms=record.terms,
            secret_from=record.secret_from, received="2020-01-01T01:01", contact="ignored", approved="on",
            attachment=SimpleUploadedFile("replacement.png", b"ignored")))
        self.assertEqual(saved.status_code, 302)
        record.refresh_from_db()
        self.assertEqual((record.receipt.pk, record.receipt.received, record.receipt.filename, bytes(record.receipt.content)),
                         (stamp.pk, stamp.received, "signed.png", self.raw))
        page = self.client.get(edit)
        self.assertContains(page, "模拟跟进人")
        self.assertContains(page, "模拟保密记录 R12")
        self.assertContains(page, f"{self.day} 00:05")
        self.assertNotContains(page, "已批准")
        response = self.client.get(download)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(b"".join(response.streaming_content), self.raw)
        self.client.force_login(User.objects.create_superuser("other", email="other@example.test"))
        self.assertEqual(self.client.get(download).status_code, 404)
        self.assertEqual(self.client.post(edit, dict(action="save", revision=record.revision, approved="on")).status_code, 404)
        self.assertNotContains(self.client.get(self.url), "R-signed")

    def test_supplier_days_agree_with_an_independent_calendar(self):
        closed = {date(2024, 2, 29), date(2024, 3, 4), date(2025, 1, 1)}
        opened = {date(2024, 3, 2), date(2024, 12, 29)}
        for start in (date(2024, 2, 28), date(2024, 3, 1), date(2024, 12, 27), date(2024, 12, 31)):
            days = [start + timedelta(days=i) for i in range(1, 550)]
            working = [d for d in days if (d.isoweekday() <= 5 and d not in closed) or d in opened]
            for count in (1, 2, 5, 20, 365):
                self.assertEqual(workday(start, count, closed, opened), working[count-1])
        for count in (0, 366):
            with self.assertRaises(ValueError):
                workday(self.day, count)

    def test_invalid_terms_retain_the_saved_deadline_and_effective_date_in_the_summary(self):
        record = self.record("R-summary")
        record.secret_from = today() + timedelta(days=5)
        record.save(update_fields=["secret_from"])
        url = f"{self.url}?contract={record.pk}"
        for filed in (False, True):
            if filed:
                self.assertEqual(self.file(record, "on").status_code, 302)
                record.refresh_from_db()
            original = (record.revision, record.due, record.secret_from, record.contact)
            page = self.client.post(url, dict(action="save", revision=record.revision, terms="",
                secret_from=self.day, sent=self.day, confirmed=self.day, workdays=2, override=self.day, contact="Edit"))
            self.assertEqual(page.status_code, 200)
            form, saved = page.context["form"], page.context["entry"]
            self.assertIn("terms", form.errors)
            self.assertEqual(form["secret_from"].value(), str(self.day))
            self.assertEqual((saved.revision, saved.due, saved.secret_from, saved.contact), original)
            self.assertContains(page, f"{record.secret_from} 生效")
            self.assertNotContains(page, "已生效")
            record.refresh_from_db()
            self.assertEqual((record.revision, record.due, record.secret_from, record.contact), original)
        self.assertEqual(bytes(record.receipt.content), self.raw)

    def test_unrelated_save_cannot_erase_undated_confidentiality_evidence(self):
        record = self.record("R-undated")
        record.secret_from = None
        record.save(update_fields=["secret_from"])
        self.assertEqual(self.file(record, "on").status_code, 302)
        record.refresh_from_db()
        edit = f"{self.url}?contract={record.pk}"
        revision = record.revision
        reply = self.client.post(edit, dict(action="save", revision=revision, approved="on"))
        record.refresh_from_db()
        self.assertEqual((reply.status_code, record.terms, record.revision), (200, "模拟保密记录 R12", revision))
        self.assertIn("terms", reply.context["form"].errors)
        self.assertEqual(bytes(record.receipt.content), self.raw)
        # A complete form can still record the effective date without altering the text or original.
        saved = self.client.post(edit, dict(action="save", revision=revision, terms=record.terms, secret_from=self.day))
        self.assertEqual(saved.status_code, 302)
        record.refresh_from_db()
        self.assertEqual((record.secret_from, record.terms, bytes(record.receipt.content)),
                         (self.day, "模拟保密记录 R12", self.raw))
