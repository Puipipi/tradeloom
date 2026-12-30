from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from . import test_trade_handoff as workflow


def fair_sheet():
    book = Workbook()
    tab = book.active
    tab["D3"], tab["N3"] = "产品描述", "装箱率"
    for code in ("0012", 12, "12", "A-B", "AB", "A/B", "  ", None, "=B4", "#REF!", "...", "=B5",
                 "Ａ０７８", "a079", "A0710", "ａ０７１１", "A079", "R.18", "R.19", "R-110", "R-111", "XY"):
        tab.append([None, code, None, "织带", 5, 1.23])
    tab["B15"].data_type = "s"  # A literal formula string, unlike the unevaluated formula in B12.
    tab.append([None, "Ｘｙ"])  # A code-only row still participates in the audit.
    data = BytesIO()
    book.save(data)
    book.close()
    return SimpleUploadedFile("fair.xlsx", data.getvalue())


class FairSheetCodeTests(SimpleTestCase):
    def test_expo_cached_identifier_and_padded_number_are_not_plain_codes(self):
        book = Workbook()
        tab = book.active
        tab["D3"], tab["N3"] = "产品描述", "装箱率"
        for code in (12, "=6+6", 12, "0012", 1234567890123456, '="AB"', "AB"):
            tab.append([None, code, None, "织带", 5, 1.23])
        tab["B4"].number_format = "0000"
        tab["F5"] = "=3+1"
        raw, cached = BytesIO(), BytesIO()
        book.save(raw)
        book.close()
        # openpyxl does not calculate formula results. Simulate a saved Excel cache.
        with ZipFile(raw) as original, ZipFile(cached, "w") as output:
            for member in original.infolist():
                data = original.read(member)
                if member.filename == "xl/worksheets/sheet1.xml":
                    root = ElementTree.fromstring(data)
                    for address, value in (("B5", "12"), ("F5", "4"), ("B9", "AB")):
                        cell = root.find(f".//{{*}}c[@r='{address}']")
                        cell.set("t", "str" if address == "B9" else "n")
                        cell.find("{*}v").text = value
                    data = ElementTree.tostring(root)
                output.writestr(member, data)
        for section in ("design", "cost"):
            upload = SimpleUploadedFile("fair.xlsx", cached.getvalue())
            rows = {r["number"]: r for r in preview(upload, section)}
            self.assertEqual(upload.file.getvalue(), cached.getvalue())
            for n in (4, 5, 8, 9):
                self.assertNotIn("item", rows[n]["values"])
            self.assertIn("公式", rows[5]["context"])
            self.assertIn("公式", rows[9]["context"])
            self.assertIn("前导零", rows[4]["context"])
            self.assertEqual([rows[n]["values"]["item"] for n in (6, 7, 10)], ["12", "0012", "AB"])
            if section == "cost":
                self.assertEqual(rows[5]["values"]["old"], "4")
                self.assertIn("F5 为公式上次保存的结果", rows[5]["context"])

    def test_expo_mixed_types_errors_and_original_numbers(self):
        for section in ("design", "cost"):
            upload = fair_sheet()
            original = upload.file.getvalue()
            rows = {r["number"]: r for r in preview(upload, section)}
            self.assertEqual(upload.file.getvalue(), original)
            self.assertEqual(set(rows), set(range(4, 26)) - {10, 11, 12})
            self.assertEqual(rows[4]["values"]["item"], "0012")
            self.assertIn("前导零", rows[4]["context"])
            self.assertEqual([rows[n]["values"]["item"] for n in (7, 8, 9)], ["A-B", "AB", "A/B"])
            for n, raw in [(5, "12"), (6, "12"), (13, "#REF!"), (14, "..."), (15, "=B5"), (25, "XY")]:
                self.assertNotIn("item", rows[n]["values"])
                self.assertIn(raw, dict(rows[n]["display"]).values())
            checks = "".join(rows[4]["code_checks"])
            self.assertIn("第 26 行", checks)
            self.assertIn("第 17 行 a079 后", checks)
            for n in (17, 18, 19, 20):
                self.assertNotIn("item", rows[n]["values"])
            self.assertEqual([rows[n]["values"]["item"] for n in (16, 21, 22, 23, 24)],
                             ["Ａ０７８", "R.18", "R.19", "R-110", "R-111"])


class FairSheetFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def test_expo_owner_upload_keeps_suspect_codes_visible_only(self):
        client, csrf = self.verified_client()
        order = TradeOrder.objects.create(owner=self.owner, number="Fair-01", customer="模拟",
                                          currency="USD", due=workflow.day(5))
        revision = order.revision
        url = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=design"
        page = client.post(url, dict(action="preview", csrfmiddlewaretoken=csrf, sheet=fair_sheet()))
        self.assertContains(page, "展会款号待核对")
        self.assertContains(page, "第 18 至 19 行")
        self.assertContains(page, "ａ０７１１")
        self.assertNotContains(page, "带入第 12 行")
        rows = {r["number"]: r for r in page.context["preview"]}
        self.assertEqual(rows[4]["values"]["item"], "0012")
        self.assertNotIn("item", rows[19]["values"])
        order.refresh_from_db()
        self.assertEqual(order.revision, revision)
        self.assertFalse(order.steps.exists())
