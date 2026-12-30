"""Synthetic source locators only. A row reference is not a product match."""
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipExtFile, ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import Workbook
from openpyxl.drawing.image import Image
from openpyxl.drawing.spreadsheet_drawing import AbsoluteAnchor, AnchorMarker, TwoCellAnchor

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from workbench.tests.test_intake_parser import _synthetic_jpeg, _synthetic_png, _with_richdata
from . import test_trade_handoff as workflow


def sheet(*cells, instruction=False, merged=False, duplicate=False, floating=(), other=False,
          wrong_row=False, unknown_encoding=False, **options):
    book = Workbook()
    ws = book.active
    ws["B2"] = "fixture"
    if instruction:
        ws["B12"], ws["I12"], ws["M12"] = "产品编号", "参考颜色图片", "装箱率"
        ws["B13"], ws["E13"], ws["L13"], ws["M13"] = "TEST", "织带", 25, 12
    else:
        ws["D3"], ws["N3"] = "产品描述", "装箱率"
        for n in (4, 5):
            ws[f"B{n}"] = "ONE" if n == 4 or duplicate else "TWO"
            ws[f"D{n}"], ws[f"F{n}"], ws[f"N{n}"] = "织带", 10, 12
        ws["C4"] = "#VALUE!"  # A cached error by itself is not picture evidence.
    for cell in cells:
        ws[cell] = "#VALUE!"
    if merged:
        ws.merge_cells("C4:C5")
    if floating:
        target = book.create_sheet() if other else ws
        for anchor in floating if isinstance(floating, tuple) else (floating,):
            target.add_image(Image(BytesIO(_synthetic_png())), anchor)
    data = BytesIO()
    book.save(data)
    book.close()
    if cells:
        # Move the synthetic metadata slots from the intake fixture to these test rows.
        raw = _with_richdata(data.getvalue(), image_count=len(cells), **options)
        data = BytesIO()
        with ZipFile(BytesIO(raw)) as src, ZipFile(data, "w") as out:
            for name in src.namelist():
                if name.startswith("xl/media/"):
                    payload = _synthetic_png() if name.endswith(".png") else _synthetic_jpeg()
                else:
                    payload = src.read(name)
                if unknown_encoding and name == "xl/richData/rdrichvalue.xml":
                    payload = b'<?xml version="1.0" encoding="unknown-synthetic"?>' + payload
                if name == "xl/worksheets/sheet1.xml":
                    xml = ET.fromstring(payload)
                    for column, cell in zip("BCDE", cells):
                        slot = xml.find(f".//{{*}}c[@r='{column}2']").attrib.pop("vm")
                        xml.find(f".//{{*}}c[@r='{cell}']").set("vm", slot)
                    if wrong_row:
                        xml.find(".//{*}c[@r='C4']").set("r", "C5")
                    payload = ET.tostring(xml, encoding="utf-8")
                out.writestr(name, payload)
    return SimpleUploadedFile("synthetic.xlsx", data.getvalue())


class PictureNoteTests(SimpleTestCase):
    def test_multiple_cells_stay_with_source_row_even_for_duplicate_codes(self):
        first, second = preview(sheet("C4", "G4", "C5", duplicate=True), "design")
        self.assertIn("单元格图片引用 2 处（C4、G4）", first["context"])
        self.assertIn("单元格图片引用 1 处（C5）", second["context"])
        self.assertNotIn("C5", first["context"])
        self.assertNotIn("item", first["values"])
        self.assertNotIn("item", second["values"])

    def test_no_picture_or_different_sheet_does_not_assign_an_image(self):
        rows = preview(sheet(), "cost")
        self.assertNotIn("图片", str(rows))
        self.assertEqual(preview(sheet(floating="C4", other=True), "cost"), rows)

    def test_count_references_not_unique_files_or_products(self):
        first, second = preview(sheet("C4", "G4", media_by_slot=[0, 0]), "design")
        self.assertIn("单元格图片引用 2 处（C4、G4）", first["context"])
        self.assertNotIn("图片", second["context"])
        first, second = preview(sheet(floating=("C4", "G4")), "cost")
        self.assertIn("浮动图片起点 2 处（C4、G4）", first["context"])
        self.assertNotIn("图片", second["context"])

    def test_malformed_or_excess_references_keep_text_and_request_manual_check(self):
        expected = preview(sheet(), "design")
        for upload in (sheet("C4", wrong_row=True), sheet("C4", unknown_encoding=True),
                       sheet(floating=("C4",) * 101)):
            with self.subTest(size=upload.size):
                rows = preview(upload, "design")
                self.assertIn("无法完整核对图片位置", rows[0].get("picture_check", ""))
                self.assertEqual([row["values"] for row in rows], [row["values"] for row in expected])
                self.assertNotIn("图片", "".join(row["context"] for row in rows))

    def test_floating_start_and_cross_row_merge_are_not_single_product_evidence(self):
        anchor = TwoCellAnchor(_from=AnchorMarker(col=2, row=3), to=AnchorMarker(col=3, row=5))
        first, second = preview(sheet(floating=anchor), "design")
        self.assertIn("浮动图片起点 1 处（C4）", first["context"])
        self.assertIn("归属待核对", first["context"])
        self.assertNotIn("单元格图片引用", str((first, second)))
        for row in preview(sheet("C4", merged=True), "cost"):
            self.assertIn("跨行合并图片引用 1 处（C4）", row["context"])
            self.assertIn("归属待核对", row["context"])
            self.assertNotIn("单元格图片引用", row["context"])

    def test_unplaced_picture_never_uses_the_nearest_product(self):
        rows = preview(sheet(floating=AbsoluteAnchor()), "design")
        self.assertIn("无法定位到明细行", rows[0].get("picture_check", ""))
        for row in rows:
            self.assertNotIn("图片", row["context"])

    def test_broken_external_and_ambiguous_targets_are_not_counted(self):
        for option in ("external_target", "broken_target", "duplicate_relationship_id"):
            with self.subTest(option):
                options = {"media_by_slot": [0, 0]} if option == "external_target" else {}
                first, second = preview(sheet("C4", "G4", **{option: True}, **options), "cost")
                self.assertIn("单元格图片引用 1 处（G4）", first["context"])
                self.assertIn("无法确认图片（C4）", first["context"])
                self.assertNotIn("图片", second["context"])
                self.assertNotIn("media/", str(first))

    def test_instruction_reference_keeps_existing_colour_and_packing_checks(self):
        row, = preview(sheet("I13", instruction=True), "design")
        self.assertIn("单元格图片引用 1 处（I13）", row["context"])
        self.assertIn("缺中文颜色", row["context"])
        self.assertIn("尾箱 1 件", row["context"])
        self.assertEqual(row["values"], preview(sheet(instruction=True), "design")[0]["values"])
        self.assertEqual(preview(sheet("I13", instruction=True), "pack"), preview(sheet(instruction=True), "pack"))

    def test_image_payload_is_never_copied_or_extracted(self):
        upload = sheet("C4")
        read = ZipExtFile.read
        requests = []

        def track(part, size=-1):
            if part.name.startswith("xl/media/"):
                requests.append(size)
            return read(part, size)

        with patch.object(ZipExtFile, "read", track), patch.object(ZipFile, "extract") as extract, \
                patch.object(ZipFile, "extractall") as extractall:
            rows = preview(upload, "design")
        self.assertIn(requests, ([], [16]))  # At most the intake reader's signature check.
        extract.assert_not_called()
        extractall.assert_not_called()
        self.assertIn("单元格图片引用 1 处（C4）", rows[0]["context"])


class PicturePreviewFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def test_owner_preview_and_prefill_do_not_attach_or_save(self):
        client, csrf = self.verified_client()
        order = TradeOrder.objects.create(owner=self.owner, number="PIC", customer="模拟",
                                          currency="USD", due=workflow.day(5))
        revision = order.revision
        for tab in ("design", "cost"):
            with self.subTest(tab):
                url = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab={tab}"
                response = client.post(url, dict(action="preview", csrfmiddlewaretoken=csrf, sheet=sheet("C4")))
                self.assertContains(response, "单元格图片引用 1 处（C4）", count=1)
                self.assertContains(response, "请打开原表核对图片与款号，未带入图片")
                self.assertNotContains(response, "rich0.png")
                self.assertNotContains(response, 'name="picture')
                first, second = response.context["preview"]
                self.assertNotIn("图片", second["context"])
                self.assertEqual(first["values"], preview(sheet(), tab)[0]["values"])
                prefill = client.post(url, dict(action="prefill", csrfmiddlewaretoken=csrf, **first["values"]))
                self.assertEqual(prefill.status_code, 200)
                self.assertEqual(prefill.context["form"].initial["item"], "ONE")
                self.assertNotContains(prefill, "单元格图片引用")
        unplaced = client.post(url, dict(action="preview", csrfmiddlewaretoken=csrf,
                                         sheet=sheet(floating=AbsoluteAnchor())))
        self.assertContains(unplaced, "无法定位到明细行", count=1)
        order.refresh_from_db()
        self.assertEqual(order.revision, revision)
        self.assertFalse(order.steps.exists())
