from copy import deepcopy
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook

from enterprise_portal.trade_sheets import extract, preview


class ContractRollTests(SimpleTestCase):
    def rows(self, *clauses, note="", unit="米"):
        return ([[] for _ in range(11)]
                + [["序号", "参考图片", "规格", f"定单数（{unit}）", "单价", "金额", "备注"],
                   [1, "", "红", 600, 1, 600, note]]
                + [[clause] for clause in clauses])

    def refused(self, rows):
        first, *rest = extract(rows, "material")
        self.assertIn("未自动拆卷", " ".join(first["contract_checks"]))
        for record in [first, *rest]:
            self.assertNotIn("整卷", record["context"])
            self.assertNotIn("尾卷", record["context"])

    def test_contract_roll_mixed_or_incomplete_clause_blocks_split(self):
        for other in ("200m/卷", "300码/卷", "每卷200米", "０Ｍ／卷", "200/卷", "5kg/roll",
                      "200 米/2卷", "100-300米一卷", "1,300米一卷", "2.0000001米一卷", "100米或300米一卷",
                      "2e2米一卷", "-300米一卷", "每卷待定", "10²m/卷", "300米一卷或200米", "200米/", "200m",
                      "200m/rol", "例外款200m/"):
            with self.subTest(other=other):
                self.refused(self.rows("300米一卷，" + other))

    def test_contract_roll_agrees_after_exact_conversion_and_keeps_per_row_remainders(self):
        rows = self.rows("4）９１．４４米／卷，100 YDS per roll", "每卷 91.440 m", "另备品 3%", unit="码")
        rows[12][3] = 125
        rows.insert(13, [2, "", "蓝", 175, 1, 175])
        before = deepcopy(rows)
        first, second = extract(rows, "material")
        self.assertIn("1 整卷 + 尾卷 22.86 米", first["context"])
        self.assertIn("1 整卷 + 尾卷 68.58 米", second["context"])
        self.assertIn("2 整卷、2 个尾卷，不含另备品", first["contract_checks"][-1])
        self.assertEqual(first["spare_terms"], ["另备品 3%"])
        self.assertEqual(rows, before)

    def test_contract_roll_quality_limit_is_not_a_second_measurement(self):
        for suffix in (" 不超过2个结头", "最多 2 处接头", " 不超过２个接头"):
            with self.subTest(suffix=suffix):
                rows = self.rows("4）300 米一卷" + suffix + "，无脏污；不短码")
                row, = extract(rows, "material")
                self.assertIn("2 整卷", row["context"])
                self.refused(self.rows("300 米一卷" + suffix + "，200m/卷"))
        for suffix in ("不超过200米", "最多两卷", "最多2处接头 200米", "或200米一卷 不超过2个接头"):
            with self.subTest(suffix=suffix):
                self.refused(self.rows("300米一卷 " + suffix))

    def test_contract_roll_for_unambiguous_and_unrelated_terms(self):
        for clause in ("4）300 米一卷，核对产样样", "３００ Ｍ／卷", "包装要求：每卷300米",
                       "300m/roll", "300 metres per roll", "300米每卷", "300米一卷，300m/卷",
                       "300米一卷，每卷贴标签"):
            with self.subTest(clause=clause):
                first, = extract(self.rows(clause, "另加3%备品"), "material")
                self.assertIn("600 米，2 整卷", first["context"])
        for clause in ("300米", "包装每箱10卷", "300毫米带宽", "一卷样品"):
            first, = extract(self.rows(clause), "material")
            self.assertNotIn("整卷", first["context"])
        first, = extract(self.rows("300米一卷", unit="件"), "material")
        self.assertNotIn("整卷", first["context"])

    def test_contract_roll_xlsx_note_and_long_clause_cannot_hide_conflicts(self):
        self.refused(self.rows("300米一卷，" + "说明" * 95 + "200m/卷"))
        book = Workbook()
        for row in self.rows("300米一卷", note="例外款 200 m/roll"):
            book.active.append(row)
        data = BytesIO()
        book.save(data)
        book.close()
        upload = SimpleUploadedFile("fixture.xlsx", data.getvalue())
        first, = preview(upload, "material")
        self.assertIn("例外款 200 m/roll", first["context"])
        self.assertIn("未自动拆卷", " ".join(first["contract_checks"]))
        self.assertNotIn("整卷", first["context"])

    def test_contract_roll_line_note_is_not_a_global_instruction(self):
        rows = self.rows(note="此款300米一卷")
        rows.append([2, "", "蓝", 600, 1, 600])
        first, second = extract(rows, "material")
        self.assertIn("此款300米一卷", first["context"])
        self.assertNotIn("整卷", second["context"])
        rows.append(["包装按300米一卷"])
        first, second = extract(rows, "material")
        self.assertIn("2 整卷", second["context"])
        rows[13].append("200m/卷")
        self.refused(rows)
