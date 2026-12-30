"""Process notes must have an explicit, attributable price and require owner review."""
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_process_fees import fee_hints
from enterprise_portal.trade_sheets import extract
from . import test_trade_handoff as flow


class RelayProcessNotes(SimpleTestCase):
    def test_relay_bilingual_separate_process_amounts_and_deduplication(self):
        for note, expected in (
            ("SATIN WIRE EDGE RIBBON 3M WHITE/25MM", []),
            ("雪纱布拷边+加铁线边，带宽 25 毫米，每卷 3 码", []),
            ("多色丝印＋０.０６，定位印+0.03拷边带", [("多色丝印", "0.06"), ("定位印", "0.03")]),
            ("ORGANZA RIBBON, SCREEN PRINTING +0.03, 烫金+0.05, 丝印+0.03", [("丝印", "0.03"), ("烫金", "0.05")]),
            ("多色丝印+0.06+植绒+0.04", [("多色丝印", "0.06"), ("植绒", "0.04")]),
            ("multi-color screen printing +0.06 / digital print +0.1", [("多色丝印", "0.06"), ("数码印", "0.1")]),
            ("加铁线边+0.02；wire edge+0.02", [("加铁丝边", "0.02")]),
            ("不做定位印+0.03；烫金+0.02", [("烫金", "0.02")]),
        ):
            with self.subTest(note=note):
                self.assertEqual(fee_hints(note), expected)

    def test_relay_no_negatives_fragments_or_unallocated_combination(self):
        for note in ("无需烫金+0.04", "取消 多色丝印 +0.05", "无定位印+0.05", "不加铁丝边+0.3",
                     "不做 丝印 +0.03", "no screen printing +0.01", "without digital print +0.02",
                     "non-wired edge +0.02", "silkscreen printer+0.05", "offscreen print+0.04",
                     "植绒+烫金+0.08", "丝印/定位印 +0.02", "screen print & digital print +0.5",
                     "仿烫金+0.02", "FLOCKING + 25mm", "定位印+3米/卷", "植绒+0.03-0.05",
                     "烫金+10²", "定位印+0.0③", "丝印+0.05%", "丝印+1,000", "数码印+1e5", "丝印+-0.5"):
            with self.subTest(note=note):
                self.assertEqual(fee_hints(note), [])

    def test_relay_expo_preview_retains_raw_name_and_never_primes_fees(self):
        rows = [[None] * 28 for _ in range(5)]
        rows[2][3], rows[2][13] = "产品描述", "装箱率"
        raw = "ORGANZA, DIGITAL PRINTING +0.08, 无植绒+0.05"
        rows[3][1], rows[3][3], rows[3][5] = "X01", raw, "1.25"
        rows[4][1], rows[4][3] = "X02", "不烫金+0.05"
        record, = extract(rows, "cost")
        self.assertEqual(record["process_hints"], [(4, "X01", "数码印", "0.08")])
        self.assertEqual(record["values"], {"item": "X01", "old": "1.25"})
        self.assertEqual(extract(rows, "design")[0]["values"]["name"], raw)


class RelayProcessOwner(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def test_relay_only_confirmed_owner_price_enters_cost(self):
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        pricing = flow.TradeHandoffTests.pricing_case(self)
        self.step("design", item="A", name="SATIN, screen print +0.08, 不烫金+0.1", request="模拟",
                  spec="卷带", color="红", qty=100, per_box=50, sample="样")
        page = self.client.get(self.step_url("cost"))
        self.assertContains(page, "品名提到 丝印 +0.08")
        self.assertNotContains(page, "品名提到 烫金")
        trial = dict(pricing, source="反推估价", reverse_unit="码", reverse_extra=10, target=2)
        self.step("cost", "待核实的加价", **trial)
        included = self.step("cost", **trial, fee_name_1="丝印", fee_basis_1="已含或不另计")
        self.assertEqual(Decimal(included.details["fee_total"]), 0)
        confirmed = self.step("cost", **trial, fee_name_1="丝印", fee_basis_1="每件", fee_price_1="0.03")
        self.assertEqual(Decimal(confirmed.details["fee_total"]), 3)
