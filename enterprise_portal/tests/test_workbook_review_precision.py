"""The selected-area review copy must not round integers already exact in the snapshot."""
from io import BytesIO
from types import SimpleNamespace

from django.test import SimpleTestCase
from openpyxl import load_workbook

from enterprise_portal.workbook_review import review_xlsx


class SelectedRangePrecisionTests(SimpleTestCase):
    def exported(self, values):
        columns = list("MNOPQRSTUVWX"[:len(values)])
        response = review_xlsx(SimpleNamespace(title="模拟", sheet_index=2),
                               [[f"{col}21" for col in columns]], columns, [(21, values)], [], False)
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        return book["区域核对"]

    def test_exact_snapshot_integers_above_excel_precision_survive_as_text(self):
        values = [9007199254740993, 1234567890123456789, -1234567890123456789, 1234567890123456]
        sheet = self.exported(values)
        self.assertEqual(len(sheet[4]), len(values) + 1)
        for source, cell in zip(values, sheet[4][1:]):
            with self.subTest(source=source):
                self.assertEqual(str(cell.value), str(source))
                self.assertEqual(cell.data_type, "s")
        self.assertIn("超过 15 位的整数", sheet["A2"].value)

    def test_ordinary_numbers_booleans_and_snapshot_labels_keep_their_types(self):
        values = [999999999999999, -999999999999999, 45292.5, 0, False, "000042",
                  "12345678901234567890", "2024-01-01T12:00:00", "公式", "#DIV/0!", "=1+1"]
        row = self.exported(values)[4]
        self.assertEqual([cell.value for cell in row], [21, *values])
        self.assertEqual([cell.data_type for cell in row], ["n"] * 5 + ["b"] + ["s"] * 6)
