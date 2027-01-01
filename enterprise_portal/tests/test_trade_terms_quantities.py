from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_terms import check_rows, describe, draft
from . import test_trade_handoff as workflow


class QuantityTextTests(SimpleTestCase):
    def test_quantity_unsafe_digits_never_form_a_spec_or_carton_count(self):
        for raw in ("10²", "2₅", "1②", "⑩", "1½", "1𝟚", "20³", "10^2", "1,000", "10e2", "1 02", "10⁻²"):
            with self.subTest(raw=raw):
                description = f"SATIN WIRE EDGE RIBBON {raw}M RED / 25MM"
                packing = f"{raw} ROLLS PER CARTON."
                self.assertIsNone(describe(description))
                self.assertIsNone(describe(f"SATIN WIRE EDGE RIBBON 10M RED / {raw}MM"))
                result, notes = draft(description, "A/RED", packing)
                self.assertEqual(result, dict(customer_part="A/RED", request=description + "\n" + packing))
                self.assertNotIn("包装试译", "".join(notes))
                row = dict(values={"request": description}, context="原文")
                check_rows([row])
                self.assertEqual(row, dict(values={"request": description}, context="原文"))

    def test_quantity_width_decimal_yards_and_independent_fields(self):
        raw = "Ｓａｔｉｎ　ＷＩＲＥ ＥＤＧＥ ＲＩＢＢＯＮ １０．５ＹＤ　ＲＥＤ ／ ２５ＭＭ"
        self.assertEqual(describe(raw)["metres"], Decimal("9.6012"))
        self.assertEqual(describe(raw.replace("ＭＭ", "㎜"))["width"], Decimal(25))
        valid_pack = "１０ ＲＯＬＬＳ ＰＥＲ ＣＡＲＴＯＮ．"
        result, notes = draft(raw, "A/BLK", valid_pack)
        self.assertIn("每卷 10.5 码", result["spec"])
        self.assertEqual(result["request"], raw + "\n" + valid_pack)
        self.assertIn("每箱 10 卷", "".join(notes))
        self.assertIn("颜色与描述不一致", "".join(notes))
        self.assertNotIn("per_box", result)
        invalid, notes = draft(raw.replace("１０", "10²"), "", "one piece per carton")
        self.assertNotIn("spec", invalid)
        self.assertIn("每箱 1 件", "".join(notes))
        valid, notes = draft("organza wire edge ribbon 10m red / 25mm", "", "10² pcs per carton.")
        self.assertIn("每卷 10 米", valid["spec"])
        self.assertNotIn("包装试译", "".join(notes))


class QuantityTextFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def test_quantity_preview_preserves_source_and_never_writes(self):
        client, csrf = self.verified_client()
        order = TradeOrder.objects.create(owner=self.owner, number="Terms", customer="模拟",
                                          currency="USD", due=workflow.day(5))
        revision = order.revision
        url = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=design"
        payload = dict(csrfmiddlewaretoken=csrf, revision=revision, action="read_terms", part_code="A/RED",
                       description="SATIN WIRE EDGE RIBBON 10²M RED / 25MM", packing="10² ROLLS PER CARTON.")
        page = client.post(url, payload)
        self.assertContains(page, "请人工核对箱规")
        self.assertNotContains(page, "每箱 102 卷")
        initial = page.context["form"].initial
        self.assertEqual(initial["request"], payload["description"] + "\n" + payload["packing"])
        self.assertNotIn("spec", initial)
        safe = client.post(url, dict(payload, description=payload["description"].replace("10²", "１０"),
                                     packing="１２ pcs per carton"))
        self.assertContains(safe, "每卷 10 米")
        self.assertContains(safe, "每箱 12 件")
        order.refresh_from_db()
        self.assertEqual(order.revision, revision)
        self.assertFalse(order.steps.exists())
