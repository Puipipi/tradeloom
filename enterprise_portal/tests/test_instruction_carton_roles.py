"""Read back the three instruction sheets when count labels and units use different languages."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow
from . import test_trade_instruction_warnings as fixtures


class InstructionCartonRoleTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    style = fixtures.InstructionWarningTests.style
    approve = fixtures.InstructionWarningTests.approve
    download = fixtures.InstructionWarningTests.download
    warnings = fixtures.InstructionWarningTests.warnings

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="MIXED", customer="模拟",
                                               currency="CNY", due=flow.day(12))

    def test_shared_rate_must_not_match_a_different_styles_tail(self):
        self.style(qty=24, per_box=12, print_note="每箱 12 PCS/CTN")
        self.style("B", qty=32, per_box=20, print_note="整箱 20 PCS/CTN · 尾箱 12 件")
        self.approve("每箱 12 PCS/CTN")
        main, notes, review = self.download()
        self.assertIn("逐款核对", self.warnings([main, notes, review]))
        self.assertIn("每箱 12 PCS/CTN", notes["D4"].value)
        self.assertIn("整箱 20 PCS/CTN · 尾箱 12 件", notes["D5"].value)
        self.assertIn("包装待核对", review["A3"].value)
        self.assertEqual([main[k].value for k in ("M13", "M14", "N15")], [12, 20, 4])

    def test_swapped_roles_and_grouped_english_count_are_review_only(self):
        a = "整箱：１ ＰＣＳ／ＣＴＮ · 尾箱 12 rolls per carton"
        b = "尾箱 1,200 EACH"
        self.style(print_note=a)
        self.style("B", qty=1201, per_box=1200, print_note=b)
        self.approve()
        sheets = self.download()
        reasons = self.warnings(sheets)
        for text, cell in ((a, "D4"), (b, "D5")):
            self.assertIn(text, reasons)
            self.assertNotIn(text, sheets[1][cell].value)
        self.assertIn("整箱 12 件，尾箱 1 件", reasons)
        self.assertIn("整箱 1200 件，尾箱 1 件", reasons)

    def test_rate_is_not_an_actual_full_carton_when_only_a_tail_is_planned(self):
        text = "装箱率：20 PCS/CTN · 尾箱 7 rolls per box"
        self.style(qty=7, per_box=20, print_note=text)
        self.approve()
        main, notes, review = self.download()
        for sheet in (main, notes, review):
            self.assertIn("指令已核对", sheet["A1"].value)
        self.assertIn(text, notes["D4"].value)
        self.assertEqual([main[k].value for k in ("L13", "M13", "N13")], [7, 20, 1])

    def test_unknown_unit_price_and_style_code_are_not_carton_counts(self):
        text = "每箱 99 SETS/CTN · USD 200 EACH · AB200 EACH"
        self.style(print_note=text)
        self.approve()
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertIn(text, notes["D4"].value)
        self.assertNotIn("原文件数与计划不符", str(list(review.values)))

    def test_shared_mark_cannot_be_just_one_styles_tail(self):
        self.style(qty=24, per_box=12, print_note="12 EACH")
        self.style("B", qty=32, per_box=20, print_note="整箱 20 件 · 尾箱 12 件")
        self.approve("QTY: 12 EACH\n12 ROLLS/CTN\nＱＵＡＮＴＩＴＹ：１２ ＥＡＣＨ")
        main, notes, review = self.download()
        text = self.warnings([main, notes, review])
        for i, original in enumerate(("QTY: 12 EACH", "12 ROLLS/CTN", "ＱＵＡＮＴＩＴＹ：１２ ＥＡＣＨ"), 3):
            self.assertIn("包装待核对", review[f"A{i}"].value)
            self.assertIn(original, text)
        self.assertIn("逐款核对", text)
        self.assertIn("12 EACH", notes["D4"].value)
        self.assertIn("整箱 20 件 · 尾箱 12 件", notes["D5"].value)
        self.assertEqual([main[k].value for k in ("L13", "M13", "L14", "M14", "N15")], [24, 12, 32, 20, 4])

    def test_shared_explicit_tail_and_regular_carton_mark_are_distinct(self):
        self.style(qty=13, per_box=12)
        self.style("B", qty=25, per_box=12)
        self.approve("QTY: 12 EACH\n尾箱 1 EACH")
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertEqual([review[k].value for k in ("A3", "A4")], ["QTY: 12 EACH", "尾箱 1 EACH"])

    def test_shared_actual_count_when_both_styles_have_only_a_tail(self):
        self.style(qty=7, per_box=12)
        self.style("B", qty=7, per_box=20)
        self.approve("QTY: 7 EACH")
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertEqual(review["A3"].value, "QTY: 7 EACH")

    def test_explicit_carton_suffix_keeps_inconsistent_text_for_review_only(self):
        self.style(qty=24, per_box=12)
        bad = ["19件/箱", "１９\u3000卷／箱", "19\u202f个\u00a0/\u2009箱", "19 PCS/箱",
               "标注：19 pieces / 箱。", "19 ROLLS/箱", "19件/CTN", "19 rolls per carton",
               "12件/箱，19件/箱", "19 PCs/CTNS", "19 ROLLS PER CARTONS"]
        self.approve("\n".join(bad))
        sheets = self.download()
        reasons = self.warnings(sheets)
        self.assertEqual([sheets[0][k].value for k in ("L13", "M13", "N13")], [24, 12, 2])
        for i, original in enumerate(bad, 3):
            with self.subTest(original=original):
                self.assertIn("包装待核对", sheets[2][f"A{i}"].value)
                self.assertIn(original, reasons)

    def test_shared_localized_rate_must_not_use_one_styles_tail(self):
        self.style(qty=24, per_box=12, print_note="12件/箱")
        self.style("B", qty=32, per_box=20, print_note="整箱20卷/箱 · 尾箱12卷/箱")
        self.approve("12件/箱")
        main, notes, review = self.download()
        self.assertIn("逐款核对", self.warnings([main, notes, review]))
        self.assertIn("12件/箱", notes["D4"].value)
        self.assertIn("整箱20卷/箱 · 尾箱12卷/箱", notes["D5"].value)
        self.assertIn("包装待核对", review["A3"].value)

    def test_carton_suffix_preserves_qualified_tail_and_non_carton_units(self):
        self.style(qty=7, per_box=12, print_note="装箱率12件/箱 · 尾箱7卷/箱")
        safe = ["7件/箱", "７\u2009ＰＣＳ／箱", "3件/袋", "19卷/包", "19个/盒", "19 SETS/箱",
                "19 件", "19 rolls per pack", "19件/箱号", "19件/箱/托", "19件/箱A", "USD 19件/箱",
                "AB19件/箱", "1.9件/箱", "10-19件/箱", "1,20件/箱", "1000000000件/箱",
                "10–19件/箱", "12 - 19件/箱", "12 至 19件/箱", "10²件/箱", "19件/CTN/托", "19件/CTN标"]
        self.approve("\n".join(safe))
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertIn("装箱率12件/箱 · 尾箱7卷/箱", notes["D4"].value)
        self.assertEqual([review[f"A{i}"].value for i in range(3, 3 + len(safe))], safe)

    def test_localized_carton_count_boundaries_and_grouping(self):
        self.style(qty=1201, per_box=1200)
        good = ["1,200 件/箱", "001200卷/箱", "尾箱 1件/箱"]
        bad = ["0件/箱", "1,199件/箱", "1,201件/箱", "999,999,999卷/箱", "999999999件/箱"]
        self.approve("\n".join(good + bad))
        sheets = self.download()
        reasons = self.warnings(sheets)
        self.assertEqual([sheets[2][f"A{i}"].value for i in range(3, 3 + len(good))], good)
        for i, original in enumerate(bad, 3 + len(good)):
            self.assertIn("包装待核对", sheets[2][f"A{i}"].value)
            self.assertIn(original, reasons)
