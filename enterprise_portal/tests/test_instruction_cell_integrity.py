"""Production worksheet suggestions must not manufacture a valid prefix of a longer field."""
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from enterprise_portal.trade_sheets import preview
from .test_trade_instruction_preview import workbook


class InstructionCellIntegrityTests(SimpleTestCase):
    def test_oversized_identifiers_and_descriptions_never_become_shorter_suggestions(self):
        for cell, limit in (("B14", 120), ("D14", 180), ("E14", 180), ("H14", 180), ("J14", 180), ("K14", 180)):
            with self.subTest(cell=cell):
                rows = preview(workbook({cell: "X" * limit + "9"}), "design")
                self.assertEqual([r["number"] for r in rows], [13, 15])
                self.assertIn(cell, rows[0]["context"])
                self.assertIn(str(limit), rows[0]["context"])
        source = {"B13": "", "D13": "Y" * 121, "B14": "Y" * 121, "B15": "Y" * 121}
        with self.assertRaisesMessage(ValidationError, "D13"):
            preview(workbook(source), "design")

    def test_colour_translation_is_checked_after_joining_both_cells(self):
        rows = preview(workbook({"I12": "中文色名", "H14": "W" * 177, "I14": "白色"}), "design")
        self.assertEqual([r["number"] for r in rows], [13, 15])
        self.assertIn("H14", rows[0]["context"])
        self.assertIn("I14", rows[0]["context"])

    def test_barcode_normalization_uses_the_whole_source_cell(self):
        code = "4006381333931"
        rows = preview(workbook({"J13": code + " " * 167 + "9", "K14": "0" + " " * 180 + "036000291452",
                                 "D15": "D" * 180, "E15": "E" * 180, "B15": "Z" * 120}), "design")
        self.assertEqual(rows[0]["values"]["code"], code + "9")
        self.assertIn("请填写 13 位数字", rows[0]["context"])
        self.assertEqual(rows[1]["values"]["carton_code"], "0036000291452")
        for key, letter, count in (("customer_part", "D", 180), ("name", "E", 180), ("item", "Z", 120)):
            self.assertEqual(rows[2]["values"][key], letter * count)
