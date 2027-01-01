from decimal import Decimal as D
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from enterprise_portal.trade_attributes import confirm_attributes
from enterprise_portal.trade_bom import bill_trial
from enterprise_portal.trade_forms import step_form
from enterprise_portal.trade_units import compare_yard_price, in_metres, roll_dimensions, roll_length, split_rolls


class TradeUnitTests(SimpleTestCase):
    def offer(self, unit, **changes):
        data = dict(item="A", vendor="测试", position="备选", reference="模拟", unit=unit,
                    price="96", tax="含税含运", moq="10", need="10", lead="2", quality="稳定", priority="价格")
        form = step_form("offer", {"item": [("A", "A")]}, data | changes)
        self.assertTrue(form.is_valid(), form.errors)
        result = compare_yard_price(form.cleaned_data)
        self.assertEqual(form.cleaned_data["unit"], unit)
        return result

    def test_form_comparison_aliases_and_explicit_yield(self):
        for unit in ("m", "metres", "Meter", "MTRS", "米", "公尺", "Ｍ"):
            with self.subTest(unit=unit):
                self.assertEqual(self.offer(unit)["yard_price"], D("87.7824"))
        for unit in ("yd", "YDS", "yard", "Yards", "码", "碼"):
            with self.subTest(unit=unit):
                self.assertEqual(self.offer(unit)["yard_price"], D("96"))
        for unit in ("kg", "公斤", "KGS", "kilograms", "千克"):
            with self.subTest(unit=unit):
                self.assertNotIn("yard_price", self.offer(unit))
                self.assertEqual(self.offer(unit, yards_per_kg="29.5")["yard_price"], D("3.254237"))
                self.assertEqual(self.offer(unit, width_mm=50, gsm=100)["yard_price"], D("0.438912"))
        self.assertEqual(self.offer("rolls", roll_metres=300)["yard_price"], D("0.292608"))

    def test_round_half_up_only_after_exact_ratio(self):
        for unit, options in (("米", {}), ("卷", {"roll_metres": "1"}),
                              ("公斤", {"width_mm": "1000", "gsm": "1000"})):
            with self.subTest(unit=unit):
                result = self.offer(unit, price="2.000625", **options)
                self.assertEqual(result["yard_price"], D("1.829372"))
                self.assertEqual(result["landed_total"], D("20.006250"))
        self.assertEqual(self.offer("米", price="2.000624")["yard_price"], D("1.829371"))

    def test_reject_unsupported_units_or_conflicting_inputs(self):
        for unit in ("piece", "yd/kg", "yard²", "平方米", "m2", "米/码", "卷", "箱", "lb"):
            self.assertNotIn("yard_price", self.offer(unit))
        for unit, values in (("kg", dict(width_mm=50, gsm=100, yards_per_kg=2)), ("卷", dict(gsm=20)),
                             ("米", dict(roll_metres=5)), ("公斤", dict(width_mm=10)), ("码", dict(inbound=1))):
            with self.assertRaises(ValidationError):
                self.offer(unit, **values)
        self.assertNotIn("yard_price", self.offer("米", tax="不含税不含运"))
        self.assertNotIn("yard_price", self.offer("米", moq=100))

    def test_roll_labels_and_conflicting_confirmed_attribute(self):
        for text in ("10 yd/roll", "10 YDS per roll", "10 yards／卷", "１０ ＹＤＳ／卷", "10碼一卷"):
            with self.subTest(text=text):
                self.assertEqual(roll_length(text), (D("10"), "码"))
        for text in ("9.144 meters/roll", "9.144 metres per roll", "9.144m每卷", "9.144m　per roll"):
            self.assertEqual(roll_length(text), (D("9.144"), "米"))
        self.assertEqual(roll_dimensions("织带，2.5 cm × 3 YDS / 卷"), ("2.5cm", "3YDS/卷"))
        self.assertEqual(roll_dimensions("25mm x 10 yards/roll"), ("25mm", "10yards/卷"))
        with self.assertRaises(ValidationError):
            confirm_attributes({"length": "10 yards/roll", "roll_size": D("10"), "roll_unit": "米"})

    def test_no_guessing_from_ambiguous_data(self):
        for label in ("5m一卷；25mm x 3m/卷", "1,250mm x 25码/卷", "3yd/roll；25mm x 3m/卷",
                      "25mm x 3m；25mm x 4m/卷", "25mm × 4m", "25mm × 5m/箱"):
            with self.subTest(label=label):
                self.assertEqual(roll_dimensions(label), ("", ""))
        for label in ("10m/2 rolls", "1,200yd", "10²m", "10meterſ", "0 yd", "3—5m", "12kg",
                      "3m or 4yd", "1.0000001m"):
            self.assertIsNone(roll_length(label))

    def test_purchase_workbook_distinguishes_fabrics_without_moving_quantities(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from enterprise_portal.trade_bom import purchase_draft

        order = SimpleNamespace(number="TEST", revision=1, due="2026-10-12", pk=1)
        data = dict(items={}, packs={}, materials={})
        for code, fabric in (("A", "雪纱"), ("B", "色丁"), ("C", "=1+2")):
            data["items"][code] = SimpleNamespace(details=dict(
                name="带", color="蓝", qty=13, per_box=12, width_mm="25", fabric=fabric,
                length="5码/卷" if code != "C" else ""))
        rules = dict(style_codes=[], per_bag=8, tubes=1, discs=2, roll_labels=1, box_labels=1, raw_extra=3)
        trial = bill_trial(data, rules)
        book = load_workbook(BytesIO(purchase_draft(order, data, trial).content))
        detail = [r for r in book["采购需求草稿"].values if r[3] == "主料"]
        totals = list(book["主料汇总"].values)[1:]
        self.assertEqual([r[2] for r in detail], ["A", "B", "C"])
        self.assertEqual([r[3] for r in totals], ["A", "B", "C"])
        for row, summary, fabric in zip(detail, totals, ("雪纱", "色丁", "=1+2")):
            self.assertIn(fabric, row[4])
            self.assertIn(fabric, summary[0])
            self.assertEqual(row[5], summary[4])
        self.assertEqual([r[5] for r in totals], [66.95, 66.95, "待核对"])
        self.assertFalse(any(c.data_type == "f" for sheet in book for row in sheet for c in row))

    def test_bom_does_not_hide_or_double_count_overage_and_tails(self):
        item = SimpleNamespace(details=dict(name="示例", color="红", qty=10, per_box=4, length="10 yards/roll"))
        data = dict(items={"A": item}, packs={})
        rules = dict(style_codes=[], per_bag=0, tubes=1, discs=0, roll_labels=0, box_labels=1)
        result = bill_trial(data, rules | dict(raw_extra=D("3")))
        self.assertEqual(result["totals"]["net"], D("91.44"))
        self.assertEqual(result["totals"]["gross"], D("94.1832"))
        self.assertEqual(result["raw"][0]["yards"], D("103"))
        self.assertEqual(bill_trial(data, rules | dict(raw_extra=0))["totals"]["gross"], D("91.44"))
        self.assertEqual(split_rolls(in_metres(D("70827"), "码"), D("300")), (215, D("264.2088")))
        self.assertEqual(split_rolls(in_metres(D("100"), "码"), D("9.144")), (10, D("0")))
