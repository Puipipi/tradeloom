from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from enterprise_portal.trade_forms import SECTIONS
from enterprise_portal.trade_sheets import extract


class SheetPrefillTests(SimpleTestCase):
    def test_ribbon_phrases_review_only(self):
        from enterprise_portal.trade_terms import check_rows, describe
        self.assertIsNone(describe("NOT SATIN WIRE EDGE RIBBON 3M GREEN/25MM"))
        self.assertIsNone(describe("SATIN WIRE EDGE RIBBON 3M GREEN/25MM or 63MM"))
        self.assertIsNone(describe("SATIN WIRE EDGE RIBBON 0M GREEN/25MM"))
        rows = [dict(values=dict(request=f"{cloth} wire edge ribbon 3yd\nTurquoise/25MM",
                                name=f"{base}；2.5cm × {length}/卷",color=f"111 TURQUOISE · {color}"),context="")
                for cloth,base,length,color in (("SATIN","色丁","3码","土耳其蓝"),("ORGANZA","雪纱","3m","宝石蓝"))]
        before = [r["values"].copy() for r in rows]
        check_rows(rows)
        self.assertEqual([r["values"] for r in rows],before)
        self.assertNotIn("尺寸不同",rows[0]["context"])
        self.assertIn("尺寸不同",rows[1]["context"])
        for row in rows:
            self.assertIn("对应多个中文色名",row["context"])
            self.assertIn("带宽 25 毫米，每卷 3 码",row["context"])
    def test_bad_fair_values_are_not_prefilled_or_replaced_by_inferred_prices(self):
        rows = [[None] * 28 for _ in range(5)]
        rows[2][3], rows[2][13] = "产品描述", "装箱率"
        for n in (3, 4):
            rows[n][1], rows[n][3], rows[n][21] = f"SKU{n}", "织带", 99
        rows[3][5], rows[3][13], rows[3][27] = "#DIV/0!", 0, 2
        rows[4][5], rows[4][13], rows[4][27] = 1.5, 12, "#N/A"
        a, b = extract(rows, "design")
        self.assertNotIn("per_box", a["values"])
        self.assertIn("N4", a["context"])
        self.assertEqual(b["values"]["per_box"], "12")
        a, b = extract(rows, "cost")
        self.assertEqual(a["values"], {"item": "SKU3", "usage": "2"})
        self.assertIn("F4", a["context"])
        self.assertEqual(b["values"], {"item": "SKU4", "old": "1.5"})
        self.assertIn("AB5", b["context"])
        rows[3][27], rows[4][5] = 0, "#REF!"
        with self.assertRaisesMessage(ValidationError, "没有可带入的历史价或用量"):
            extract(rows, "cost")

    def test_expo_recognizes_process_hints_even_when_no_cost_cell_can_be_used(self):
        from enterprise_portal.trade_process_fees import fee_hints
        self.assertEqual(fee_hints("多色丝印＋０.０６，定位印+0.03拷边带"), [("多色丝印","0.06"),("定位印","0.03")])
        self.assertEqual(fee_hints("植绒+1.2345678 烫金+5% 丝印+1,000 加铁丝边+5e2"), [])
        rows = [[None] * 28 for _ in range(5)]
        rows[2][3], rows[2][13] = "产品描述", "装箱率"
        rows[3][1],rows[3][3],rows[3][5] = "原价", "单色带", "1.23"
        rows[4][1],rows[4][3] = "新款", "定位印+0.03拷边带"
        record, = extract(rows, "cost")
        self.assertEqual(record["process_hints"], [(5, "新款", "定位印", "0.03")])
        self.assertEqual(record["values"], {"item":"原价", "old":"1.23"})
        rows[3][5] = None
        with self.assertRaisesMessage(ValidationError, "没有可带入的历史价或用量"):
            extract(rows, "cost")

    def test_expo_flags_variants_and_autofill_but_keeps_source_ids_in_preview(self):
        rows = [[None] * 28 for _ in range(10)]
        rows[2][3], rows[2][13] = "产品描述", "装箱率"
        for row, code in zip(rows[3:], ("X01", "Ｘ01", "RLX2618", "RLX2619", "RLX26110", "RLX26111", "RLX26112")):
            row[1] = code
        for r in rows[3:-1]:
            r[3], r[4], r[5] = "织带", "6.3", "1.55"
        rows[4][4] = "5"
        for tab in ("design", "cost"):
            result = extract(rows, tab)
            self.assertEqual(len(result), 6)
            self.assertEqual([r["values"].get("item") for r in result], [None,None,"RLX2618","RLX2619",None,None])
            self.assertIn("带宽 5", result[0]["code_checks"][0])
            self.assertIn("第 8 至 10 行", result[0]["code_checks"][1])
            self.assertIn("RLX26110", dict(result[4]["display"]).values())
            self.assertEqual(rows[7][1], "RLX26110")
        rows[8][1] = "RLX26121"
        self.assertEqual(extract(rows,"design")[4]["values"]["item"], "RLX26110")

    def test_remark_gaps_do_not_renumber_or_run_into_general_terms(self):
        rows = [[None] * 7 for _ in range(12)]
        rows[11] = ["序号", "参考图片", "规格", "定单数（米）", "单价", "金额", "备注"]
        rows.extend([[1, "", "蓝", 1, 1, 1], ["Remarks:"], ["1）对色"], ["4）300 米一卷，核对产样样"],
                     ["5）包装"], ["一般条款："], ["1.其他要求"]])
        checks = extract(rows, "material")[0]["contract_checks"]
        self.assertEqual(sum("备注编号" in text for text in checks), 1)
        self.assertIn("应接第 2 条", " ".join(checks))
        self.assertIn("产前样", " ".join(checks))
        self.assertEqual(rows[15][0], "4）300 米一卷，核对产样样")

    def test_contract_rolls_split_by_line_only_with_clear_terms(self):
        rows = [[None] * 7 for _ in range(12)]
        rows[11] = ["序号", "参考图片", "规格", "定单数（码）", "单价", "金额", "备注"]
        rows.extend([[1, "", "红", 500, 1, 500], [2, "", "蓝", 500, 1, 500], ["4）300 米一卷"]])
        first, second = extract(rows, "material")
        self.assertIn("457.2 米，1 整卷 + 尾卷 157.2 米", first["context"])
        self.assertIn("2 整卷、2 个尾卷", first["contract_checks"][-1])
        rows.append(["例外款为 200米/卷"])
        first, _ = extract(rows, "material")
        self.assertIn("未自动拆卷", first["contract_checks"][-1])
        self.assertNotIn("尾卷", first["context"])
        rows.pop()
        rows[11][3] = "数量（米）"
        rows[12][3] = 600
        self.assertNotIn("尾卷", extract(rows, "material")[0]["context"])
        rows[11][3] = "数量（件）"
        self.assertNotIn("整卷", extract(rows, "material")[0]["context"])

    def test_contract_totals_never_use_a_cached_zero_for_unknown_prices(self):
        rows = [[None] * 7 for _ in range(12)]
        rows[11] = ["序号", "参考图片", "规格", "定单数（码）", "单价", "金额", "备注"]
        rows.extend([[1, "", "红", "1,200", "1.25", 1000], [2, "", "蓝", 2, "", ""],
                     ["", "", "", 1203, "合计", 0]])
        red, blue = extract(rows, "material")
        self.assertIn("数量乘单价 1500 元（与原表金额不符", red["context"])
        checks = " ".join(red["contract_checks"])
        self.assertIn("数量合计与明细不符", checks)
        self.assertIn("有 1 行需补单价", checks)
        self.assertIn("原表总额 0 不能作为结算依据", checks)
        rows[13][4] = "0"
        red, blue = extract(rows, "material")
        self.assertIn("数量乘单价 0 元（原表无可读金额", blue["context"])
        self.assertIn("按明细计算合计 1500 元", " ".join(red["contract_checks"]))
        rows[13][3] = "待确认"
        first, = extract(rows, "material")
        self.assertIn("未计入第 14 行", " ".join(first["contract_checks"]))
        self.assertNotIn("按明细计算合计", " ".join(first["contract_checks"]))

    def test_roll_dimensions_never_read_carton_sizes_as_ribbon(self):
        from enterprise_portal.trade_units import roll_length, roll_dimensions
        rows = [[] for _ in range(12)]
        rows[11] = ["", "产品编号"] + [""] * 10 + ["装箱率"]
        rows.append(["", "A", "", "", "丝带；\n2.5cm × 3yd/卷", "", "", "红", "", "", "", 151, 50, "", 44, 30])
        design, = extract(rows, "design")
        pack, = extract(rows, "pack")
        self.assertEqual([design["values"][k] for k in ("width", "length")], ["2.5cm", "3yd/卷"])
        self.assertEqual([pack["values"][k] for k in ("width", "length")], ["30", "44"])
        self.assertEqual(roll_length("3yd/卷"), (3, "码"))
        self.assertEqual(roll_length("3米一卷"), (3, "米"))
        for ambiguous in ("3米或5米", "3", "0m", "3-5码", "300mm", "1e7m"):
            self.assertIsNone(roll_length(ambiguous))
        for label in ("25mm x 3m/卷；25mm x 4m/卷", "25mm x 3m", "25mm x 0m/卷", "25mm x 1-3m/卷"):
            self.assertEqual(roll_dimensions(label), ("", ""))

    def test_material_rows_beyond_old_cutoff_and_intermediate_totals(self):
        rows = [[None] * 7 for _ in range(512)]
        rows[11] = ["序号", "参考图片", "规格", "定单数\n（米）", "单价/米", "金额", "备注"]
        rows[12] = [1, None, "红", 60, "", None, None]
        rows[19] = [None, "本页小计：", "本页", 60, 8, None, None]
        rows[20] = rows[11]
        rows[24] = [2, None, "蓝", 100, 0, 0, None]
        rows[25] = [3, None, "绿", 120, "待报价", "", None]
        rows[26] = ["总 计", None, None, 280, 3, None, None]
        rows[27] = ["交付条款", None, "付款情况", "验收后", None, None, None]
        rows[28] = ["每款请免费提供至少3%的备品"]
        rows[511] = [4, None, "白", 40, 1.5, 60, None]
        records = extract(rows, "material")
        self.assertEqual([r["number"] for r in records], [13, 25, 26, 512])
        self.assertEqual([r["values"].get("unit_price") for r in records], [None, "0", None, "1.5"])
        self.assertIn("补填", records[2]["context"])
        self.assertEqual(records[0]["values"]["unit"], "米")
        self.assertEqual(records[0]["spare_terms"], ["每款请免费提供至少3%的备品"])
        self.assertNotIn("spare_pricing", records[0]["values"])

    def test_contract_keeps_unpriced_items_and_excludes_totals(self):
        rows = [[None] * 7 for _ in range(11)]
        rows += [
            ["序号", "参考图片", "成品带宽", "定单数", "单价", None, None],
            [1, None, "25mm", 150, None, None, "待报价"],
            [2, None, "30mm", 200, 0, None, None],
            [3, None, "32mm", 100, 1.25, None, None],
            [None, None, None, 450, "合计", None, None],
            [None, None, "合 计", 450, 125, None, None],
        ]
        items = extract(rows, "material")
        self.assertEqual([r["number"] for r in items], [13, 14, 15])
        self.assertNotIn("unit_price", items[0]["values"])
        self.assertIn("补填", items[0]["context"])
        self.assertEqual(items[1]["values"]["unit_price"], "0")
        self.assertEqual(items[2]["values"]["unit_price"], "1.25")
        with self.assertRaises(ValidationError):
            SECTIONS["material"][1]["unit_price"].clean("")

    def test_print_notes_keep_continuations_and_stop_at_signatures(self):
        from enterprise_portal.trade_sheets import _mark_instructions
        lines = [" Remarks:  ", " ", "1）核对样品", "   再次跟客户确认OK后再安排。", None,
                 "2) 贴标 " + "甲"*200, "审核：经手人", "内部记录"]
        notes = _mark_instructions([[] for _ in range(12)]+[[None, s] for s in lines])[1]
        self.assertEqual(notes, [lines[2], lines[3].strip(), lines[5]])

    def test_printed_marks_must_match_each_style_and_tail(self):
        rows = [[None] * 22 for _ in range(18)]
        rows[11][1], rows[11][8], rows[11][12] = "产品编号", "参考颜色图片", "装箱率"
        rows[12][1], rows[12][7], rows[12][8], rows[12][11:13] = "A", "WHITE", "白色", [400, 200]
        rows[13][1], rows[13][7], rows[13][11:13] = "B", "AQUA", [250, 120]
        rows[14][1], rows[14][9] = "正唛：长边", "侧唛：短边"
        rows[15][1], rows[16][9] = "QUANTITY:   200 EACH", "QTY.: 200 EACH"
        rows[17][1] = "包装如图所示"
        for tab in ("design", "pack"):
            first, last = extract(rows, tab)
            self.assertNotIn("不能照抄", first["context"])
            self.assertEqual(first["packing_notes"], ["包装如图所示"])
            for text in ("缺中文颜色", "正唛写了 200 件", "侧唛写了 200 件", "尾箱 10 件"):
                self.assertIn(text, last["context"])
        self.assertEqual(extract(rows, "design")[0]["values"]["color"], "WHITE · 白色")
        self.assertEqual(extract(rows, "design")[1]["values"]["color"], "AQUA")

    def test_labor_seconds_fit_the_actual_form(self):
        rows = [[None] * 4 for _ in range(23)]
        rows[0][1] = "工时分析"
        for n, seconds in [(5, 8.583333333333334), (14, 6.666666666666667), (23, 9.6)]:
            rows[n-1][3] = seconds
        items = extract(rows, "labor")
        self.assertEqual([r["values"]["seconds"] for r in items], ["8.583333", "6.666667", "9.6"])
        for row in items:
            SECTIONS["labor"][1]["seconds"].clean(row["values"]["seconds"])

    def test_usage_drops_spreadsheet_noise_without_rounding_prices_or_ids(self):
        rows = [[None] * 28 for _ in range(4)]
        rows[2][3], rows[2][13] = "产品描述", "装箱率"
        rows[3][1], rows[3][3], rows[3][5], rows[3][27] = "0003", "织带", 1.234567, 27.500000000000004
        values = extract(rows, "cost")[0]["values"]
        self.assertEqual(values["usage"], "27.5")
        self.assertEqual(values["old"], "1.234567")
        SECTIONS["cost"][1]["usage"].clean(values["usage"])
        self.assertEqual(extract(rows, "design")[0]["values"]["item"], "0003")
