"""Keep unsafe carton counts and timings out of signed workbook selections."""
from hashlib import sha256

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_sheet_review_context as review


class PackingTimeTests(EmailVerifiedTestCase):
    base = review.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    select = base.select
    save = base.save

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Counts", customer="fixture",
                                               currency="USD", due=review.flow.day(8))

    def upload(self, tab, cells):
        file = review.workbook(cells)
        digest = sha256(file.read()).hexdigest()
        file.seek(0)
        page = self.client.post(self.step_url(tab), dict(action="preview", sheet=file, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(page.status_code, 200)
        return page, review.SheetForms(page).rows, digest

    def test_fair_count_needs_a_whole_cell_before_signing(self):
        cells = dict(D3="产品描述", N3="装箱率", B4="A_01", D4="样品", E4="25mm", I4="3yd/卷",
                     N4="2_50", B5="B", D5="样品", N5="0" * 178 + "250", B6="C", D6="样品", N6="2__50",
                     B7="D", D7="样品", N7="250.0", B8="E", D8="样品", N8="0" * 177 + "250")
        page, rows, digest = self.upload("design", cells)
        self.assertEqual(list(rows), [4, 5, 6, 7, 8])
        for n in (4, 5, 6):
            with self.subTest(row=n):
                self.assertNotIn("per_box", set(rows[n]))
                self.assertContains(page, f"N{n} 装箱率应为正整数")
        self.assertEqual((rows[7]["per_box"], rows[8]["per_box"]), ("250.0", cells["N8"]))
        self.assertEqual((rows[4]["item"], rows[4]["width"], rows[4]["length"]), ("A_01", "25mm", "3yd/卷"))
        selected = self.select("design", rows[4])
        self.assertIn("N4 装箱率应为正整数", selected.context["sheet_review"]["context"])
        self.assertFalse(selected.context["form"]["per_box"].value())
        details = dict(item="A_01", name="样品", qty=501, request="sample", color="blue", spec="s", sample="ref")
        missing = self.save("design", selected, **details)
        self.assertIn("per_box", missing.context["form"].errors)
        self.assertFalse(self.order.steps.exists())
        self.assertEqual(self.save("design", missing, per_box=250, **details).status_code, 302)
        saved = self.order.steps.get(kind="design").details
        self.assertEqual((saved["per_box"], saved["result"]), (250, "共 3 箱，未满箱件数 1"))
        self.assertEqual((saved["sheet_source"]["digest"], saved["sheet_source"]["row"]), (digest, 4))

    def test_labor_rejects_separators_before_rounding_and_retains_the_process(self):
        self.step("design", item="A", name="sample", request="text", spec="s", color="blue", qty=501, per_box=250, sample="ref")
        cells = dict(B1="工时分析", B4="贴条码", D5="2__5.55555555", B13="fold", D14="0" * 178 + "250",
                     B22="cut", D23="2_50")
        page, rows, digest = self.upload("labor", cells)
        self.assertEqual(list(rows), [5, 14, 23])
        for n in (5, 14, 23):
            with self.subTest(row=n):
                self.assertNotIn("seconds", set(rows[n]))
                self.assertContains(page, f"D{n} 秒数无效")
        self.assertNotIn("25.555556", [r.get("seconds") for r in rows.values()])
        self.assertEqual(rows[5]["process"], "贴条码")
        selected = self.select("labor", rows[5])
        self.assertContains(selected, "D5 秒数无效")
        self.assertContains(selected, "未测工时")
        self.assertFalse(selected.context["form"]["seconds"].value())
        details = dict(item="A", process="贴条码", pieces=1, wage=18, factor=100)
        missing = self.save("labor", selected, **details)
        self.assertIn("seconds", missing.context["form"].errors)
        self.assertFalse(self.order.steps.filter(kind="labor").exists())
        self.assertEqual(self.save("labor", missing, seconds=250, **details).status_code, 302)
        saved = self.order.steps.get(kind="labor").details
        self.assertEqual((str(saved["seconds"]), saved["result"]), ("250", "每小时 14.4 件，每件 1.25 元"))
        self.assertEqual((saved["sheet_source"]["digest"], saved["sheet_source"]["row"]), (digest, 5))

    def test_valid_timings_and_production_count_rules_stay_distinct(self):
        page, rows, _ = self.upload("labor", dict(B1="工时分析", D5="8.583333333333334", D14=" 00250 ", D23=9.6))
        self.assertEqual([r["seconds"] for r in rows.values()], ["8.583333", "00250", "9.6"])
        self.assertContains(page, "已按表单精度")
        for value in ("2_50", "2__50", "0" * 178 + "250", "250.0"):
            with self.subTest(value=value):
                cells = dict(review.instruction(), M13=value, M14=250, M15="00250")
                page, rows, _ = self.upload("design", cells)
                self.assertContains(page, "M13 每箱件数缺失或无效")
                self.assertEqual(list(rows), [14, 15])
                self.assertEqual([r["per_box"] for r in rows.values()], ["250", "00250"])
