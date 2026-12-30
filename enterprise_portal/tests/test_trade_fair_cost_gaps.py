"""Only selectable product rows can transfer mapped fair-sheet cost inputs."""
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import extract, preview, workbook_rows
from . import test_trade_handoff as workflow


def fair(**changes):
    cells = dict(D3="产品描述", N3="装箱率", B4="A", D4="sample", N4=6, F4=7, AB4=1.5,
                 B5="B", D5="second", N5=8, F5="=2+1", V4="#DIV/0!", V5="#DIV/0!")
    book = Workbook()
    for cell, value in {**cells, **changes}.items():
        book.active[cell] = value
    book.create_sheet()["AB5"] = "=33+44"
    data = BytesIO()
    book.save(data)
    book.close()
    return SimpleUploadedFile("fair.xlsx", data.getvalue())


class FairCostTests(SimpleTestCase):
    def test_skipped_products_keep_code_checks_fees_and_source_limits(self):
        upload = fair(B5="A", D5="定位印+0.03", F5="#REF!", AB5="=55+9",
                      B6="CODE-ONLY", F6="=1+2", B512="C", D512="end",
                      B513="D", D513="outside", F513="=11+11")
        original = upload.file.getvalue()
        row, = preview(upload, "cost")
        self.assertEqual(upload.file.getvalue(), original)
        self.assertEqual(row["values"], {"old": "7", "usage": "1.5"})
        self.assertEqual(row["process_hints"], [(5, "A", "定位印", "0.03")])
        checks = " ".join(row["code_checks"])
        self.assertIn("重号", checks)
        self.assertIn("读到 3 行，可带入 1 行，待人工核对 2 行", checks)
        self.assertIn("F5 历史价无效", checks)
        self.assertIn("AB5 用量公式没有可读的保存结果", checks)
        self.assertIn("F512 历史价为空", checks)
        self.assertIn("AB512 用量为空", checks)
        for excluded in ("F6 ", "F513", "55+9", "#REF!", "V5"):
            self.assertNotIn(excluded, checks)

    def test_partial_and_zero_price_keep_valid_values_and_design(self):
        first, second = preview(fair(F4=0, AB4="#N/A", F5="#N/A", AB5=2), "cost")
        self.assertEqual(first["values"], {"item": "A", "old": "0"})
        self.assertEqual(second["values"], {"item": "B", "usage": "2"})
        self.assertIn("AB4", first["context"])
        self.assertIn("F5", second["context"])
        self.assertNotIn("code_checks", first)
        self.assertIn("读到 2 行，可带入 2 行，待人工核对 2 行。其中部分带入 2 行，整行未带入 0 行", first["context"])
        designs = preview(fair(), "design")
        self.assertEqual([r["number"] for r in designs], [4, 5])
        self.assertNotIn("code_checks", designs[0])

    def test_rows_without_source_do_not_claim_to_know_why_a_value_is_missing(self):
        row, = extract(workbook_rows(fair()), "cost")
        notes = " ".join(row.get("code_checks", []))
        self.assertIn("F5 历史价未读到值", notes)
        self.assertIn("AB5 用量未读到值", notes)
        self.assertNotIn("公式", notes)

    def test_no_candidates_preserve_manual_recovery_and_coordinates(self):
        with self.assertRaises(ValidationError) as raised:
            preview(fair(F4=None, AB4=0), "cost")
        message = " ".join(raised.exception.messages)
        for expected in ("没有可带入的历史价或用量", "款式与包装", "可带入 0 行", "AB4 用量无效",
                         "F5 历史价公式没有可读的保存结果", "AB5 用量为空", "重新计算"):
            self.assertIn(expected, message)
        self.assertNotIn("2+1", message)


class FairCostFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def test_price_without_cache_never_creates_a_choice_or_hides_its_location(self):
        client, csrf = self.verified_client()
        order = TradeOrder.objects.create(owner=self.owner, number="Fair", customer="模拟",
                                          currency="CNY", due=workflow.day(10))
        revision = order.revision
        url = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=cost"
        page = client.post(url, dict(action="preview", csrfmiddlewaretoken=csrf, sheet=fair()))
        row, = page.context["preview"]
        self.assertEqual(row["values"], {"item": "A", "old": "7", "usage": "1.5"})
        self.assertContains(page, "带入第 4 行")
        self.assertNotContains(page, "带入第 5 行")
        for excluded in ("2+1", "#DIV/0!", "V5 "):
            self.assertNotContains(page, excluded)
        for expected in ("读到 2 行，可带入 1 行，待人工核对 1 行", "第 5 行未带入",
                         "F5 历史价公式没有可读的保存结果", "AB5 用量为空", "重新计算"):
            self.assertContains(page, expected, count=1)
        order.refresh_from_db()
        self.assertEqual(order.revision, revision)
        self.assertFalse(order.steps.exists())
