"""Visibility of missing inputs on a shared shipping deadline."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from enterprise_portal.trade_readiness import readiness


class MixedReadinessTests(SimpleTestCase):
    def setUp(self):
        self.today = date(2026, 5, 7)
        self.order = SimpleNamespace(pk=17, number="EX", customer="Example",
                                     due=self.today + timedelta(days=3))
        self.plan = SimpleNamespace(details={"item": "A"}, left=1, finish=self.today + timedelta(days=1))
        self.data = dict(shipment="", items={"A": None, "B": None}, contract=True, approved=True,
                         plans={"1": self.plan},
                         materials={"a": SimpleNamespace(details={"item": "A"}, shortage=0)})

    def row(self):
        return readiness(self.order, self.data, self.today)

    def test_missing_bill_does_not_hide_a_missing_plan_or_confirm_whole_order(self):
        row = self.row()
        self.assertEqual(row["unplanned"], ["B"])
        self.assertEqual(row["ready"], ["A"])
        self.assertFalse(row["late"])
        self.assertTrue(row["urgent"])
        html = render_to_string("enterprise_portal/trade_readiness.html", {"readiness_page": [row]})
        for part in ("B · 缺物料清单", "未排工序 · B", "整单完工时间待核对", "已齐款号 · A"):
            self.assertIn(part, html)
        self.assertNotIn("影响整单交期", html)

    def test_future_delivery_for_unplanned_style_needs_review_until_planned(self):
        tomorrow = self.today + timedelta(days=1)
        self.data["materials"]["b"] = SimpleNamespace(details={
            "item": "B", "material": "Base", "arrival": tomorrow.isoformat(), "unit": "米"},
            shortage=Decimal("0.8"))
        row = self.row()
        from enterprise_portal.trade_risks import assess
        self.order.currency = "CNY"
        contract = dict(amount="30", deposit="0", balance_date=str(self.today + timedelta(days=15)))
        self.data.update(contract=contract, released=False, bank_review={"note": ""},
                         ready=False, paid=0, pending_cash=False, excess=0, obligations={}, can_release=False, phase="")
        risk = assess(self.order, self.data, self.today)
        self.assertEqual(risk["level"], 0)
        self.assertIn("整单完工时间待核对", risk["events"][0]["message"])
        self.assertNotIn("晚于交期", str(risk["events"]))
        self.assertEqual(row["finish"], tomorrow)
        self.assertTrue(row["urgent"])
        self.assertFalse(row["late"])
        self.data["plans"]["2"] = SimpleNamespace(details={"item": "B"}, left=1, finish=self.order.due)
        planned = self.row()
        self.assertFalse(planned["urgent"])
        self.assertEqual(assess(self.order, self.data, self.today)["level"], 1)
        self.assertFalse(planned["unplanned"])
        self.assertEqual(planned["finish"], self.order.due)
        self.data["plans"]["2"].finish += timedelta(days=1)
        self.assertTrue(self.row()["late"])
        self.data["shipment"] = "已出运"
        self.assertIsNone(self.row())
