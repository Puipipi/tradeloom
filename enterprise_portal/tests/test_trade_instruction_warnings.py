"""Read back generated instructions, including review-only text kept off the shop-floor line."""
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook
from PIL import Image

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class InstructionWarningTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Warnings", customer="模拟",
                                               currency="CNY", due=flow.day(12))

    def style(self, code="A", qty=13, per_box=12, **notes):
        design = self.step("design", item=code, name="带", request="Test", spec="卷带", color="蓝",
                           qty=qty, per_box=per_box, sample="REF", **notes)
        self.step("material", item=code, material="M"+code, category="标准件", spare=0, vendor="测试",
                  name="原料", purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样",
                  unit="码", usage=5, unit_price=2)
        return design

    def approve(self, remarks="", sample="REF"):
        self.step("review", decision="核对通过", sample=sample, note="模拟", remarks=remarks, start_box=11)
        self.assertTrue(state(self.order)["approved"])

    def download(self, image=None):
        before = list(self.order.steps.values_list("pk", "details"))
        data = dict(action="instruction_book", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        if image:
            raw = BytesIO()
            Image.new("RGB", (8, 8), "blue").save(raw, "PNG")
            data[f"swatch_{image.pk}"] = SimpleUploadedFile("color.png", raw.getvalue())
        response = self.client.post(self.step_url("review"), data)
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, data["revision"])
        self.assertEqual(list(self.order.steps.values_list("pk", "details")), before)
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        return book.worksheets

    def warnings(self, sheets):
        for sheet in sheets:
            self.assertIn("包装待核对", sheet["A1"].value)
            self.assertIn("请勿投产或印刷", sheet["A1"].value)
            self.assertNotIn("指令已核对", sheet["A1"].value)
            self.assertTrue(sheet.print_title_rows)
        return "\n".join(str(cell.value) for cell in sheets[2]["A"] if cell.value is not None)

    def test_approved_conflict_and_missing_picture_preserve_notes_only_for_review(self):
        self.style(print_note="QTY: 200 EACH")
        self.approve("包装如图所示")
        self.step("pack", item="A", first=11, length=20, width=20, height=20, net=2, gross=3,
                  tail_net=1, tail_gross=2, marks="已核对", confirmed_marks="on")
        main, notes, review = self.download()
        self.assertEqual([main[k].value for k in ("F13", "G13", "L13", "M13", "N13", "W14")],
                         [11, 12, 13, 12, 2, 5])
        self.assertIn("11–12", notes["D4"].value)
        self.assertNotIn("200 EACH", notes["D4"].value)
        reason = self.warnings([main, notes, review])
        for text in ("QTY: 200 EACH", "整箱 12 件", "尾箱 1 件", "包装如图所示", "未附经核实的包装图", "原文仅供核对"):
            self.assertIn(text, reason)
        self.assertTrue(state(self.order)["approved"])

    def test_picture_reference_alone_is_not_resolved_by_an_export_only_colour_swatch(self):
        row = self.style(paper="Pack as shown")
        self.approve()
        for upload in (None, row):
            sheets = self.download(upload)
            self.assertEqual(len(sheets[0]._images), int(bool(upload)))
            reason = self.warnings(sheets)
            self.assertIn("未附经核实的包装图", reason)
            self.assertIn("Pack as shown", reason)
            self.assertNotIn("Pack as shown", sheets[1]["C4"].value)

    def test_matching_full_and_tail_quantities_and_unrelated_numbers_keep_the_approved_layout(self):
        self.style(print_note="QTY: 12 EACH · 尾箱 1 EACH")
        self.style("B", qty=7, per_box=20, print_note="尾箱 7 EACH")
        self.approve("型号 AB200 EACH\nUSD 2.00 EACH\nUSD 200 EACH")
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertIn("尾箱 1 EACH", notes["D4"].value)
        self.assertIn("尾箱 7 EACH", notes["D5"].value)
        self.assertEqual([main[k].value for k in ("F13", "G13", "F14", "G14", "N15")], [11, 12, 13, 13, 3])
        self.assertEqual(review["A4"].value, "USD 2.00 EACH")
        self.assertEqual(review["A5"].value, "USD 200 EACH")

    def test_valid_numbers_in_the_wrong_full_and_tail_roles_still_need_review(self):
        self.style(print_note="整箱 1 件 · 尾箱 12 件")
        self.approve()
        reason = self.warnings(self.download())
        self.assertIn("整箱 12 件，尾箱 1 件", reason)
        self.assertIn("整箱 1 件 · 尾箱 12 件", reason)

    def test_picture_reference_in_confirmation_text_does_not_imply_an_attachment(self):
        self.style()
        self.approve(sample="包装见附图")
        sheets = self.download()
        self.assertNotIn("包装见附图", sheets[0]["A4"].value)
        self.assertIn("包装见附图", self.warnings(sheets))

    def test_fullwidth_mark_conflict_uses_current_style_and_does_not_change_other_style(self):
        self.style(print_note="ＱＴＹ：２００ ＥＡＣＨ")
        self.style("B", qty=400, per_box=200, print_note="200 EACH")
        self.approve()
        sheets = self.download()
        self.assertIn("ＱＴＹ：２００ ＥＡＣＨ", self.warnings(sheets))
        self.assertIn("200 EACH", sheets[1]["D5"].value)

    def test_unqualified_shared_mark_is_not_accepted_for_a_different_carton_size(self):
        self.style(qty=24, print_note="12 EACH")
        self.style("B", qty=24, per_box=8, print_note="8 EACH")
        self.approve("QUANTITY: 12 EACH")
        sheets = self.download()
        self.assertIn("12 EACH", sheets[1]["D4"].value)
        self.assertIn("8 EACH", sheets[1]["D5"].value)
        self.assertIn("逐款核对", self.warnings(sheets))

    def test_draft_detects_bare_fixed_count_and_keeps_long_original_as_text(self):
        note = "=TEST " + "B"*90 + " 200 EACH"
        self.style(print_note=note)
        sheets = self.download()
        self.assertIn("尚未核对通过", sheets[0]["A1"].value)
        self.assertIn("请勿投产", sheets[0]["A1"].value)
        self.assertIn(note, self.warnings(sheets))
        self.assertTrue(all(cell.data_type != "f" for cell in sheets[2]["A"]))
        self.assertFalse(state(self.order)["approved"])

    def test_revised_product_name_cannot_authorize_a_conflicting_carton_count(self):
        self.style("A", qty=38, per_box=19)
        name = "Synthetic A · 25mm · 5码/卷 · 装箱率19件/箱"
        self.step("design", item="A", name=name, request="Current", spec="卷带", color="蓝",
                  qty=41, per_box=20, sample="REF")
        self.style("B", qty=38, per_box=19)
        self.approve()
        self.step("pack", item="A", first=11, length=40, width=30, height=20, net=3, gross=4,
                  tail_net=1, tail_gross=2, marks="Test", confirmed_marks="on")
        main, notes, review = self.download()
        self.assertEqual([main[c].value for c in ("B13", "L13", "M13", "N13", "L14", "M14", "N14")],
                         ["A", 41, 20, 3, 38, 19, 2])
        self.assertIn("11–13", notes["D4"].value)
        self.assertEqual(main["E14"].value, "带")
        self.assertIn("包装待核对", main["E13"].value)
        text = self.warnings([main, notes, review])
        self.assertIn("中文品名描述 · A", text)
        self.assertIn("整箱 20 件", text)
        self.assertIn("尾箱 1 件", text)
        self.assertEqual(text.count(name), 1)
        self.assertTrue(state(self.order)["approved"])
        self.assertEqual(state(self.order)["items"]["A"].details["name"], name)

    def test_product_name_checks_explicit_roles_and_preserves_original_as_text(self):
        names = ("=Test · １９\u3000件／箱", "Test 19 PCS/CTN", "Synthetic · 尾箱12卷/箱",
                 "Test 19 rolls per carton", "Test 每箱装19件")
        for n, name in enumerate(names):
            code = str(n)
            self.style(code)
            self.step("design", item=code, name=name, request="Current", spec="Test", color="蓝",
                      qty=13, per_box=12, sample="REF")
        self.approve()
        main, notes, review = self.download()
        text = self.warnings([main, notes, review])
        for n, name in enumerate(names):
            self.assertIn("包装待核对", main[f"E{13+n}"].value)
            self.assertEqual(text.count(name), 1)
        self.assertEqual(next(c for c in review["A"] if c.value == names[0]).data_type, "s")

    def test_product_name_does_not_infer_carton_counts_from_other_units_or_photos(self):
        names = ("Ribbon · 装箱率12件/箱 · 尾箱1件/箱", "版型如图 · 19件/袋", "Label 19 EACH",
                 "A19件/箱 · 19卷/包", "19码/卷 · 25mm", "USD 19 PCS/CTN", "Test 12 PCS/BOX",
                 "10² PCS/CTN", "10 - 19 PCS/CTN", "10 至 19 ROLLS PER BOX", "19 PCS/CTN/托", "19 PCS/CTN标")
        for n, name in enumerate(names):
            code = str(n)
            self.style(code)
            self.step("design", item=code, name=name, request="Current", spec="Test", color="蓝",
                      qty=13, per_box=12, sample="REF")
        self.approve()
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertEqual([main[f"E{13+n}"].value for n in range(len(names))], list(names))
