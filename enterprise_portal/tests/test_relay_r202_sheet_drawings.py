"""Floating pictures are worksheet-local hints. A stale drawing must never supply one."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook
from openpyxl.drawing.image import Image
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.utils.units import pixels_to_EMU

from enterprise_portal.trade_sheets import preview
from workbench.intake.ooxml_richdata import DOC_REL_NS, SHEET_NS
from workbench.intake.parser import parse_workbook
from workbench.tests.test_intake_parser import _synthetic_png


def price_book(case="normal"):
    book = Workbook()
    prices, other = book.active, book.create_sheet("Other")
    prices.title = "Prices"
    book.active = 1  # Intake uses the first worksheet even when another tab was last active.
    for sheet in (prices, other):
        sheet["D3"], sheet["N3"] = "产品描述", "装箱率"
        for n in (4, 5, 7, 8):
            sheet[f"B{n}"], sheet[f"D{n}"] = f"R-{n}", "织带"
            sheet[f"F{n}"], sheet[f"N{n}"] = 2.5 + n, 12
            sheet.row_dimensions[n].height = 60
    prices.merge_cells("C4:C5")
    prices.row_dimensions[6].height = 15
    for sheet, anchor in (
        (prices, "A1"),  # Header logo
        (prices, TwoCellAnchor(_from=AnchorMarker(col=2, row=3), to=AnchorMarker(col=3, row=5))),
        (prices, TwoCellAnchor(_from=AnchorMarker(col=2, row=5, rowOff=pixels_to_EMU(19)),
                               to=AnchorMarker(col=3, row=6, rowOff=pixels_to_EMU(15)))),
        (prices, "C8"), (other, "C5"), (other, "G7"),
    ):
        picture = Image(BytesIO(_synthetic_png()))
        picture.width, picture.height = (96, 18) if anchor == "A1" else (48, 48)
        sheet.add_image(picture, anchor)
    data = BytesIO()
    book.save(data)
    book.close()
    if case == "normal":
        return data.getvalue()
    target = BytesIO()
    with ZipFile(data) as source, ZipFile(target, "w") as out:
        for name in source.namelist():
            part = source.read(name)
            if name == "xl/worksheets/_rels/sheet1.xml.rels" and case == "stale":
                rels = ET.fromstring(part)
                extra = ET.fromstring(source.read("xl/worksheets/_rels/sheet2.xml.rels"))[0]
                extra.set("Id", "rIdOld")
                rels.insert(0, extra)
                part = ET.tostring(rels)
            if name == "xl/worksheets/_rels/sheet1.xml.rels" and case in ("type", "external", "shared-id"):
                rels = ET.fromstring(part)
                if case == "type":
                    rels[0].set("Type", "urn:synthetic/drawing")
                elif case == "external":
                    rels[0].set("TargetMode", "External")
                else:
                    rels.append(ET.fromstring(ET.tostring(rels[0])))
                part = ET.tostring(rels)
            if name == "xl/worksheets/sheet1.xml" and case in ("missing", "detached", "duplicate"):
                root = ET.fromstring(part)
                link = root.find(f"{{{SHEET_NS}}}drawing")
                if case == "missing":
                    link.set(f"{{{DOC_REL_NS}}}id", "rIdMissing")
                elif case == "detached":
                    root.remove(link)
                else:
                    root.append(ET.fromstring(ET.tostring(link)))
                part = ET.tostring(root)
            out.writestr(name, part)
    return target.getvalue()


def prices(data):
    return preview(SimpleUploadedFile("synthetic.xlsx", data), "cost")


class PriceDrawingTests(SimpleTestCase):
    def test_header_merged_and_gap_anchors_are_only_review_hints_at_their_start(self):
        data = price_book()
        rows = prices(data)
        self.assertEqual([r["number"] for r in rows], [4, 5, 7, 8])
        for r in (rows[0], rows[3]):
            self.assertIn(f"浮动图片起点 1 处（C{r['number']}）", r["context"])
            self.assertIn("归属待核对", r["context"])
            self.assertIn("未带入图片", r["context"])
        for r in rows[1:3]:
            self.assertNotIn("图片", r["context"])
        self.assertNotIn("A1", str(rows))
        self.assertNotIn("C6", str(rows))
        self.assertNotIn("media/", str(rows))

    def test_unused_relationship_to_other_sheet_cannot_supply_price_row_pictures(self):
        data = price_book("stale")
        self.assertEqual(prices(data), prices(price_book()))
        evidence = parse_workbook(BytesIO(data))
        self.assertEqual(len(evidence.sheets), 2)
        for sheet, coords in zip(evidence.sheets, (["A1", "C4", "C6", "C8"], ["C5", "G7"])):
            self.assertCountEqual([r["coordinate"] for r in evidence.images if r["sheet_part"] == sheet.source_part], coords)

    def test_missing_detached_or_ambiguous_drawing_never_falls_back_to_an_available_part(self):
        expected = [row["values"] for row in prices(price_book())]
        for case in ("missing", "detached", "duplicate", "type", "external", "shared-id"):
            with self.subTest(case=case):
                rows = prices(price_book(case))
                self.assertEqual([row["values"] for row in rows], expected)
                self.assertFalse(any("浮动图片起点" in row["context"] for row in rows))
                self.assertIn("无法定位到明细行", rows[0].get("picture_check", ""))
