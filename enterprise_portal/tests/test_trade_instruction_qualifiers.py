"""A free-form colour slot must not turn qualifications into workshop instructions."""
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import extract
from enterprise_portal.trade_terms import describe, draft
from . import test_trade_handoff as workflow


class RibbonQualifierTests(SimpleTestCase):
    def test_trade_process_or_dimension_in_colour_slot_requires_review(self):
        for phrase in ("NO WIRE", "RED WITHOUT WIRE", "RED WIRE EDGE NOT REQUIRED",
                       "RED WIRE OPTIONAL", "RED UNWIRED", "RED OR SATIN", "RED WIDTH TBD",
                       "RED APPROX", "RED TO BE CONFIRMED", "RED PENDING APPROVAL",
                       "RED MAYBE", "OR YD RED", "RED INCHES", "RED ＴＢＣ"):
            with self.subTest(phrase=phrase):
                text = f"Satin wire edge ribbon 3.50m {phrase}/25.00mm"
                self.assertIsNone(describe(text))
                initial, notes = draft(text, "R/RED", "one piece per carton")
                self.assertEqual(initial, {"request": text + "\none piece per carton", "customer_part": "R/RED"})
                self.assertIn("核对原文", " ".join(notes))
                self.assertIn("每箱 1 件", " ".join(notes))

    def test_trade_mixed_fraction_and_quotes_are_verbatim_and_never_converted(self):
        for width in ('1 1/2"', "1-1/2 IN", "1½″", "1 ⅜ in", "1/2 CM", "25MM or 38MM", "25MM ±1mm"):
            with self.subTest(width=width):
                text = f"ORGANZA WIRE EDGE RIBBON 10YD RED/{width}"
                result, notes = draft(text, 'A-01/RED', 'maybe 12 rolls per carton')
                self.assertEqual(result["request"], text + "\nmaybe 12 rolls per carton")
                self.assertNotIn("spec", result)
                self.assertNotIn("每箱 12", " ".join(notes))

    def test_trade_clear_shades_keep_numbers_and_units_without_substring_matching(self):
        for shade in ("ORANGE", "SNOW WHITE", "BLUSH PINK", "OFF WHITE", "RED", "TURQUOISE"):
            with self.subTest(shade=shade):
                text = f"ORGANZA WIRE EDGE RIBBON 10.50YD {shade}/25.00MM"
                reading = describe(text)
                self.assertEqual(reading["metres"], Decimal("9.6012"))
                result, notes = draft(text, "X/BLK", "")
                self.assertEqual(result["spec"], "雪纱布拷边+加铁线边，带宽 25.00 毫米，每卷 10.50 码")
                self.assertEqual(result["request"], text)
                if shade == "RED":
                    self.assertIn("颜色与描述不一致", " ".join(notes))

    def test_trade_sheet_flags_only_the_qualified_row_and_preserves_the_source(self):
        rows = [[] for _ in range(12)]
        rows[11] = ["", "产品编号"] + [""] * 10 + ["装箱率"]
        for code, shade in (("A", "RED NO WIRE"), ("B", "ORANGE")):
            rows.append(["", code, f"SATIN WIRE EDGE RIBBON 3M {shade}/25MM", "", "色丁",
                         "", "", shade, "", "", "", 100, 10])
        disputed, clear = extract(rows, "design")
        self.assertEqual(disputed["values"]["request"], rows[12][2])
        self.assertNotIn("加铁线边", disputed["context"])
        self.assertIn("核对原文", disputed["context"])
        self.assertIn("英文试译（待核对）", clear["context"])
        self.assertIn("带宽 25 毫米，每卷 3 米", clear["context"])


class RibbonQualifierFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def test_trade_owner_preview_never_records_a_contradiction_as_an_approved_spec(self):
        client, csrf = self.verified_client()
        order = TradeOrder.objects.create(owner=self.owner, number="R23", customer="模拟",
                                          currency="USD", due=workflow.day(5))
        revision = order.revision
        url = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=design"
        for text in ("SATIN WIRE EDGE RIBBON 3YD RED NO WIRE/25MM",
                     "SATIN WIRE EDGE RIBBON 3YD RED WIDTH TBD/25MM",
                     'SATIN WIRE EDGE RIBBON 3YD RED/1 1/2"'):
            with self.subTest(text=text):
                payload = dict(csrfmiddlewaretoken=csrf, action="read_terms", revision=revision,
                               description=text, part_code="R/RED", packing="2 rolls per carton.")
                page = client.post(url, payload)
                self.assertContains(page, "每箱 2 卷")
                self.assertEqual(page.context["term_source"], [text, "R/RED", payload["packing"]])
                initial = page.context["form"].initial
                self.assertEqual(initial["request"], text + "\n" + payload["packing"])
                self.assertEqual(initial["customer_part"], "R/RED")
                for field in ("spec", "width", "length", "color", "per_box", "qty", "sample"):
                    self.assertNotIn(field, initial)
                self.assertNotContains(page, "加铁线边")
        self.assertContains(client.post(url, dict(payload, revision=revision - 1)), "本单已更新")
        order.refresh_from_db()
        self.assertEqual(order.revision, revision)
        self.assertFalse(order.steps.exists())
