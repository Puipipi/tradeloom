"""Trace original and confirmed ribbon specifications through offline owner exports."""
from decimal import Decimal
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import PurchaseDraft, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class MaterialLabelHandoffTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="R184", customer="模拟客户",
                                               currency="CNY", due=flow.day(10))
        self.styles = [
            ("A", "原样", "雪纱", "25.00", "10 yd/roll"),
            ("B", "原样", "雪纱", "63", "9.144 m/roll"),
            ("C", "原样", "色丁", "25", "10 yd/roll"),
        ]
        for code, raw, fabric, gauge, length in self.styles:
            self.step("design", item=code, name="花带", request="客户说明", spec="按样卷带", color="蓝",
                      qty=10, per_box=5, sample="确认样", width=raw, width_mm=gauge,
                      length=length, fabric=fabric)

    def book(self, url, **data):
        version = self.order.revision
        response = self.client.post(url, dict(data, revision=version, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        book = load_workbook(BytesIO(response.content))
        self.assertFalse(any(cell.data_type == "f" for sheet in book for row in sheet for cell in row))
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, version)
        return book

    def test_bom_keeps_width_fabric_and_normalized_yards(self):
        book = self.book(self.step_url("material"), action="bill_book", rolls="on", raw_extra=0,
                         tubes=0, discs=0, per_bag=0, roll_labels=0, box_labels=0)
        details = {r[2]: r for r in book.active.values if r[3] == "主料"}
        totals = list(book["主料汇总"].values)[1:]
        self.assertEqual(len(totals), 3)
        for code, raw, fabric, gauge, _ in self.styles:
            label = details[code][4]
            width = f"{int(Decimal(gauge))}mm"
            for value in (raw, fabric, width, "蓝"):
                self.assertIn(value, label)
            self.assertEqual(details[code][5:7], (91.44, "米"))
            matches = [row for row in totals if fabric in row[0] and width in row[1]]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0][4:6], (91.44, 100))

    def test_fabric_only_width_requires_separate_estimates_until_measured(self):
        for code, spec in (("D", "25mm卷带"), ("E", "63mm卷带")):
            self.step("design", item=code, name="花带", request="模拟", spec=spec, color="蓝",
                      qty=10, per_box=5, sample="样", width="雪纱", fabric="雪纱", length="3米")
        rules = dict(style_codes=["D", "E"], rolls="on", raw_extra=3, tubes=1, discs=2,
                     per_bag=0, roll_labels=0, box_labels=0)
        url = self.step_url("material")
        response = self.client.post(url, dict(rules, action="bill_trial", revision=self.order.revision,
                                              csrfmiddlewaretoken=self.csrf))
        bill = response.context["bill"]
        self.assertEqual({r["code"]: r["gross"] for r in bill["raw"]},
                         {"D": Decimal("30.9"), "E": Decimal("30.9")})
        self.assertContains(response, "带宽待核对", count=2)
        self.assertEqual((bill["totals"]["boxes"], bill["totals"]["discs"]), (4, 40))
        book = self.book(url, action="bill_book", **rules)
        rows = list(book["主料汇总"].values)[1:]
        self.assertEqual([(r[3], r[4]) for r in rows], [("D", 30.9), ("E", 30.9)])
        self.assertTrue(all("带宽待核对" in r[1] for r in rows))
        self.assertEqual([r[8] for r in book.active.values if r[3] == "主料"], ["请补带宽"] * 2)

    def test_workshop_can_distinguish_same_colour_width_and_fabric(self):
        book = self.book(self.step_url("review"), action="instruction_book")
        self.assertIn("请勿投产", book.active["A1"].value)
        rows = {r[0]: r[2] for r in list(book["工艺与包装要求"].values)[3:]}
        for code, raw, fabric, gauge, length in self.styles:
            for value in (raw, length, f"{int(Decimal(gauge))}mm", fabric):
                with self.subTest(code=code, value=value):
                    self.assertIn(value, rows[code])

    def test_legacy_width_and_unknown_fields_do_not_invent_a_gauge(self):
        self.step("design", item="D", name="花带", request="模拟", spec="按样", color="蓝",
                  qty=10, per_box=5, sample="样", width="雪纱", fabric="雪纱", length="3米")
        self.step("design", item="E", name="花带", request="模拟", spec="按样", color="蓝",
                  qty=10, per_box=5, sample="样", width="=1+2", width_mm="12.50", fabric="仿麻", length="3米",
                  options="样本说明" * 25)
        book = self.book(self.step_url("review"), action="instruction_book")
        rows = {r[0]: r[2] for r in list(book["工艺与包装要求"].values)[3:]}
        self.assertEqual(rows["D"], "雪纱\n3米")
        self.assertIn("见长说明", rows["E"])
        long_notes = [r[0] for r in book["印刷要求与长说明"].values]
        self.assertIn("=1+2 · 12.5mm · 面料：仿麻", long_notes)
        self.assertIn("样本说明" * 25, long_notes)

    def test_purchase_review_does_not_drop_confirmed_width_or_mix_lines(self):
        for seq, (code, *_) in enumerate(self.styles, 1):
            row = self.step("material", item=code, material="M" + code, name="蓝带", category="标准件",
                            vendor="乙厂" if code == "C" else "甲厂", purchase="P", tax="含税", arrival=flow.day(),
                            sequence=seq, checks="对样", unit="码" if code == "A" else "米", usage=1, spare=0,
                            unit_price=2)
            if code == "B":
                last_vendor_line = row.pk
        url = reverse("enterprise-deadlines") + f"?order={self.order.pk}&line={last_vendor_line}&draft=1"
        book = self.book(url, buyer="模拟采购", supplier="甲厂", edition="R1", dated=flow.day(),
                         payment="按约付款", quality="对样", secret="仅本批", breach="按约", confirmed="on")
        full = str([list(sheet.values) for sheet in book])
        for private in ("模拟客户", "客户说明", "乙厂", "雪纱", "色丁", "MC"):
            self.assertNotIn(private, full)
        self.assertFalse(PurchaseDraft.objects.filter(order=self.order).exists())
        self.assertEqual([r[3:5] for r in list(book.active.values)[5:7]], [("码", "10"), ("米", "10")])
        widths = [r[0] for r in book.worksheets[1].values if str(r[0]).startswith("成品带宽")]
        self.assertEqual(len(widths), 2)
        page = self.client.get(url)
        for label, width in zip(widths, ("25mm", "63mm")):
            self.assertIn("原样", label)
            self.assertIn(width, label)
            self.assertContains(page, label.split("　", 1)[1])
