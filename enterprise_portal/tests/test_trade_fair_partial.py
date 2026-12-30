"""Synthetic fair-sheet cost review at the parser and signed Django form boundary."""
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import extract, preview, workbook_rows
from . import test_sheet_review_context as review
from . import test_trade_fair_cost_gaps as gaps


def with_cache(upload, **values):
    # Excel can save results that differ from a fresh calculation. Supply only test cache cells.
    buf = BytesIO()
    with ZipFile(upload) as source, ZipFile(buf, "w") as target:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "xl/worksheets/sheet1.xml":
                sheet = ElementTree.fromstring(data)
                for address, value in values.items():
                    cell = sheet.find(f".//{{*}}c[@r='{address}']")
                    cell.find("{*}v").text = str(value)
                data = ElementTree.tostring(sheet)
            target.writestr(entry, data)
    return SimpleUploadedFile("cached.xlsx", buf.getvalue())


class FairPartialTests(SimpleTestCase):
    def test_uncached_fields_keep_usable_siblings_and_count_each_row_once(self):
        file = gaps.fair(F4="=701+302", AB4=1.25, F5=0, AB5="=801+403", V4=999)
        original = file.file.getvalue()
        first, second = preview(file, "cost")
        self.assertEqual(file.file.getvalue(), original)
        self.assertEqual(first["values"], {"item": "A", "usage": "1.25"})
        self.assertEqual(second["values"], {"item": "B", "old": "0"})
        self.assertIn("读到 2 行，可带入 2 行，待人工核对 2 行", first["context"])
        self.assertIn("部分带入 2 行，整行未带入 0 行", first["context"])
        self.assertIn("F4 历史价公式没有可读的保存结果", first["context"])
        self.assertIn("AB5 用量公式没有可读的保存结果", second["context"])
        self.assertIn("重新计算", first["context"])
        self.assertNotIn("code_checks", first)
        for text in ("701+302", "801+403", "33+44", "999", "待人工核对 0 行"):
            self.assertNotIn(text, str([first, second]))

    def test_empty_invalid_and_omitted_are_distinct(self):
        first, second, third = preview(gaps.fair(
            F4=None, F5=3, AB5="#N/A", B6="C", D6="third", F6="bad", AB6=2,
            B7="D", D7="omit", F7="=77+11", AB7=0, B8="code-only", F8=9,
        ), "cost")
        self.assertEqual([r["number"] for r in (first, second, third)], [4, 5, 6])
        self.assertIn("F4 历史价为空", first["context"])
        self.assertIn("AB5 用量无效", second["context"])
        self.assertIn("F6 历史价无效", third["context"])
        self.assertEqual(second["context"].count("AB5"), 1)
        self.assertEqual(third["context"].count("F6"), 1)
        summary, omitted = first["code_checks"]
        self.assertIn("读到 4 行，可带入 3 行，待人工核对 4 行", summary)
        self.assertIn("部分带入 3 行，整行未带入 1 行", summary)
        self.assertEqual(omitted, "第 7 行未带入：F7 历史价公式没有可读的保存结果，AB7 用量无效。")
        self.assertNotIn("77+11", omitted)

    def test_cached_pair_uses_saved_values_and_missing_sibling_is_reported(self):
        source = gaps.fair(F4="=79+11", AB4="=30+77", F5="=902+900", AB5=None)
        first, second = preview(with_cache(source, F4=8, AB4=2.5, F5=3), "cost")
        self.assertEqual(first["values"], {"item": "A", "old": "8", "usage": "2.5"})
        self.assertEqual(second["values"], {"item": "B", "old": "3"})
        for cell in ("F4", "AB4"):
            self.assertIn(cell + " 为公式上次保存的结果", first["context"])
        self.assertIn("F5 为公式上次保存的结果", second["context"])
        self.assertIn("AB5 用量为空", second["context"])
        self.assertIn("读到 2 行，可带入 2 行，待人工核对 1 行", first["context"])
        self.assertNotIn("公式没有可读", str([first, second]))
        for expression in ("79+11", "30+77", "902+900", "33+44"):
            self.assertNotIn(expression, str([first, second]))

    def test_unsourced_legacy_rows_and_failed_type_read_do_not_guess(self):
        data = workbook_rows(gaps.fair(F4=None, F5=5, AB5=None))
        for upload in (None, BytesIO(b"not-a-workbook")):
            with self.subTest(source=bool(upload)):
                first, second = extract(data, "cost", code_source=None) if upload is None else self.fallback(data, upload)
                self.assertIn("F4 历史价未读到值", first["context"])
                self.assertIn("AB5 用量未读到值", second["context"])
                for text in ("公式", "为空", "重新计算"):
                    self.assertNotIn(text, str([first, second]))

    def fallback(self, rows, upload):
        # Isolate the optional cost-type pass from the independent product-code check.
        with patch("enterprise_portal.trade_sheets.audit_codes"):
            return extract(rows, "cost", code_source=upload)

    def test_complete_and_all_skipped_are_unchanged(self):
        rows = preview(gaps.fair(F5=3, AB5=1), "cost")
        self.assertIn("读到 2 行，可带入 2 行，待人工核对 0 行", rows[0]["context"])
        self.assertNotIn("部分带入", str(rows))
        with self.assertRaises(ValidationError) as exc:
            preview(gaps.fair(F4="#REF!", AB4=None), "cost")
        self.assertEqual(len(exc.exception.messages), 4)
        recovery, summary, one, two = exc.exception.messages
        self.assertIn("请在「款式与包装」", recovery)
        self.assertIn("读到 2 行，可带入 0 行，待人工核对 2 行", summary)
        self.assertEqual(one, "第 4 行未带入：F4 历史价无效，AB4 用量为空。")
        self.assertEqual(two, "第 5 行未带入：F5 历史价公式没有可读的保存结果，AB5 用量为空。")

    def test_one_bounded_first_sheet_type_pass_for_many_partial_rows(self):
        cells = {"F4": None, "AB5": 2, "B513": "after", "D513": "after", "F513": "=808+1"}
        for n in range(6, 513):
            cells.update({f"B{n}": f"K{n}", f"D{n}": "item", f"F{n}": 5, f"AB{n}": "=808+2"})
        original = ReadOnlyWorksheet.iter_rows
        calls = []

        def trace(sheet, *args, **kwargs):
            calls.append((sheet.title, kwargs))
            return original(sheet, *args, **kwargs)

        with patch.object(ReadOnlyWorksheet, "iter_rows", trace):
            rows = preview(gaps.fair(**cells), "cost")
        self.assertEqual(len(rows), 509)
        self.assertEqual(rows[-1]["number"], 512)
        self.assertIn("待人工核对 509 行", rows[0]["context"])
        self.assertIn("AB512 用量公式没有可读的保存结果", rows[-1]["context"])
        self.assertNotIn("F513", str(rows))
        self.assertNotIn("808+", str(rows))
        self.assertEqual([k for title, k in calls if k.get("min_col") == 6],
                         [dict(min_row=4, max_row=512, min_col=6, max_col=28)])
        self.assertTrue(all(title == "Sheet" and k["max_row"] <= 512 and k["max_col"] <= 35
                            for title, k in calls))


class FairPartialViewTests(EmailVerifiedTestCase):
    base = review.flow.TradeHandoffTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    pricing_case = base.pricing_case

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        self.url = self.step_url("cost")
        self.previous = (self.order.revision, self.order.steps.count())

    def show(self, **cells):
        page = self.client.post(self.url, dict(action="preview", csrfmiddlewaretoken=self.csrf,
                                              sheet=gaps.fair(**cells)))
        self.assertEqual(page.status_code, 200)
        return page, review.SheetForms(page).rows

    def unchanged(self):
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.count()), self.previous)
        self.assertFalse(self.order.steps.filter(kind="cost").exists())

    def test_selected_uncached_price_keeps_usage_and_omitted_row_stays_unavailable(self):
        page, forms = self.show(F4="=804+25", AB4=1.5, V4=72222, F5=None, AB5="#N/A")
        self.assertEqual(list(forms), [4])
        self.assertEqual(forms[4]["usage"], "1.5")
        self.assertNotIn("old", forms[4])
        chosen = self.client.post(self.url, forms[4])
        self.assertEqual(chosen.status_code, 200)
        self.assertEqual(chosen.context["sheet_review"]["number"], 4)
        self.assertEqual(chosen.context["form"]["usage"].value(), "1.5")
        self.assertFalse(chosen.context["form"]["old"].value())
        self.assertEqual(chosen.context["sheet_review"]["source"]["locations"], [["F", 5], ["AB", 5]])
        for response in (page, chosen):
            for text in ("F4 历史价公式没有可读的保存结果", "部分带入 1 行，整行未带入 1 行",
                         "第 5 行未带入", "F5 历史价为空", "AB5 用量无效"):
                self.assertContains(response, text, count=1)
            for text in ("804+25", "72222", "带入第 5 行"):
                self.assertNotContains(response, text)
        self.assertEqual(self.client.post(self.url, dict(forms[4], sheet_row="5")).status_code, 400)
        self.unchanged()

    def test_only_partial_row_remains_selectable_with_a_nonzero_review_count(self):
        page, forms = self.show(B4=None, F5="=500+39", B5="A", AB5=2)
        self.assertEqual(list(forms), [5])
        self.assertNotIn("old", forms[5])
        self.assertEqual(forms[5]["usage"], "2")
        chosen = self.client.post(self.url, forms[5])
        self.assertEqual(chosen.status_code, 200)
        for response in (page, chosen):
            self.assertContains(response, "读到 1 行，可带入 1 行，待人工核对 1 行", count=1)
            self.assertContains(response, "F5 历史价公式没有可读的保存结果", count=1)
            self.assertNotContains(response, "500+39")
        self.unchanged()

    def test_later_partial_choice_keeps_its_own_reason_and_the_sheet_count(self):
        page, forms = self.show(F5=6, AB5="=902+4", B4="B", B5="A")
        self.assertEqual(list(forms), [4, 5])
        self.assertEqual(forms[5]["old"], "6")
        self.assertNotIn("usage", forms[5])
        chosen = self.client.post(self.url, forms[5])
        for response in (page, chosen):
            self.assertContains(response, "读到 2 行，可带入 2 行，待人工核对 1 行", count=1)
            self.assertContains(response, "AB5 用量公式没有可读的保存结果", count=1)
            self.assertNotContains(response, "902+4")
        self.assertEqual(chosen.context["form"]["old"].value(), "6")
        self.unchanged()
