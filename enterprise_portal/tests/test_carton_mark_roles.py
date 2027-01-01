"""Reconcile explicit full/tail mark text with the actual shipment, without changing either."""
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from . import test_trade_instruction_warnings as fixtures


class CartonMarkRoleTests(EmailVerifiedTestCase):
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
        self.order = TradeOrder.objects.create(owner=self.owner, number="MarkRoles", customer="模拟",
                                               currency="CNY", due=flow.day(12))

    def test_swapped_mark_roles_contradict_the_confirmed_front_and_side_proofs(self):
        mark = "正唛 · 满箱 11–12 QUANTITY: 1 EACH · 尾箱 13 QTY.: 12 EACH"
        self.style(qty=25, print_note=mark, width="原样", width_mm="25.5", fabric="雪纱",
                   length="10 yd/roll", options="长说明" * 35)
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        self.approve("总箱数：４ 箱")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="MA", movement=movement, day=flow.day(), amount=125, bad=0,
                      location="仓", note="模拟")
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=flow.day(),
                         task_sample="样", machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=flow.day(), operator="班", hours=1, good=25, bad=0, waste=0, used=125)
        self.step("quality", item="A", day=flow.day(), checked=2, defects=0, decision="通过", note="模拟")
        self.step("pack", item="A", first=11, length=20, width=20, height=20, net=2, gross=3,
                  tail_net=1, tail_gross=2, marks="已核对", confirmed_marks="on")
        response = self.client.post(self.step_url("pack"), dict(action="packing_book", revision=self.order.revision,
                                                                csrfmiddlewaretoken=self.csrf))
        self.assertIn("spreadsheetml", response["Content-Type"])
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        packing = book["装箱单"]
        self.assertEqual([packing[cell].value for cell in ("G5", "G6", "G7", "I7")], [2, 1, 3, 25])
        proof = book["正侧唛核对稿"]
        self.assertEqual([proof[f"B{n}"].value for n in (2, 7, 12, 18, 23, 28)],
                         ["11–12", "12 EACH", "12 EACH", "13", "1 EACH", "1 EACH"])
        main, notes, review = self.download()
        self.assertEqual([main[c].value for c in ("F13", "G13", "L13", "M13", "N13")], [11, 13, 25, 12, 3])
        self.assertIn("11–13", notes["D4"].value)
        self.assertIn("原样 · 25.5mm · 面料：雪纱", [c.value for c in review["A"]])
        self.assertIn("长说明" * 35, [c.value for c in review["A"]])
        self.assertTrue(state(self.order)["approved"])
        reasons = self.warnings([main, notes, review])
        self.assertIn("整箱 12 件，尾箱 1 件", reasons)
        self.assertIn(mark, reasons)
        self.assertIn("整单 3 箱", reasons)
        self.assertIn("总箱数：４ 箱", reasons)
        self.assertNotIn("QUANTITY", notes["D4"].value)

    def test_only_explicitly_mismatched_mark_text_moves_to_review(self):
        bad = ["满箱 1 件", "整箱 ＱＴＹ：１ ＥＡＣＨ", "尾箱 QUANTITY: 12 EACH",
               "尾箱 12 PCS", "每箱 QTY: 1 rolls per carton"]
        self.style()
        self.approve("\n".join(bad))
        sheets = self.download()
        reasons = self.warnings(sheets)
        for i, text in enumerate(bad, 3):
            with self.subTest(text=text):
                self.assertIn("包装待核对", sheets[2][f"A{i}"].value)
                self.assertIn(text, reasons)

    def test_written_carton_number_and_loading_verb_keep_the_role(self):
        self.style(qty=25, per_box=12)
        bad = ["尾箱 #13 QTY: 12 EACH", "整箱 ＃11–12 QTY: 1 PCS", "每箱装 20 卷"]
        safe = ["尾箱 #13 QTY: 1 EACH", "整箱 #11-12 QTY: 12 PCS", "每箱装 12 卷",
                "尾箱 #13", "每箱 2 卷/袋 × 6 袋", "每箱 2 PCS PER PACK"]
        self.approve("\n".join(bad + safe))
        sheets = self.download()
        review = sheets[2]
        for i, text in enumerate(bad + safe, 3):
            with self.subTest(text=text):
                value = review[f"A{i}"].value
                if text in bad:
                    self.assertIn("包装待核对", value)
                    self.assertIn(text, self.warnings(sheets))
                else:
                    self.assertEqual(value, text)

    def test_valid_partial_unknown_units_prices_and_carton_ids_stay_intact(self):
        mark = "满箱 11–12 QUANTITY: 12 EACH · 尾箱 13 QTY.: 1 EACH"
        self.style(qty=25, print_note=mark)
        safe = ["满箱 12 PCS · 尾箱 1 roll", "满箱 11–12 · 尾箱 13", "未满箱 1 EACH",
                "USD 200 EACH", "尾箱 QTY: 12 SETS/CTN", "尾箱 12 PCS/KG", "整箱 1.5 EACH",
                "不满箱 1 EACH", "满箱 1 PCS PER PACK", "订单数量 25 PCS"]
        self.approve("\n".join(safe))
        main, notes, review = self.download()
        self.assertIn("指令已核对", main["A1"].value)
        self.assertIn(mark, notes["D4"].value)
        self.assertEqual([review[f"A{i}"].value for i in range(3, 3+len(safe))], safe)

    def test_explicit_order_carton_totals_compare_with_the_sum_of_rounded_style_counts(self):
        self.style(qty=25, per_box=12)
        self.style("B", qty=7, per_box=20)
        good = ["总箱数：4箱", "TOTAL: 4 CTNS", "Total cartons: 4", "TOTAL 32 PCS", "每托 2 箱", "箱号 11–14"]
        bad = ["总箱数：3", "TOTAL: 5 CARTONS", "TOTAL CTNS: 1"]
        self.approve("\n".join(good + bad))
        main, notes, review = self.download()
        self.assertEqual([main[cell].value for cell in ("N13", "N14", "N15", "L15")], [3, 1, 4, 32])
        self.assertEqual([review[f"A{i}"].value for i in range(3, 3 + len(good))], good)
        reasons = self.warnings([main, notes, review])
        self.assertIn("整单 4 箱", reasons)
        for i, text in enumerate(bad, 3 + len(good)):
            self.assertIn("包装待核对", review[f"A{i}"].value)
            self.assertIn(text, reasons)

    def test_tail_only_does_not_turn_the_rate_into_a_full_carton(self):
        self.style(qty=7, per_box=20, print_note="装箱率 QTY: 20 PCS/CTN · 尾箱 7 PCS")
        self.approve("满箱 QUANTITY: 7 EACH")
        main, notes, review = self.download()
        self.assertEqual([main[c].value for c in ("L13", "M13", "N13")], [7, 20, 1])
        self.assertIn("装箱率 QTY: 20 PCS/CTN · 尾箱 7 PCS", notes["D4"].value)
        self.assertIn("满箱 QUANTITY: 7 EACH", self.warnings([main, notes, review]))
