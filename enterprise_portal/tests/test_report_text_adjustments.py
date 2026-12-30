from datetime import date
from types import SimpleNamespace
from unittest import TestCase

from enterprise_portal.trade_report_text import preview_lines, preview_text


class ReportAdjustmentTests(TestCase):
    today = date(2026, 3, 1)
    line = "今天，Ａ款，卷带，甲班，３．１２５人时，合格20件，不良0件，投入20.375码，报废0.125码"

    def setUp(self):
        self.snapshot = {
            "plans": {"1": SimpleNamespace(details=dict(item="A", process="卷带", station="一机"))},
            "materials": {"M": SimpleNamespace(details=dict(item="A", unit="码"))},
        }

    def test_uncertain_identity_or_annotated_numbers_cannot_become_a_report(self):
        for original, replacement in (
            ("甲班", "早晚两班"), ("甲班", "甲乙两班"), ("甲班", "报工人小林（早晚两班）"),
            ("甲班", "早晚班"), ("甲班", "早中晚三班"), ("甲班", "报工人张三改李四"),
            ("甲班", "报工人小周更正小张"), ("甲班", "报工人小周扣2件"), ("甲班", "报工人小周－２件"),
            ("20件", "20²件"), ("３．１２５人时", "３．１²人时"), ("20.375码", "20.375①码"),
            ("20件", "20件扣2件"), ("20件", "20-2件"), ("３．１２５人时", "3人×1.5小时"),
        ):
            with self.subTest(replacement=replacement):
                text = self.line.replace(original, replacement)
                fields, notes = preview_text(text, self.snapshot, self.today)
                self.assertTrue(notes)
                self.assertFalse(any(fields.get(k) for k in ("plan", "operator", "good", "hours", "used")))
                rows, _ = preview_lines(text, self.snapshot, self.today)
                self.assertTrue(rows[0]["notes"])

    def test_explicit_follow_up_holds_the_referenced_line_without_calculating_a_replacement(self):
        other = self.line.replace("甲班", "乙班").replace("今天", "昨天")
        for note in ("更正：上一行合格改为18件", "上条扣减2件", "第３行：工时减０．５人时", "第三行作废", "上一行－２件"):
            with self.subTest(note=note):
                text = "\r\n".join((other, "", self.line, note))
                rows, warnings = preview_lines(text, self.snapshot, self.today)
                self.assertFalse(warnings)
                self.assertEqual([r["number"] for r in rows], [1, 3, 4])
                self.assertFalse(rows[0]["notes"])
                self.assertEqual(rows[0]["fields"]["operator"], "乙班")
                self.assertEqual(rows[1]["source"], self.line)
                self.assertTrue(rows[1]["notes"])
                self.assertFalse(rows[1]["fields"].get("good"))
                self.assertTrue(rows[2]["notes"])

    def test_clear_shift_and_decimal_hours_survive_an_unrelated_incomplete_line(self):
        for team, expected in (("三班", "三班"), ("班组：A-02", "A-02"), ("报工人小林（夜班）", "小林(夜班)"),
                               ("报工人李改梅", "李改梅")):
            text = self.line.replace("甲班", team).replace("３．", "总人时：３．").replace("20件", "２０件")
            rows, _ = preview_lines(text + "\n昨天，乙班，合格20件扣2件", self.snapshot, self.today)
            self.assertFalse(rows[0]["notes"])
            self.assertEqual(rows[0]["fields"], dict(plan="1", day=self.today, operator=expected,
                                                   hours="3.125", good="20", bad="0", used="20.375", waste="0.125"))
            self.assertTrue(rows[1]["notes"])
