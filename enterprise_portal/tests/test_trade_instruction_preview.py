"""Synthetic production worksheets. Preview must never post silent partial instructions."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook

from enterprise_portal.trade_forms import SECTIONS
from enterprise_portal.trade_sheets import preview


def workbook(changes, *, cache=None):
    book = Workbook()
    sheet = book.active
    sheet["B12"], sheet["D12"], sheet["M12"] = "产品编号", "Customer Part", "装箱率"
    for n in (13, 14, 15):
        sheet[f"B{n}"], sheet[f"C{n}"] = f"STYLE-{n}", "Plain"
        sheet[f"L{n}"], sheet[f"M{n}"] = 24, 6
    for cell, value in changes.items():
        sheet[cell] = value
    data = BytesIO()
    book.save(data)
    book.close()
    if cache:
        # Simulate a saved spreadsheet result without invoking a calculation engine.
        out = BytesIO()
        with ZipFile(data) as src, ZipFile(out, "w") as dest:
            for name in src.namelist():
                blob = src.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    root = ET.fromstring(blob)
                    for address, value in cache.items():
                        c = root.find(f".//{{*}}c[@r='{address}']")
                        c.find("{*}v").text = value
                    blob = ET.tostring(root)
                dest.writestr(name, blob)
        data = out
    return SimpleUploadedFile("sim.xlsx", data.getvalue())


class InstructionPreviewTests(SimpleTestCase):
    def test_mixed_invalid_rows_keep_coordinates_and_neighbors(self):
        for tab in ("design", "pack"):
            for addr, value in (("M14", None), ("L14", 3.5), ("L14", "24.0"), ("M14", "TBC"),
                                ("M14", "#DIV/0!"), ("L14", -1), ("M14", 0), ("L14", 100000000)):
                with self.subTest(tab=tab, cell=addr, value=value):
                    rows = preview(workbook({addr: value}), tab)
                    self.assertEqual([r["number"] for r in rows], [13, 15])
                    self.assertIn("第 14 行", rows[0]["context"])
                    self.assertIn(addr, rows[0]["context"])
                    self.assertNotIn("STYLE-14", str([r["values"] for r in rows]))
                    self.assertNotIn(addr, str([r["values"] for r in rows]))

    def test_no_usable_rows_reports_each_affected_coordinate(self):
        for tab in ("design", "pack"):
            with self.assertRaises(ValidationError) as error:
                preview(workbook({"M13": None, "L14": None, "M14": None, "L15": "?"}), tab)
            for cell in ("M13", "L14", "M14", "L15"):
                self.assertIn(cell, str(error.exception))

    def test_formula_without_cache_and_explicit_cache(self):
        for tab in ("design", "pack"):
            missing = preview(workbook({"L14": "=4*6"}), tab)
            self.assertEqual([r["number"] for r in missing], [13, 15])
            self.assertIn("L14", missing[0]["context"])
            present = preview(workbook({"L14": "=4*6"}, cache={"L14": "30"}), tab)
            self.assertEqual([r["number"] for r in present], [13, 14, 15])
            self.assertNotIn("=4*6", str(present))
            if tab == "design":
                self.assertEqual(present[1]["values"]["qty"], "30")

    def test_leading_invalid_row_and_customer_part_fallback(self):
        rows = preview(workbook({"B13": None, "D13": "ALT", "L13": None,
                                 "B14": None, "D14": "VALID"}), "design")
        self.assertEqual([r["number"] for r in rows], [14, 15])
        self.assertIn("L13", rows[0]["context"])
        self.assertEqual(rows[0]["values"]["item"], "VALID")

    def test_notes_totals_and_blank_rows_never_become_details(self):
        extras = {"A17": "合计", "L17": 72, "B18": "正唛：长边", "J18": "侧唛：短边",
                  "B19": "QUANTITY: 6 EACH", "B20": "备注：", "B21": "确认包装",
                  "B22": "Total", "L22": 72, "M22": 6, "L23": 1, "M23": 1}
        for tab in ("design", "pack"):
            rows = preview(workbook(extras), tab)
            self.assertEqual([r["number"] for r in rows], [13, 14, 15])
            self.assertNotIn("未带入", rows[0]["context"])
            self.assertIn("确认包装", rows[0]["packing_notes"])

    def test_full_design_text_and_correct_form_limit(self):
        field = SECTIONS["design"][1]["request"]
        for n in (180, 181, 1200):
            text = "甲" * (n - 8) + "\nNEW <&>"
            self.assertEqual(len(text), n)
            self.assertEqual(field.clean(text), text)
            row = preview(workbook({"C14": text}), "design")[1]
            self.assertEqual(row["values"]["request"], text)
            self.assertIn((field.label, text), row["display"])

    def test_oversized_text_never_offers_a_clipped_request(self):
        text = "A" * 1200 + "Z"
        rows = preview(workbook({"C14": text}), "design")
        self.assertEqual([r["number"] for r in rows], [13, 15])
        self.assertIn("C14", rows[0]["context"])
        self.assertIn("1200", rows[0]["context"])
        self.assertNotIn("A" * 180, str(rows))
        packs = preview(workbook({"C14": text}), "pack")
        self.assertEqual([r["number"] for r in packs], [13, 14, 15])
        self.assertNotIn("request", packs[1]["values"])

    def test_extra_rows_outside_first_sheet_scope_are_not_imported(self):
        change = {"B512": "LAST", "L512": 42, "M512": 6,
                  "B513": "OUTSIDE", "L513": 24, "M513": 6}
        rows = preview(workbook(change), "design")
        self.assertEqual([r["number"] for r in rows], [13, 14, 15, 512])
        self.assertNotIn("OUTSIDE", str(rows))

    def test_empty_formula_caches_do_not_cross_rows(self):
        for tab in ("design", "pack"):
            rows = preview(workbook({"L14": "=4*6", "M14": "=3*2"}), tab)
            self.assertEqual([r["number"] for r in rows], [13, 15])
            self.assertIn("L14", rows[0]["context"])
            self.assertIn("M14", rows[0]["context"])
            self.assertEqual(rows[1]["values"]["item"], "STYLE-15")
        # An uncached text formula must not be passed on as a customer instruction.
        rows = preview(workbook({"C14": '="Unknown"'}), "design")
        self.assertNotIn("request", rows[1]["values"])
        self.assertNotIn("Unknown", str(rows))

    def test_planned_boxes_still_rejected(self):
        with self.assertRaisesMessage(ValidationError, "计划箱号"):
            preview(workbook({"F12": "计划首箱"}), "pack")
