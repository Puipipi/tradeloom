"""Unnumbered purchase rows can need review even without a usable price."""
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from . import test_sheet_review_context as review
from .test_purchase_sheet_quantity_gaps import contract


class UnpricedQuantityTests(SimpleTestCase):
    def test_quantity_shaped_text_only_withholds_total_never_converts(self):
        for token, price in (("1O.5", None), ("10码", None), ("10 码", "待定"),
                             ("1O.5", "=9+6"), ("10码", "#REF!")):
            with self.subTest(quantity=token, price=price):
                row, = preview(contract(C14="38mm 蓝缎带", D14=token, E14=price), "material")
                checks = " ".join(row["contract_checks"])
                self.assertNotIn("按明细计算合计", checks)
                self.assertIn("1 行采购数量", checks)
                self.assertIn("D14", checks)
                self.assertIn("已识别数量 10 米", checks)
                self.assertEqual(row["number"], 13)
                self.assertEqual(row["values"]["unit_price"], "2")

    def test_uncached_quantity_is_evidence_but_prose_and_amount_formula_are_not(self):
        upload = contract(C14="按样品对色", C15="38mm 红缎带", D15="=52+7", E15="待报价",
                          C16="参考说明", F16="=D16*E16", C17="蓝缎带", D17="=3+4")
        row, = preview(upload, "material")
        checks = " ".join(row["contract_checks"])
        self.assertNotIn("按明细计算合计", checks)
        self.assertIn("2 行采购数量", checks)
        self.assertIn("D15、D17", checks)
        self.assertNotIn("D14", checks)
        self.assertNotIn("D16", checks)
        self.assertNotIn("52+7", str(row))

    def test_clauses_dimensions_and_terms_do_not_create_phantom_items(self):
        row, = preview(contract(C14="交货期", D14="10天内", C15="卷长说明", D15="10码/卷",
                                A16="交付条款", C16="附带样品", D16="10码", C17="备注：另送", D17="1O.5",
                                C18="按色卡确认", C19="交货日期", D19="2027.02.20",
                                C20="按样品", D20="请备10码", A21="本页小计", D21=10, F21=20,
                                C22="说明：仅供参考", D22="=9+8", D23="10码"), "material")
        checks = " ".join(row["contract_checks"])
        self.assertIn("按明细计算合计 20 元", checks)
        self.assertNotIn("未计入", checks)


class UnpricedQuantitySelectionTests(EmailVerifiedTestCase):
    base = review.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    pricing_case = base.pricing_case
    select = base.select

    def test_owner_selects_valid_row_after_incomplete_unpriced_items(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        upload = contract(C14="红带", D14="1O.5", C15="白带", D15="=71+3",
                          C16="蓝带", D16="10码", E16="=2+3", C17="绿带", D17=4, E17=3, F17=12)
        page = self.client.post(self.step_url("material"), dict(
            action="preview", sheet=upload, csrfmiddlewaretoken=self.csrf))
        rows = review.SheetForms(page).rows
        self.assertEqual(list(rows), [13, 17])
        chosen = self.select("material", rows[17])
        notes = " ".join(chosen.context["sheet_review"]["notes"])
        self.assertNotIn("按明细计算合计", notes)
        self.assertIn("3 行采购数量", notes)
        self.assertIn("D14、D15、D16", notes)
        self.assertIn("已识别数量 14 米", notes)
        self.assertContains(chosen, "D14、D15、D16")
        self.assertNotContains(chosen, "71+3")
        self.assertEqual(chosen.context["form"]["unit_price"].value(), "3")
        self.assertFalse(self.order.steps.filter(kind="material").exists())
