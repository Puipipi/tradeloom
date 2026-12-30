"""Synthetic purchase preview and recovery, including unnumbered details."""
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from . import test_sheet_review_context as review


def contract(**cells):
    return review.workbook(dict(A12="序号", B12="参考图片", C12="规格", D12="采购量（米）",
                                E12="单价", F12="金额", A13=1, C13="红", D13=10, E13=2, F13=20,
                                **cells))


class PurchaseQuantityTests(SimpleTestCase):
    def test_no_footer_cannot_turn_incomplete_quantity_into_complete_total(self):
        row, = preview(contract(C14="蓝", D14="待确认", E14=3), "material")
        self.assertEqual(row["number"], 13)
        checks = " ".join(row["contract_checks"])
        self.assertNotIn("按明细计算合计", checks)
        for text in ("已识别数量 10 米", "1 行", "D14", "暂不计算合同总额"):
            self.assertIn(text, checks)

    def test_blank_zero_negative_and_numbered_errors_keep_locations_and_original_total_warning(self):
        row, = preview(contract(C14="蓝", E14=0, C15="绿", D15=0,
                                C16="灰", D16=-1, C17="黄", F17=25, A18=6, D18="#VALUE!",
                                A19="合计", D19=10, F19=20), "material")
        checks = " ".join(row["contract_checks"])
        for text in ("5 行", "D14", "D15", "D16", "D17", "D18", "原表总额 20 不能作为结算依据"):
            self.assertIn(text, checks)
        self.assertNotIn("按明细计算合计", checks)

    def test_only_corroborated_details_and_real_zero_price_count(self):
        rows = preview(contract(C14="蓝", D14=5, E14=0, F14=0, C15="普通说明",
                                A16="交付条款", C16="付款情况", D16="验收后", E16=30,
                                C17="备注：样品另议", D17=2, E17=7, A18="Remarks:", C18="note", E18=9,
                                A19="序号", B19="参考图片", C19="规格", D19="采购量", E19="单价",
                                C20="本页小计：", D20=15, E20=8, F20=20, A23="合计", D23=16, F23=23,
                                C22="蓝边", D22=1, E22=3, F22=3), "material")
        self.assertEqual([r["number"] for r in rows], [13, 14, 22])
        self.assertEqual(rows[1]["values"]["unit_price"], "0")
        checks = " ".join(rows[0]["contract_checks"])
        self.assertIn("按明细计算合计 23 元", checks)
        self.assertNotIn("未计入第", checks)

    def test_formula_uses_saved_result_only_and_missing_price_is_not_inferred(self):
        upload = contract(C14="蓝", D14="=3+4", E14=3, F14=21)
        raw = upload.read()
        upload.seek(0)
        row, = preview(upload, "material")
        self.assertIn("D14", " ".join(row["contract_checks"]))
        cached = BytesIO()
        with ZipFile(BytesIO(raw)) as source, ZipFile(cached, "w") as target:
            for name in source.namelist():
                data = source.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    # Empty caches may serialize as either <v /> or <v></v>.
                    root = ElementTree.fromstring(data)
                    cell = root.find(".//{*}c[@r='D14']")
                    self.assertIsNotNone(cell)
                    self.assertEqual(cell.findtext("{*}f"), "3+4")
                    value = cell.find("{*}v")
                    self.assertIsNotNone(value)
                    self.assertIsNone(value.text)
                    value.text = "7"
                    data = ElementTree.tostring(root, encoding="utf-8")
                target.writestr(name, data)
        first, second = preview(SimpleUploadedFile("saved.xlsx", cached.getvalue()), "material")
        self.assertIn("合同采购量 7 米", second["context"])
        self.assertIn("按明细计算合计 41 元", " ".join(first["contract_checks"]))
        first, second = preview(contract(C14="蓝", D14=7, F14=21), "material")
        self.assertNotIn("unit_price", second["values"])
        self.assertIn("需补单价", " ".join(first["contract_checks"]))

    def test_no_selectable_item_still_points_to_quantity(self):
        upload = review.workbook(dict(A12="序号", B12="参考图片", C13="红", E13=2))
        with self.assertRaisesMessage(ValidationError, "D13"):
            preview(upload, "material")


class PurchaseQuantityReturnTests(EmailVerifiedTestCase):
    base = review.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    pricing_case = base.pricing_case
    select = base.select
    save = base.save

    def test_quantity_locations_after_selection_with_and_without_long_terms(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        for terms in ({}, {f"A{i}": f"备品 {i}" + "另议" * 85 for i in range(17, 21)}):
            upload = contract(C14="蓝", E14=3, C15="绿", D15="?", E15=1, **terms)
            page = self.client.post(self.step_url("material"),
                                    dict(action="preview", sheet=upload, csrfmiddlewaretoken=self.csrf))
            picked = self.select("material", review.SheetForms(page).rows[13])
            notes = " ".join(picked.context["sheet_review"]["notes"])
            self.assertIn("2 行采购数量", notes)
            self.assertIn("D14、D15", notes)
            self.assertNotIn("按明细计算合计", notes)

    def test_nonfirst_selection_retry_and_saved_source(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        url = self.step_url("material")
        terms = {f"A{i}": f"备品另计 {i}" for i in range(16, 25)}
        upload = contract(C14="不带入此行", D14="待核实", E14=3, C15="蓝", D15=4, E15=1, **terms)
        page = self.client.post(url, dict(action="preview", sheet=upload, csrfmiddlewaretoken=self.csrf))
        rows = review.SheetForms(page).rows
        self.assertEqual(list(rows), [13, 15])
        selected = self.select("material", rows[15])
        fields = dict(item="A", name="蓝", unit="米", material="M", category="标准件", usage="1.5",
                      spare=0, vendor="vendor", purchase="P", tax="含税", arrival=review.flow.day(),
                      sequence=1, checks="check")
        invalid = self.save("material", selected, **fields)
        self.assertIn("unit_price", invalid.context["form"].errors)
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        for response in (page, selected, invalid):
            self.assertTrue("D14" in response.content.decode(), "Quantity locator missing from review")
            self.assertContains(response, "1 行采购数量")
            self.assertNotContains(response, "按明细计算合计")
        self.assertEqual(self.save("material", invalid, unit_price="1", **fields).status_code, 302)
        step = self.order.steps.get(kind="material")
        self.assertEqual(str(step.details["usage"]), "1.5")
        self.assertEqual(step.details["sheet_source"]["row"], 15)
        self.assertNotIn("不带入此行", str(step.details))
        reopened = self.client.get(url + f"&sheet_ref={step.pk}")
        self.assertContains(reopened, "首表第 15 行")
        self.assertContains(reopened, "第 14 行")
        self.assertNotContains(reopened, "不带入此行")
