"""Synthetic history only. No migrations, bank data, corrections or live services."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal import trade_practice
from enterprise_portal.models import TradeAssignment, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_actuals import actuals
from enterprise_portal.trade_cash import forecast, receivables
from enterprise_portal.trade_forms import SECTIONS
from enterprise_portal.trade_logic import state, validate
from enterprise_portal.trade_month import month_book
from enterprise_portal.trade_order_review import order_review
from enterprise_portal.trade_payment_check import valid_payment
from enterprise_portal.trade_turnover import months
from enterprise_portal.tests import test_trade_incoming_integrity as payments


def movement(amount="100", **changes):
    return dict(direction="客户到账", day="2024-02-29", amount=amount) | changes


class PaymentShapeTests(SimpleTestCase):
    def test_posted_facts_preserve_valid_legacy_amounts_without_requiring_a_reference(self):
        for value in (1, 10.5, "1E+1", "0.000001", "999999999", Decimal("10.001")):
            self.assertTrue(valid_payment(movement(value)), value)
        for day in ("2000-01-01", "2100-12-31"):
            self.assertTrue(valid_payment(movement(day=day, direction="客户退款")))
        for value in (True, None, "", 0, "-1", "-Infinity", "NaN", "1E-7", "1E+9", "2.0000000", {}, []):
            self.assertFalse(valid_payment(movement(value)), value)
        for day in ("1999-12-31", "2101-01-01", "2024-02-30", "20240229", "2024-2-1", None):
            self.assertFalse(valid_payment(movement(day=day)), day)
        for value in ("", [], 1, None, {}, movement(direction="待核"), movement(direction=[])):
            self.assertFalse(valid_payment(value))

    def test_amount_boundaries_agree_with_the_real_payment_field(self):
        field = SECTIONS["payment"][1]["amount"]
        for raw in ("1E+1", "1E-6", "0.0000001", "999999999", "999999999.000001", "1.234567",
                    "1.0000000", "0", "-5", "NaN", "Infinity", "invalid", "9.9999999E+8"):
            try:
                field.clean(raw)
            except ValidationError:
                accepted = False
            else:
                accepted = True
            self.assertEqual(valid_payment(movement(raw)), accepted, raw)


class IncompletePaymentTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(payments.IncomingIntegrityTests.setUpTestData.__func__)
    verified_client = payments.IncomingIntegrityTests.verified_client
    order = payments.IncomingIntegrityTests.order
    url = payments.IncomingIntegrityTests.url
    receipt = payments.IncomingIntegrityTests.receipt

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")

    def add(self, order, details):
        return order.steps.create(actor=self.owner, kind="payment", details=details)

    def test_invalid_history_never_supplies_a_balance_or_a_reviewed_margin(self):
        for i, bad in enumerate((movement(day="2024-02-30"), movement(direction="待核", amount="20"),
                                 dict(day="2024-02-29", direction="客户到账"),
                                 dict(day="2024-02-29", amount="20"), movement(None, direction="客户退款"),
                                 movement("-10"), movement("NaN"), movement("1E+9"), ["payment"], "bad")):
            with self.subTest(i=i):
                order = self.order(f"SYN-{i}")
                if i:
                    self.add(order, movement("60"))
                self.add(order, bad)
                s = state(order)
                for key in ("paid", "balance", "excess", "outflow", "net"):
                    self.assertIsNone(s[key], key)
                self.assertTrue(s["payment_issue"])
                self.assertFalse(s["can_release"])
                self.assertIsNone(order_review(order, s, None))
                self.assertIn("actual_block", actuals(order, s, QueryDict()))
        self.assertEqual(list(receivables(self.owner, "CNY")), [])
        self.assertEqual(forecast(self.owner, date(2024, 2, 1), "CNY", Decimal(0), [])["periods"], [])

    def test_missing_direction_does_not_publish_a_remainder_or_imply_full_payment(self):
        order = self.order("MISSING-DIRECTION")
        self.add(order, movement("60", ref="IN"))
        self.add(order, dict(day="2024-02-29", ref="OLD", amount="20"))
        page = self.client.get(self.url(order).replace("tab=payment", "tab=release"))
        self.assertNotContains(page, "金额已核齐")
        self.assertNotContains(page, "还差 40")
        self.assertNotContains(page, "<b>None</b>")
        self.assertContains(page, "流水待核对")
        form = dict(action="forecast", currency="CNY", opening="0", expenses="", csrfmiddlewaretoken=self.csrf)
        forecast_page = self.client.post(self.shipping, form)
        self.assertContains(forecast_page, "流水待核对")
        self.assertNotContains(forecast_page, "预计无缺口")
        self.assertNotContains(forecast_page, "期末余额")
        self.assertNotContains(forecast_page, "逾期未收 40")
        other = self.order("GOOD-USD", "USD")
        self.add(other, movement("60"))
        usd = self.client.post(self.shipping, dict(form, currency="USD"))
        self.assertEqual(usd.context["cash"]["periods"][0]["income"], 40)

    def test_invalid_prior_allocation_cannot_create_extra_available_money_on_another_order(self):
        for i, amount in enumerate(("-60", None, "bad")):
            with self.subTest(amount=amount):
                previous, current = self.order(f"OLD-{i}"), self.order(f"NEW-{i}")
                fields = self.receipt(ref=f"DIST-{i}", amount="100")
                self.add(previous, movement(amount, day=fields["day"], ref=fields["ref"], receipt_total="100"))
                response = self.client.post(self.url(current), fields)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(current.steps.filter(kind="payment").exists())

    def test_valid_mixed_month_keeps_exponents_and_flags_invalid_rows(self):
        order = self.order("MONTH")
        entries = [movement("1E+1"), movement(5), movement("2", direction="客户退款"),
                   movement("1", direction="实际支出"), movement("8", day="2024-03-01"),
                   movement(day="2024-02-30"), movement("4", direction="待核"), movement(None, direction="客户退款"),
                   movement("-2"), movement("NaN"), movement("1000000000"),
                   dict(day="2024-02-28", direction="客户到账"), movement(day=None), ["bad"]]
        for i, data in enumerate(entries):
            self.add(order, dict(data, ref=f"T{i}") if isinstance(data, dict) else data)
        with self.assertNumQueries(1):
            trend = months(self.owner, date(2024, 3, 1), "CNY")
        self.assertEqual(trend["series"][-2]["amounts"], ["15", "2", "1", "12"])
        self.assertEqual(trend["series"][-1]["amounts"], ["8", "0", "0", "8"])
        self.assertEqual(trend["excluded"], 9)
        book = load_workbook(BytesIO(month_book(self.owner, "2024-02").content), data_only=True)
        self.assertIn("仅含有效流水", book["按币种汇总"]["F1"].value)
        self.assertEqual(list(book["按币种汇总"].values)[1][2:], (15, 2, 1, 12))
        self.assertEqual(list(book["支出预算核对"].values)[1][3:5], (1, 1))
        rows = list(book["收支流水"].values)
        flagged = [rows[r[6]-1][5] for r in book["核对说明"].values if r[5]=="收支流水" and "未计入" in r[2]]
        self.assertCountEqual(flagged, [f"T{i}" for i in range(5, 12)])
        self.assertEqual(order.steps.count(), len(entries)+1)

    def test_settlement_on_100_received_depends_on_a_real_calendar_day(self):
        for day in ("2024-02-29", "2024-02-30"):
            order = self.order(f"RECEIPT-{day}")
            self.add(order, movement("100", day=day, ref=day))
            settlement = dict(action="review_actuals", csrfmiddlewaretoken=self.csrf, revision=0,
                              actual_order=order.pk, actual_currency="CNY", credited=100, withheld=0, bank_extra=0,
                              bank_basis="Demo", materials=5, loss=0, labor=2, labor_basis="Demo", material_basis="Demo",
                              freight=0, other=0, expense_basis="Demo", verified="on")
            result = self.client.post(self.url(order), settlement)
            if day == "2024-02-29":
                self.assertEqual(result.context["actual_result"]["difference"], 93)
            else:
                self.assertNotContains(result, "本单结算差额")
                self.assertContains(result, "流水待核对")
                self.assertIsNone(result.context.get("actual_result"))
            self.assertEqual(order.steps.count(), 2)

    def test_order_without_ref_still_accepts_a_valid_refund(self):
        order = self.order("LEGACY")
        self.add(order, movement("1E+1"))
        post = self.receipt(ref="RET", amount="1", receipt_total="", direction="客户退款")
        self.assertEqual(self.client.post(self.url(order), post).status_code, 302)
        self.assertEqual(state(order)["paid"], 9)

    def test_direct_refund_confirmation_and_operator_posts_cannot_use_invalid_history(self):
        order = self.order("PARTIAL")
        self.add(order, movement("100", ref="IN"))
        order.steps.create(actor=self.owner, kind="release", details={"copy_ref":"SENSITIVE-COPY-321", "copy_day":"2024-02-29"})
        self.add(order, movement(None, direction="客户退款"))
        worker = get_user_model().objects.create_user(username="payment-fixture")
        TradeAssignment.objects.create(member=worker, order=order, duty="payment")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        assigned = reverse("enterprise-trade-tasks") + f"?order={order.pk}&tab=payment"
        page = staff.get(assigned)
        self.assertNotContains(page, "<b>None</b>")
        self.assertContains(page, "流水待核对")
        self.assertNotContains(page, "SENSITIVE-COPY-321")
        before = list(order.steps.values_list("pk", "details"))
        refund = self.receipt(ref="RF", amount="1", receipt_total="", direction="客户退款")
        confirm = dict(action="cash_review", revision=0, confirmed="on", received_total="100",
                       statement="Demo", csrfmiddlewaretoken=self.csrf)
        for client, url, fields in ((self.client, self.url(order), refund), (staff, assigned, refund),
                                    (self.client, self.url(order), confirm)):
            with self.subTest(action=fields.get("action"), staff=client is staff):
                response = client.post(url, fields)
                self.assertContains(response, "流水待核对")
                self.assertNotContains(response, "本单结算差额")
                self.assertEqual(list(order.steps.values_list("pk", "details")), before)
                if client is staff:
                    self.assertNotContains(response, "SENSITIVE-COPY-321")
        order.refresh_from_db()
        self.assertEqual(order.revision, 0)

    def ready_order(self):
        demo = trade_practice._Example()
        order = TradeOrder.objects.create(owner=self.owner, number="DIRECT", customer="Demo",
                                          currency="CNY", due=demo.due)

        def post(kind, **fields):
            details = validate(demo, fields, kind, demo.snapshot)
            row = order.steps.create(actor=self.owner, kind=kind, details=details)
            demo._rows.append(row)
            demo.snapshot = state(demo)
            return row

        with patch.object(trade_practice, "_Example", return_value=demo), patch.object(demo, "add", post):
            trade_practice.calculation(dict(qty="120", vendor="2", margin="20"), stage="paid")
        self.assertTrue(state(order)["can_release"])
        return order

    def release(self, order):
        return self.client.post(self.url(order).replace("tab=payment", "tab=release"), dict(
            revision=order.revision, csrfmiddlewaretoken=self.csrf, channel="电放", proof="Demo", confirm="on"))

    def test_clean_ledger_can_release_once(self):
        order = self.ready_order()
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, order)
        self.assertEqual(self.release(order).status_code, 302)
        self.assertEqual(order.steps.filter(kind="release").count(), 1)
        self.assertTrue(state(order)["released"])
        self.release(order)
        self.assertEqual(order.steps.filter(kind="release").count(), 1)

    def test_bad_day_blocks_direct_release_of_otherwise_ready_order(self):
        order = self.ready_order()
        self.add(order, movement("100", day="2024-02-30", direction="实际支出"))
        response = self.release(order)
        self.assertFalse(order.steps.filter(kind="release").exists())
        self.assertFalse(state(order)["can_release"])
        self.assertContains(response, "流水待核对")
        self.assertNotContains(response, "金额已核齐")
        order.refresh_from_db()
        self.assertEqual(order.revision, 0)
