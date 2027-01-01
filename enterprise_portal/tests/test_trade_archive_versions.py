import json
from io import BytesIO
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow


class ClaimArchiveTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    title = "批号－红带Ａ-01"
    filename = "出货复核－样品🌸.PNG"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = self.create_order(self.owner, "A01")
        self.url = self.documents(self.order)

    def create_order(self, owner, number):
        return TradeOrder.objects.create(owner=owner, number=number, customer="模拟",
                                         currency="USD", due=workflow.day(4))

    def documents(self, order):
        return reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=documents"

    def file(self, order, color, reference=None):
        stream = BytesIO()
        Image.new("RGB", (8, 8), color).save(stream, "PNG")
        payload = stream.getvalue()
        client, csrf = self.verified_client(order.owner)
        response = client.post(self.documents(order), dict(
            csrfmiddlewaretoken=csrf, action="file_original", category="客诉与追偿",
            reference=reference or self.title, revision=order.revision, confirm_file="on",
            attachment=SimpleUploadedFile(self.filename, payload)))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        return order.steps.last(), payload

    def archive(self, include=True):
        response = self.client.post(self.url, dict(csrfmiddlewaretoken=self.csrf, action="evidence",
                                    revision=self.order.revision, originals="on" if include else ""))
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("no-store", response["Cache-Control"])
        return ZipFile(BytesIO(b"".join(response.streaming_content)))

    def missing_edition(self):
        return self.order.steps.create(actor=self.owner, kind="attachment",
            details=dict(category="客诉与追偿", reference=self.title, edition=2, filename=self.filename))

    def test_claim_archive_missing_edition_named_even_with_sibling_on_file(self):
        first, payload = self.file(self.order, "red")
        missing = self.missing_edition()
        for include in (True, False):
            with self.archive(include) as archive:
                index = archive.read("01-先看这里.txt").decode("utf-8-sig")
                self.assertIn(f"#{missing.pk}　客诉与追偿　{self.title}　第 2 版　原件缺失", index)
                self.assertNotIn(f"其他原件/记录-{missing.pk}.png", archive.namelist())
                name = f"其他原件/记录-{first.pk}.png"
                self.assertEqual(name in archive.namelist(), include)
                if include:
                    self.assertEqual(archive.read(name), payload)
        self.assertEqual(self.client.get(self.url + f"&original={missing.pk}").status_code, 404)

    def test_claim_archive_empty_edition_keeps_history_but_is_not_an_original(self):
        from enterprise_portal.models import OrderAttachment
        first, payload = self.file(self.order, "red")
        empty = self.missing_edition()
        OrderAttachment.objects.create(step=empty, content=b"")
        for include in (True, False):
            with self.subTest(include=include), self.archive(include) as archive:
                index = archive.read("01-先看这里.txt").decode("utf-8-sig")
                self.assertIn(f"#{empty.pk}　客诉与追偿　{self.title}　第 2 版　原件缺失", index)
                self.assertNotIn(f"其他原件/记录-{empty.pk}.png", archive.namelist())
                history = archive.read("03-原始记录.jsonl").splitlines()
                self.assertEqual([json.loads(line)["number"] for line in history], [first.pk, empty.pk])
                name = f"其他原件/记录-{first.pk}.png"
                self.assertEqual(name in archive.namelist(), include)
                if include:
                    self.assertEqual(archive.read(name), payload)
        self.assertEqual(self.client.get(self.url + f"&original={empty.pk}").status_code, 404)

    def test_claim_archive_next_upload_keeps_the_missing_version_number(self):
        self.file(self.order, "red")
        missing = self.missing_edition()
        latest, payload = self.file(self.order, "blue")
        self.assertEqual(latest.details["edition"], 3)
        self.assertFalse(hasattr(missing, "original"))
        with self.archive() as archive:
            self.assertEqual(archive.read(f"其他原件/记录-{latest.pk}.png"), payload)
            self.assertIn("第 2 版　原件缺失", archive.read("01-先看这里.txt").decode("utf-8-sig"))

    def test_claim_archive_unicode_similar_references_exact_revisions_and_scope(self):
        rows = [self.file(self.order, "red"), self.file(self.order, "blue"),
                self.file(self.order, "yellow", self.title + "0")]
        siblings = [self.file(self.create_order(self.owner, "A010"), "black"),
                    self.file(self.create_order(self.other_owner, "A01"), "white")]
        self.assertEqual([row.details["edition"] for row, _ in rows], [1, 2, 1])
        stale = self.client.post(self.url, dict(csrfmiddlewaretoken=self.csrf, action="evidence",
                                 revision=1, originals="on"))
        self.assertContains(stale, "刷新后重新导出")
        with self.archive() as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(len(archive.namelist()), 6)
            index = archive.read("01-先看这里.txt").decode("utf-8-sig")
            self.assertEqual(index.count(self.filename), 3)
            raw = [json.loads(line) for line in archive.read("03-原始记录.jsonl").splitlines()]
            self.assertEqual([r["number"] for r in raw], [row.pk for row, _ in rows])
            self.assertEqual([r["details"] for r in raw], [row.details for row, _ in rows])
            for row, expected in rows:
                self.assertEqual(archive.read(f"其他原件/记录-{row.pk}.png"), expected)
            for row, _ in siblings:
                self.assertNotIn(f"其他原件/记录-{row.pk}.png", archive.namelist())
                self.assertEqual(self.client.get(self.url + f"&original={row.pk}").status_code, 404)
