"""Cross-check the owner's actual unpriced and priced multi-style XLSX downloads."""
from decimal import Decimal
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class DispatchCartonTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Dispatch", customer="模拟",
                                               currency="USD", due=workflow.day(10))
        self.designs = {}
        self.packs = {}
        styles = (("A", 25, 10, "码", 1), ("B", 8, 12, "克", 2))
        for item, qty, per_box, unit, usage in styles:
            name = "模拟款A · 装箱率19件/箱" if item == "A" else "模拟款B · 装箱率12件/箱"
            self.designs[item] = self.step("design", item=item, name=name, request="模拟", spec="卷带",
                                          customer_part="00012" if item == "A" else "=1+2",
                                          color="红", qty=qty, per_box=per_box, sample="样")
        self.step("contract", contract="C", amount=89, deposit=0, balance_date=workflow.day(5), terms="模拟")
        for index, (item, qty, per_box, unit, usage) in enumerate(styles, 1):
            self.step("material", item=item, material="M"+item, category="标准件", spare=0, vendor="模拟",
                      name=item, purchase="P", tax="含税", arrival=workflow.day(), sequence=index,
                      checks="对样", unit=unit, usage=usage, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        plans = {}
        for item, qty, per_box, unit, usage in styles:
            for movement in ("到货验收", "生产领料"):
                self.step("stock", material="M"+item, movement=movement, day=workflow.day(),
                          amount=qty * usage, bad=0, location="仓", note="模拟")
            plans[item] = self.step("plan", item=item, process="卷带", station="机"+item, operator="班"+item,
                                    start=workflow.day(), task_sample="样", machines=1, workers=1, rate=100, sequence=1)
        for item, qty, per_box, unit, usage in styles:
            self.step("report", plan=plans[item].pk, day=workflow.day(), operator="班"+item, hours=1,
                      good=qty, bad=0, waste=0, used=qty * usage)
            self.step("quality", item=item, day=workflow.day(), checked=2, defects=0, decision="通过", note="模拟")
        self.packs["A"] = self.step("pack", item="A", first=11, length=40, width=30, height=20,
                                    net="3.2", gross="4.5", tail_net="1.6", tail_gross="2.4",
                                    marks="模拟甲", confirmed_marks="on")
        self.packs["B"] = self.step("pack", item="B", first=10, length=20, width=25, height=10,
                                    net=2, gross=3, tail_net="1.25", tail_gross="1.5",
                                    marks="模拟乙", confirmed_marks="on")

    def test_departure_must_follow_actual_gate_and_weigh_in_local_calendar_days(self):
        ship = dict(ref="fixture", note="模拟出运")
        self.step("ship", stage="已订舱", day=workflow.day(-4), **ship)
        self.step("ship", stage="已报关", day=workflow.day(-3), **ship)
        plan = dict(action="transport", voyage="模拟航次", departure=workflow.day(1),
                    arrival_port=workflow.day(6), transport_evidence="模拟交仓")
        observed = workflow.day().isoformat() + "T00:00"
        for label, evidence in (
            ("实际进仓", dict(gate_in=observed, truck="模拟", warehouse="模拟", gate_ticket="G")),
            ("实际过磅", dict(weighed=observed, weight_kg="12.9", weight_ticket="W")),
        ):
            self.step("ship", **plan, **evidence)
            self.step("ship", "出运日不能早于" + label, stage="已出运", day=workflow.day(-1), **ship)
            self.assertEqual(self.order.steps.filter(kind="ship").count(), 2)
            self.assertIn("transport_form", self.client.get(self.step_url("ship")).context)
        self.step("ship", stage="已出运", day=workflow.day(), **ship)
        self.assertFalse(self.order.steps.filter(kind="release").exists())

    def test_corrected_handoff_and_planned_dates_do_not_block_an_earlier_departure(self):
        ship = dict(ref="fixture", note="模拟出运")
        self.step("ship", stage="已订舱", day=workflow.day(-4), **ship)
        self.step("ship", stage="已报关", day=workflow.day(-3), **ship)
        plan = dict(action="transport", voyage="模拟航次", departure=workflow.day(2),
                    arrival_port=workflow.day(6), transport_evidence="修订实称",
                    weight_kg="12.9", weight_ticket="W")
        for offset in (0, -2):
            self.step("ship", **plan, weighed=workflow.day(offset).isoformat() + "T00:00")
        self.step("ship", stage="已出运", day=workflow.day(-1), **ship)
        self.assertEqual(self.order.steps.filter(kind="transport").count(), 2)

    def download(self, action, revision=None):
        return self.client.post(self.step_url("pack"), dict(
            action=action, revision=self.order.revision if revision is None else revision, csrfmiddlewaretoken=self.csrf,
        ))

    def workbook(self, action):
        response = self.download(action)
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"-r{self.order.revision}.xlsx", response.get("Content-Disposition", ""))
        self.assertTrue({"private", "no-store"} <= set(response["Cache-Control"].split(", ")))
        return load_workbook(BytesIO(response.content))

    def test_mixed_units_and_partial_cartons_reconcile_across_owner_exports(self):
        revision = self.order.revision
        unpriced = self.workbook("packing_book")
        self.assertNotIn("商业发票核对稿", unpriced.sheetnames)
        self.assertNotIn("报关资料核对表", unpriced.sheetnames)
        sheet = unpriced["装箱单"]
        self.assertIn(f"R{revision}", sheet["A1"].value)
        self.assertEqual([tuple(sheet[f"{c}{r}"].value for c in "ABCGHIJKL") for r in (5, 6, 7)], [
            (10, 10, "B", 1, 8, 8, 1.25, 1.5, .005),
            (11, 12, "A", 2, 10, 20, 6.4, 9, .048),
            (13, 13, "A", 1, 5, 5, 1.6, 2.4, .024),
        ])
        self.assertEqual([sheet[f"{c}8"].value for c in "GIJKL"], [4, 33, 9.25, 12.9, .077])
        self.assertEqual((sheet["D5"].data_type, sheet["D5"].value, sheet["D6"].value), ("s", "=1+2", "00012"))
        marks = unpriced["正侧唛核对稿"]
        self.assertEqual([b.id for b in marks.row_breaks.brk], [16, 32])
        self.assertEqual([marks[f"B{r}"].value for r in (7, 23, 39)], ["8 EACH", "10 EACH", "5 EACH"])
        booking = unpriced["订舱托书核对稿"]
        self.assertEqual([booking[f"B{r}"].value for r in (18, 19, 20, 21)], [4, 33, 12.9, .077])
        self.step("pack", action="booking_info", shipper="模拟发货", consignee="模拟收货", load_port="甲港",
                  unload_port="乙港", equipment="拼箱", terms="FOB A", payment_terms="模拟", source="模拟")
        self.step("pack", action="invoice_info", invoice_no="001", issued=workflow.day(), buyer="模拟买方",
                  seller="模拟卖方", sale_terms="模拟条件", sale_source="模拟", extra=4, deduction=1,
                  breakdown="运费和折扣", **{f"sale_{self.designs['A'].pk}": "2.4", f"sale_{self.designs['B'].pk}": "3.25"})
        for action in ("packing_book", "invoice_book"):
            stale = self.download(action, revision)
            self.assertNotIn("Content-Disposition", stale)
            self.assertContains(stale, "本单已更新")
        priced = self.workbook("invoice_book")
        self.assertNotIn("商业发票核对稿", self.workbook("packing_book").sheetnames)
        for book in (unpriced, priced):
            proof = book["正侧唛核对稿"]
            self.assertEqual(proof["B5"].value, "模拟款B · 装箱率12件/箱")
            for row in (21, 37):
                self.assertIn("请勿印刷", proof[f"B{row}"].value)
                self.assertNotIn("19件/箱", proof[f"B{row}"].value)
            self.assertEqual([proof[f"B{n}"].value for n in (7, 23, 39)], ["8 EACH", "10 EACH", "5 EACH"])
            self.assertEqual([book["装箱单"][f"E{n}"].value for n in (6, 7)], ["模拟款A · 装箱率19件/箱"] * 2)
        invoice, customs = priced["商业发票核对稿"], priced["报关资料核对表"]
        self.assertEqual(invoice["C10"].value, "模拟款A · 装箱率19件/箱")
        self.assertEqual([invoice[f"G{r}"].value for r in range(10, 15)], [60, 26, 4, -1, 89])
        self.assertEqual([customs[f"{c}7"].value for c in "HIJKMN"], [4, 33, 9.25, 12.9, 86, "USD"])
        for r, code in enumerate(("A", "B"), 5):
            record = self.packs[code].details
            self.assertEqual(customs[f"A{r}"].value, code)
            self.assertEqual(customs[f"I{r}"].value, self.designs[code].details["qty"])
            for c, field in (("H", "boxes"), ("J", "sum_net"), ("K", "sum_gross")):
                self.assertEqual(Decimal(str(customs[f"{c}{r}"].value)), Decimal(record[field]))
        peer, token = self.verified_client(self.other_owner)
        for action in ("packing_book", "invoice_book"):
            response = peer.post(self.step_url("pack"), dict(action=action, revision=self.order.revision,
                                                             csrfmiddlewaretoken=token))
            self.assertNotIn("Content-Disposition", response)
            self.assertNotIn(b"Dispatch", response.content)
        self.assertFalse(self.order.steps.filter(kind__in=["ship", "payment"]).exists())
