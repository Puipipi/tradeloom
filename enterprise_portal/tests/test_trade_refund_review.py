"""A post-release refund review belongs to exactly one order and currency."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse

from enterprise_portal.models import TradeAssignment
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_incoming_integrity as incoming


class RefundReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(incoming.IncomingIntegrityTests.setUpTestData.__func__)
    verified_client = incoming.IncomingIntegrityTests.verified_client
    order = incoming.IncomingIntegrityTests.order
    url = incoming.IncomingIntegrityTests.url
    receipt = incoming.IncomingIntegrityTests.receipt
    records = incoming.IncomingIntegrityTests.records

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a = self.released("A")
        self.b = self.released("B")

    def released(self, number):
        order = self.order(number)
        receipt = self.receipt(amount="100", ref=number + "-in", receipt_total="")
        self.assertEqual(self.client.post(self.url(order), receipt).status_code, 302)
        order.refresh_from_db()
        order.steps.create(actor=self.owner, kind="release", details={
            "channel": "电放", "proof": "模拟", "paid_at_release": "100", "copy_ref": number, "copy_day": receipt["day"]})
        order.revision += 1
        order.save(update_fields=["revision"])
        for suffix, amount in (("first", "20.123456"), ("second", "29.876544")):
            data = self.refund(order, number + "-" + suffix, amount)
            self.assertEqual(self.client.post(self.url(order), data).status_code, 302)
            order.refresh_from_db()
        self.assertEqual(state(order)["paid"], Decimal("50"))
        return order

    def refund(self, order, ref, amount):
        return self.receipt(direction="客户退款", amount=amount, ref=ref, receipt_total="", revision=order.revision)

    def review(self, **changes):
        return dict(action="cash_review", confirmed="on", statement="模拟复核-A", received_total="50",
                    revision=self.a.revision, csrfmiddlewaretoken=self.csrf) | changes

    def test_equal_revisions_and_balances_do_not_allow_two_order_selectors(self):
        self.assertEqual(self.a.revision, self.b.revision)
        before = self.records()
        response = self.client.post(self.url(self.a) + f"&order={self.b.pk}", self.review())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.records(), before)

    def test_mixed_tabs_and_conflicting_currency_cannot_clear_pending_refunds(self):
        for suffix, extra in (("&tab=payment", {}), ("", {"currency": "USD"}), ("", {"currency": ["USD", "CNY"]})):
            with self.subTest(suffix=suffix, extra=extra), transaction.atomic():
                before = self.records()
                url = self.url(self.a).replace("tab=payment", "tab=release") if suffix else self.url(self.a)
                response = self.client.post(url + suffix, self.review(**extra))
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self.records(), before)

    def test_review_only_consumes_this_orders_pending_cash_and_reopens_on_another_refund(self):
        url = self.url(self.a)
        pending = [row.pk for row in state(self.a)["pending_cash"]]
        self.assertEqual(len(pending), 2)
        review = self.review(currency="CNY")
        self.assertEqual(self.client.post(url, review).status_code, 302)
        self.a.refresh_from_db()
        saved = self.a.steps.get(kind="cash_review")
        self.assertEqual(saved.details["payments"], pending)
        self.assertEqual(saved.actor, self.owner)
        self.assertFalse(state(self.a)["pending_cash"])
        self.assertEqual(len(state(self.b)["pending_cash"]), 2)
        before = self.records()
        self.assertContains(self.client.post(url, review), "本单已更新")
        self.assertContains(self.client.post(url, self.review()), "没有待复核")
        self.assertEqual(self.records(), before)
        self.assertEqual(self.client.post(url, self.refund(self.a, "A-third", "0.000001")).status_code, 302)
        page = self.client.get(url)
        self.assertContains(page, "1 笔待核对")
        self.assertContains(page, "模拟复核-A")
        self.assertEqual([row.details["ref"] for row in page.context["pending_cash"]], ["A-third"])
        self.assertEqual(page.context["paid"], Decimal("49.999999"))
        self.assertEqual(page.context["order_review"]["refunds"], Decimal("50.000001"))
        self.assertEqual(self.a.steps.get(kind="release").details["paid_at_release"], "100")

    def test_review_is_blocked_for_other_owner_and_assigned_payment_operator(self):
        peer, token = self.verified_client(self.other_owner)
        member = get_user_model().objects.create_user("refund-worker")
        TradeAssignment.objects.create(order=self.a, member=member, duty="payment")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.a.pk}&tab=payment"
        before = self.records()
        self.assertEqual(peer.post(self.url(self.a), self.review(csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(staff.post(url, self.review()).status_code, 403)
        self.assertEqual(self.records(), before)
