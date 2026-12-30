"""Read back the actual review download, including generated color swatches and print geometry."""
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook
from PIL import Image

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_instructions import instruction_book
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


def swatch(color):
    buf = BytesIO()
    Image.new("RGB", (240, 140), color).save(buf, "PNG")
    return SimpleUploadedFile("synthetic.png", buf.getvalue(), content_type="image/png")


class InstructionPrintTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SYN-7001", customer="模拟",
                                               currency="USD", due=flow.day(5))
        self.rows = []
        for code, units, color in (("A",10000,"白色"),("B",9607,"红色")):
            self.rows.append(self.step("design", item=code, name="雪纱带", request="Organza " + code,
                customer_part="000"+code, spec="拷边 · " + code, color=color, qty=units, per_box=50, sample="样",
                code="0036000291452" if code == "A" else "", carton_code="4006381333931" if code == "A" else ""))
        for i, code in enumerate(("A","B"), 1):
            self.step("material", item=code, material="M"+code, category="标准件", spare=0, vendor="模拟",
                      name=code, purchase="P", tax="含税", arrival=flow.day(), sequence=i, checks="对样",
                      unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过", placed=flow.day(), buyer_po="0001-PO",
                  remarks="逐卷贴标\n=合成原文\n纸管分色", start_box=7001)
        self.url = self.step_url("review")

    def packed(self):
        self.step("pack", item="A", first=7001, length=40, width=30, height=20, net=3, gross=4,
                  marks="模拟甲", confirmed_marks="on")
        self.step("pack", item="B", first=7201, length=20, width=25, height=10,
                  net=2, gross=3, tail_net=1, tail_gross="1.5", marks="模拟乙", confirmed_marks="on")

    def book(self, **files):
        before = self.order.revision
        page = self.client.post(self.url, dict(revision=before, csrfmiddlewaretoken=self.csrf,
                                                action="instruction_book", **files))
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page["Cache-Control"])
        self.order.refresh_from_db()
        self.assertEqual(before, self.order.revision)
        book = load_workbook(BytesIO(page.content))
        self.addCleanup(book.close)
        return book.worksheets

    def test_plan_then_confirmed_full_tail_and_swatches(self):
        initial, _, planned = self.book()
        self.assertEqual([initial[c].value for c in ("F13","G13","F14","G14")], [7001,7200,7201,7393])
        self.assertEqual(initial["W15"].value, "待核对")
        self.assertIn("计划箱号 7393", planned["A26"].value)
        self.assertIn("不可用于印刷", planned["A26"].value)
        self.packed()
        files = {f"swatch_{self.rows[1].pk}":swatch("red"), f"swatch_{self.rows[0].pk}":swatch("white")}
        main, notes, marks = self.book(**files)
        self.assertIn("SYN-7001",main["A1"].value)
        self.assertIn("0001-PO",main["A2"].value)
        self.assertIn(str(flow.day()),main["A2"].value)
        self.assertIn("不可延误出货日",main["A3"].value)
        self.assertIn(str(self.order.due),main["A3"].value)
        self.assertEqual([main[c].value for c in ("A13","B13","C13","D13","E13","H13","J13","K13")],
                         [1,"A","Organza A","000A","雪纱带","白色","0036000291452","4006381333931"])
        self.assertEqual([main[c].value for c in ("L14","M14","N14","O14","P14","Q14","R14","S14","T14","U14","V14","W14")],
                         [9607,50,193,20,25,10,.005,.965,2,385,3,577.5])
        self.assertEqual([main[c].value for c in ("L15","N15","S15","U15","W15")], [19607,393,5.765,985,1377.5])
        self.assertIn("拷边 · B",notes["B5"].value)
        self.assertEqual([marks[c].value for c in ("A3","A4","A5")],["逐卷贴标","=合成原文","纸管分色"])
        self.assertEqual(marks["A4"].data_type, "s")
        self.assertEqual(len(main._images), 2)
        for image, expected, index in zip(main._images, ((255,255,255),(255,0,0)), (12,13)):
            self.assertEqual((image.anchor._from.col,image.anchor._from.row),(8,index))
            self.assertEqual((image.anchor._from.rowOff, image.anchor._from.colOff), (4*9525, 4*9525))
            self.assertLessEqual(image.anchor.ext.cy + image.anchor._from.rowOff, 68*9525)
            with Image.open(BytesIO(image._data())) as png:
                self.assertEqual(png.getpixel((0,0)), expected)
        for ws in (main, notes, marks):
            self.assertTrue(ws.print_area)
            self.assertTrue(ws.print_title_rows)
            self.assertIn("R"+str(self.order.revision),ws.oddFooter.center.text)
        self.assertEqual([br.id for br in marks.row_breaks.brk], [5,14,23])
        self.assertFalse(marks.sheet_properties.pageSetUpPr.fitToPage)
        for start, numbers, each in ((6,"7001–7200",50),(15,"7201–7392",50),(24,"7393",7)):
            self.assertIn("正唛 FRONT", marks[f"A{start}"].value)
            self.assertIn("侧唛 SIDE", marks[f"C{start}"].value)
            for column in ("A", "C"):
                self.assertIn("登记箱号 "+numbers, marks[f"{column}{start+2}"].value)
                self.assertIn(f" {each} EACH", marks[f"{column}{start+5}"].value)
        self.assertIn("1 / 1.5 kg",marks["C28"].value)
        self.assertFalse(state(self.order)["ready"])
        self.assertFalse(self.book()[0]._images)

    def test_untrusted_physical_rows_never_appear_as_confirmed(self):
        self.packed()
        for changes in (dict(confirmed_marks=False),dict(mark_rows=[]),dict(end=7394),dict(boxes=1),
                        dict(cbm="2.5"),dict(sum_net="999"),dict(first=7001),dict(tail_gross="0.1")):
            snap = state(self.order)
            snap["packs"]["B"].details.update(changes)
            file = instruction_book(self.order,snap)
            book = load_workbook(BytesIO(file.content))
            self.addCleanup(book.close)
            main, notes, marks = book.worksheets
            self.assertIn("待核对",notes["D5"].value)
            self.assertNotIn("已登记确认",notes["D5"].value)
            self.assertEqual(main["W15"].value,"待核对")
            self.assertEqual(main["G14"].value,7393)
            self.assertIn("请勿印刷",marks["A26"].value)
            self.assertNotIn("登记箱号",marks["A26"].value)

    def test_revised_order_and_mixed_upload_are_denied(self):
        before = self.order.revision
        fields = dict(action="instruction_book",csrfmiddlewaretoken=self.csrf,revision=before-1)
        self.assertContains(self.client.post(self.url, fields),"按最新版本导出")
        fields.update(revision=before,swatch_0=swatch("blue"))
        self.assertContains(self.client.post(self.url, fields),"无法一一对应")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision,before)
