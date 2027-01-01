"""Read the actual unsigned supplier worksheets and their archived bytes."""
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image

from enterprise_portal.deadlines import today
from enterprise_portal.models import PurchaseDraft, PurchaseReceipt, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class PurchaseLayoutTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("layout", email="synthetic@example.test")
        self.client.force_login(self.owner)
        self.order = TradeOrder.objects.create(owner=self.owner, number="QA", customer="PRIVATE-CUSTOMER",
                                               due=today(), currency="USD")
        self.ref = "R20251219"
        self.materials = []
        self.designs = []
        for i, width in enumerate((25, 38)):
            item = "STYLE-20251219-" + str(i)
            self.designs.append(self.step("design", item=item, name="PRIVATE-NAME", qty=(i+1)*100,
                                          width_mm=width, per_box=25))
            self.materials.append(self.step(
                "material", item=item, vendor="模拟供应", purchase=self.ref, name="同名材料",
                material="RIBBON-20251219-" + str(i), usage=1, unit="码", unit_price=("2.75", "1.50")[i],
                spare=3, spare_pricing="free", tax="不含税含运费到厂", checks="验收-" + item,
                arrival=today().isoformat()))
        self.fields = dict(revision=self.order.revision, confirmed="on", use_standard="on", edition=self.ref,
                           buyer="模拟采购", supplier="模拟供应", dated="2025-12-19", quality="质量标准",
                           secret="限样保密", breach="违约追偿\n按批核对", reason="PRIVATE-REASON")
        self.board = reverse("enterprise-deadlines")
        self.target = self.link(self.materials[1])

    def step(self, kind, **details):
        return self.order.steps.create(actor=self.owner, kind=kind, details=details)

    def link(self, row):
        return self.board + f"?order={self.order.pk}&line={row.pk}&draft=1"

    def photo(self, color):
        buf = BytesIO()
        Image.new("RGB", (200, 200), color).save(buf, "PNG")
        return SimpleUploadedFile("same.png", buf.getvalue())

    def test_archived_contract_and_corrections_remain_attributed(self):
        for design in self.designs:
            item = design.details["item"]
            self.step("proof", item=item, design_id=design.pk, version="S1", decision="退回整改",
                      checkpoint="整改-" + item, defect="PRIVATE-DEFECT")
            self.assertContains(self.client.post(self.target, self.fields), "仍待确认")
            self.step("proof", item=item, design_id=design.pk, version="S2", decision="确认封样",
                      checkpoint="复核-" + item, correction="PRIVATE-CORRECTION")
        colors = [(0, 128, 0), (255, 0, 0)]
        photos = {f"swatch_{self.materials[i].pk}": self.photo(colors[i]) for i in (1, 0)}
        archive = dict(self.fields, action="archive")
        res = self.client.post(self.target, {**archive, **photos})
        self.assertEqual(res.status_code, 302)
        first = PurchaseDraft.objects.get()
        raw = bytes(first.content)
        book = load_workbook(BytesIO(raw))
        sheet, details = book.worksheets
        for ws in book:
            self.assertIn("留档稿", ws["A2"].value)
            self.assertIn("未签署", ws["A2"].value)
            self.assertIn("$A$1:$I$"+str(ws.max_row), str(ws.print_area))
            self.assertNotIn("PRIVATE-", str(list(ws.values)))
        self.assertIn("不含税含运费到厂单价", sheet["H5"].value)
        self.assertIn("575.00", sheet["A8"].value)
        self.assertIn("3% 免费备品", sheet["A9"].value)
        self.assertEqual(len(sheet._images), 2)
        for pic in sheet._images:
            marker = pic.anchor._from
            self.assertEqual((marker.col, marker.rowOff, marker.colOff), (1, pixels_to_EMU(4), pixels_to_EMU(4)))
            self.assertEqual(Image.open(BytesIO(pic._data())).getpixel((3, 3)), colors[marker.row-5])
        text = "\n".join(row[0] for row in details.values)
        for phrase in ("30% 定金", "收到合格货后 60 天支付 70% 尾款", "质量标准", "限样保密", "违约追偿\n按批核对"):
            self.assertIn(phrase, text)
        for i, material in enumerate(self.materials):
            item = material.details["item"]
            row = sheet[i+6]
            self.assertIn(item, row[2].value)
            self.assertIn(material.details["material"], row[2].value)
            self.assertEqual([c.value for c in row[3:7]], ["码", str(100*(i+1)), str(103*(i+1)), str(100*(i+1))])
            block = text.split(f"第 {i+1} 行")[1].split("第 2 行")[0]
            for part in (("25mm", "38mm")[i], "订购码数", "不含税含运费到厂", "款号　"+item, "整改-"+item,
                         "复核-"+item, "来源样版 S1（本款式历史样）", "来源样版 S2（当前样）"):
                self.assertIn(part, block)
            self.assertNotIn(self.materials[1-i].details["item"], block)
        self.assertContains(self.client.post(self.target, dict(self.fields, quality="改写")), "修订编号已用过")
        second = dict(archive, edition=self.ref+"（修改01）", dated="2025-12-20", quality="新标准")
        self.assertContains(self.client.post(self.target, second), "已有新稿")
        self.assertEqual(self.client.post(self.target, dict(second, last_copy=first.pk)).status_code, 302)
        other = PurchaseDraft.objects.exclude(pk=first.pk).get()
        revised = load_workbook(BytesIO(bytes(other.content)))
        self.assertIn("新标准", str(list(revised.worksheets[1].values)))
        self.assertNotIn("新标准", text)
        self.assertIn("2025-12-20", revised.active["A1"].value)
        self.assertIn(second["edition"], revised.active["A1"].value)
        self.assertEqual(self.client.get(self.board + f"?copy={first.pk}").content, raw)
        self.assertFalse(PurchaseReceipt.objects.exists())

    def test_manual_basis_and_unknowns(self):
        new = self.step("material", **dict(self.materials[1].details, unit="米", tax="含税不含运"))
        self.step("design", item=new.details["item"], name="PRIVATE-NAME", qty=200, per_box=25)
        url = self.link(new)
        self.assertContains(self.client.get(url), "未折码")
        fields = dict(self.fields, payment="按约付款")
        del fields["use_standard"]
        book = load_workbook(BytesIO(self.client.post(url, fields).content))
        self.assertNotIn("不含税含运费到厂", book.active["H5"].value)
        for ws in book:
            self.assertIn("仅供预览，未留档", ws["A2"].value)
        block = "\n".join(r[0] for r in book.worksheets[1].values).split("第 2 行")[1]
        for part in ("未登记", "未折码", "200 米", "1.50 元 / 米", "含税不含运", "按约付款", "未登记可供采购"):
            self.assertIn(part, block)
        self.assertNotIn("不含税含运费到厂", block)
        self.assertFalse(PurchaseDraft.objects.exists())

    def test_long_style_kept_even_when_only_the_middle_differs(self):
        names = ["A"*58 + tag + "Z"*60 for tag in ("01", "02")]
        for name, row in zip(names, self.materials):
            self.step("design", item=name, qty=5, per_box=5)
            current = self.step("material", **dict(row.details, item=name, name="规格"*90))
        book = load_workbook(BytesIO(self.client.post(self.link(current), self.fields).content))
        for n, name in enumerate(names, 6):
            self.assertIn(name, book.active[f"C{n}"].value)
            self.assertLessEqual(book.active.row_dimensions[n].height, 409)
            self.assertIn(name, "".join(r[0] for r in book.worksheets[1].values))

    def test_duplicate_or_mixed_selection_is_rejected(self):
        for suffix in ("&draft=1", "&contract=2", "&line=1", "&copy=1"):
            self.assertEqual(self.client.post(self.target + suffix, self.fields).status_code, 400)
        for key in ("action", "edition", "dated", "confirmed", "quality", "revision", "last_copy"):
            fields = dict(self.fields, action="archive", last_copy="")
            fields[key] = ["other", fields[key]]
            self.assertContains(self.client.post(self.target, fields), "合同条款重复")
        self.assertFalse(PurchaseDraft.objects.exists())
