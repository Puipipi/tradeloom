"""Single-item English text to operator-reviewed synthetic workshop instructions."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from . import test_trade_instruction_warnings as workbook


class TermReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    download = workbook.InstructionWarningTests.download
    description = "ORGANZA WIRE EDGE RIBBON 3M WHITE/25MM"
    part = "HCWEO25\\WHT"
    packing = "one piece per carton"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Synthetic-PO", customer="模拟",
                                               currency="USD", due=flow.day(10))
        self.url = self.step_url("design")
        self.fields = dict(action="read_terms", csrfmiddlewaretoken=self.csrf, revision=self.order.revision,
                           description=self.description, part_code=self.part, packing=self.packing,
                           piece_is_roll="yes", shade_checked="yes")

    def preview(self, **updates):
        before = self.order.revision
        page = self.client.post(self.url, dict(self.fields, **updates))
        self.assertEqual(page.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before)
        return page

    def design(self, page):
        self.assertContains(page, 'name="term_token"', count=1)
        self.assertContains(page, 'name="term_reviewed"', count=1)
        return dict(page.context["form"].initial, item="R", name="雪纱带", qty=6, sample="TEST",
                    term_token=page.context["term_token"], term_reviewed="yes")

    def test_exact_examples_to_unreleased_then_reviewed_workbook(self):
        page = self.preview()
        self.assertContains(page, "1卷一箱")
        inputs = self.design(page)
        self.assertEqual(inputs["spec"], "雪纱布拷边+加铁线边，带宽 25 毫米，每卷 3 米")
        self.assertEqual((inputs["customer_part"], inputs["color"], inputs["per_box"]), (self.part, "白色", 1))
        self.assertEqual(inputs["request"], self.description + "\n" + self.packing)
        self.step("design", "逐项核对", **dict(inputs, term_reviewed=""))
        self.step("design", "凭据失效", **dict(inputs, term_token=inputs["term_token"]+"x"))
        row = self.step("design", **inputs)
        self.assertEqual(row.details["term_review"]["changes"], [])
        self.assertFalse(state(self.order)["approved"])
        main, notes, _ = self.download()
        self.assertIn("请勿投产", main["A1"].value)
        self.assertEqual([main[c].value for c in ("D13","H13","M13","N13")], [self.part,"白色",1,6])
        self.assertEqual(notes["B4"].value, inputs["spec"])
        self.assertIn("1卷一箱", notes["C4"].value)
        self.step("material", item="R", material="MR", category="标准件", spare=0, vendor="测试",
                  name="原料", purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样",
                  unit="码", usage=5, unit_price=2)
        self.step("review", decision="核对通过", sample="TEST", note="模拟", start_box=1)
        self.assertIn("指令已核对", self.download()[0]["A1"].value)
        self.step("design", "版本已变化", **inputs)

    def test_pasted_block_and_saved_corrections(self):
        block = f"Description: {self.description}\nCustomer Part: {self.part}\nPacking: {self.packing}"
        page = self.preview(description=block, part_code="", packing="")
        inputs = self.design(page)
        self.assertEqual(inputs["request"], block)
        row = self.step("design", **dict(inputs, spec="改用包边，25 毫米，3 米一卷", color="米白样板",
                        per_box=2, request="客户更正至每箱两卷"))
        proof = row.details["term_review"]
        self.assertEqual(proof["original"]["description"], block)
        self.assertEqual({item["name"] for item in proof["changes"]}, {"客户原话","做法","色号","每箱件数"})
        history = self.client.get(self.url)
        for text in (self.description, "白色 → 米白样板", "每箱件数：1 → 2"):
            self.assertContains(history, text)
        main, notes, _ = self.download()
        self.assertEqual(main["H13"].value,"米白样板")
        self.assertEqual(main["M13"].value,2)
        self.assertIn("改用包边",notes["B4"].value)
        self.assertIn("2卷一箱", notes["C4"].value)
        self.assertNotIn("1卷一箱", notes["C4"].value)

    def test_no_assumptions_and_refuse_ambiguous_fields(self):
        unchecked = self.preview(shade_checked="",piece_is_roll="")
        for field in ("color", "per_box", "qty", "sample"):
            self.assertNotIn(field,unchecked.context["form"].initial)
        self.assertContains(unchecked,"若核实每件就是一卷")
        self.assertContains(self.preview(description="",packing=""),"颜色后缀可译为白色")
        self.assertContains(self.preview(description=self.part, part_code="", packing=""), "颜色后缀可译为白色")
        self.assertContains(self.preview(description=self.packing, part_code="", packing=""), "若核实每件就是一卷")
        for part in ("X/BLK","X/PEARL","X/BLK/WHT","X/WHITE OR RED"):
            page = self.preview(part_code=part)
            self.assertNotIn("color",page.context["form"].initial)
        for packing in ("NOT one piece per carton", "2 or 3 rolls per carton", "1½ rolls per carton"):
            self.assertNotIn("per_box",self.preview(packing=packing).context["form"].initial)
        for shade in ("WHITE OMIT WIRE","WHITE REPLACE RED","WHITE OR RED","WHITE TBC"):
            page = self.preview(description=self.description.replace("WHITE",shade))
            for field in ("spec","per_box","color"):
                self.assertNotIn(field,page.context["form"].initial)
        for edits in (dict(description=f"Description: {self.description}\nPacking: abc"),
                      dict(description=f"Description: {self.description}\nNote: do not use wire"),
                      dict(part_code=["A","B"]), dict(shade_checked=["yes","no"]), dict(revision=3)):
            page = self.preview(**edits)
            self.assertNotContains(page,'name="term_token"')
            self.assertNotIn("spec",page.context["form"].initial)
        self.assertFalse(self.order.steps.exists())

    def test_two_orders_and_distinct_yard_units(self):
        page = self.preview(description="SATIN WIRE EDGE RIBBON 3.5YD RED/38MM", part_code="R/RED",
                            packing="12 rolls per carton.")
        fields = self.design(page)
        self.assertIn("每卷 3.5 码", fields["spec"])
        self.assertEqual(fields["per_box"], 12)
        self.assertEqual(fields["color"], "红色")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Other", customer="模拟",
                                               currency="USD", due=flow.day(10))
        self.step("design", "版本已变化", **fields)
        self.assertFalse(self.order.steps.exists())
