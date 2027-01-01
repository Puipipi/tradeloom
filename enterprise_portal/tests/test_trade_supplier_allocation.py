"""Do not resolve conflicting inputs by booking or matching the last submitted value."""
from django.db import transaction
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_incoming_integrity as incoming
from .test_trade_handoff import day


class SupplierAllocationInputTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(incoming.IncomingIntegrityTests.setUpTestData.__func__)
    verified_client = incoming.IncomingIntegrityTests.verified_client
    order = incoming.IncomingIntegrityTests.order
    records = incoming.IncomingIntegrityTests.records

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a, self.b = self.order("A"), self.order("B")

    @transaction.atomic
    def denied(self, url, fields):
        before = self.records()
        response = self.client.post(url, {"revision": 0, **fields, "csrfmiddlewaretoken": self.csrf})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.records(), before)

    def test_expense_does_not_take_the_last_order_amount_or_reference(self):
        url = f"{self.shipping}?order={self.a.pk}&tab=payment"
        fields = dict(direction="实际支出", amount="24.000001", day=day(), ref="Out-A", note="synthetic")
        for key, value in [("amount", ["15", "24.000001"]), ("ref", ["Out-B", "Out-A"]),
                           ("revision", ["1", "0"]), ("currency", ["USD", "CNY"]),
                           ("expense_lines", ["15 劳务", "24.000001 货代"])]:
            with self.subTest(key=key):
                self.denied(url, {**fields, key: value})
        self.denied(url + f"&order={self.b.pk}", fields)

    def test_supplier_match_cannot_choose_between_two_payments_bills_or_amounts(self):
        order = self.order("FX", "USD")
        url = f"{self.shipping}?order={order.pk}&tab=payable"
        for key in ("1", "2"):
            order.steps.create(actor=self.owner, kind="payable", details=dict(
                purchase_group=key, purchase="PO-" + key, vendor="Demo", lines={"M": "1"},
                total_cny="100", advance="0", credit_days=10))
        first, second = [order.steps.create(actor=self.owner, kind="payment", details=dict(
            direction="实际支出", amount="5", ref=ref, day=str(day()), note="synthetic"))
            for ref in ("Out-1", "Out-2")]
        fields = dict(action="settle", transaction_ref=first.pk, target_bill="1", amount_cny="35", basis="synthetic")
        for key, value in [("transaction_ref", [first.pk, second.pk]), ("target_bill", ["1", "2"]),
                           ("amount_cny", ["35", "38"]), ("revision", ["1", "0"]),
                           ("currency", ["CNY", "USD"])]:
            with self.subTest(key=key):
                self.denied(url, {**fields, key: value})
