"""Incoming funds only, exercised through verified synthetic owner requests."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class IncomingIntegrityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a = self.order("A")
        self.b = self.order("B")
        self.usd = self.order("D", "USD")

    def order(self, number, currency="CNY"):
        order = TradeOrder.objects.create(owner=self.owner, customer="模拟甲", number=number, currency=currency,
                                          due=flow.day(10))
        order.steps.create(actor=self.owner, kind="contract",
                           details=dict(amount="100", deposit="0", balance_date=str(flow.day(7))))
        return order

    def url(self, order):
        return f"{self.shipping}?order={order.pk}&tab=payment"

    def receipt(self, **overrides):
        fields = dict(direction="客户到账", amount="60", receipt_total="100", ref="Demo-Ref",
                      day=str(flow.day()), note="模拟", revision="0", csrfmiddlewaretoken=self.csrf)
        return {**fields, **overrides}

    def records(self):
        return (list(TradeOrder.objects.order_by("pk").values()), list(TradeStep.objects.order_by("pk").values()))

    def test_equal_total_across_four_orders_then_one_millionth_over(self):
        amounts = ("33.333333", "33.333333", "33.333333", "0.000001")
        orders = (self.a, self.b, self.order("C"), self.order("E"))
        expected = Decimal("100")
        for order, value in zip(orders, amounts):
            page = self.client.post(self.url(order), self.receipt(amount=value))
            self.assertEqual(page.status_code, 302)
            saved = order.steps.get(kind="payment").details
            self.assertEqual(Decimal(saved["amount"]), Decimal(value))
            expected -= Decimal(value)
            self.assertIn(f"{expected:f} CNY", saved["result"])
            self.assertEqual(state(order)["paid"], Decimal(value))
        self.assertEqual(expected, 0)
        extra = self.order("F")
        before = self.records()
        page = self.client.post(self.url(extra), self.receipt(amount="0.000001", ref="demo-ref"))
        self.assertContains(page, "超过整笔")
        self.assertEqual(self.records(), before)

    def test_second_tab_must_recheck_revision_reference_total_and_currency(self):
        second, token = self.verified_client(self.owner)
        for order in (self.a, self.b, self.usd):
            self.assertEqual(second.get(self.url(order)).status_code, 200)
        data = self.receipt()
        self.assertEqual(self.client.post(self.url(self.a), data).status_code, 302)
        before = self.records()
        for order, reason, changes in (
            (self.a, "本单已更新", {}),
            (self.a, "该流水号已登记", {"revision": 1, "ref": " DEMO-REF "}),
            (self.b, "超过整笔", {"amount": "40.000001"}),
            (self.b, "与首笔不一致", {"receipt_total": "120"}),
            (self.usd, "与首笔不一致", {"amount": "40"}),
        ):
            with self.subTest(order=order.number, reason=reason):
                page = second.post(self.url(order), self.receipt(csrfmiddlewaretoken=token, **changes))
                self.assertContains(page, reason)
                self.assertEqual(self.records(), before)
        accepted = second.post(self.url(self.b), self.receipt(csrfmiddlewaretoken=token, amount=40))
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(state(self.b)["paid"], 40)
        self.assertEqual(state(self.usd)["paid"], 0)

    def test_repeated_bank_reference_or_amount_cannot_choose_the_last_value(self):
        self.assertEqual(self.client.post(self.url(self.a), self.receipt()).status_code, 302)
        for key, values in (("ref", ["Demo-Ref", "Unused"]), ("amount", ["40.000001", "1"]),
                            ("receipt_total", ["200", "100"]), ("day", [str(flow.day(-1)), str(flow.day())]),
                            ("direction", ["客户退款", "客户到账"]), ("direction", ["客户到账", "实际支出"]),
                            ("note", ["凭据甲", "凭据乙"])):
            with self.subTest(field=key, values=values):
                target = self.order("T-" + key + values[0])
                before = self.records()
                fields = self.receipt(amount="1", ref="demo-ref")
                fields[key] = values
                if key == "direction" and values[-1] == "实际支出":
                    fields["receipt_total"] = ""
                    fields["ref"] = "Unused-out"
                page = self.client.post(self.url(target), fields)
                self.assertEqual(self.records(), before)
                self.assertEqual(page.status_code, 403)

    def test_ambiguous_order_or_contradictory_currency_never_redirects_incoming_money(self):
        for index, changes in enumerate(({}, {}, {"currency": "CNY"}, {"currency": ["CNY", "USD"]})):
            with self.subTest(changes=changes):
                target = self.order(f"FX-{index}", "USD")
                url = self.url(target)
                if index == 0:
                    url = self.url(self.a) + f"&order={target.pk}"
                elif index == 1:
                    url = f"{self.shipping}?order={target.pk}&tab=pack&tab=payment"
                before = self.records()
                page = self.client.post(url, self.receipt(ref=f"Synthetic-{index}", **changes))
                self.assertEqual(self.records(), before)
                self.assertEqual(page.status_code, 403)
        self.assertEqual(self.client.post(self.url(self.usd), self.receipt(currency="USD")).status_code, 302)
        self.assertEqual(state(self.usd)["paid"], 60)

    def test_split_is_owner_only_while_single_receipt_remains_available_by_assignment(self):
        peer, token = self.verified_client(self.other_owner)
        before = self.records()
        self.assertEqual(peer.post(self.url(self.a), self.receipt(csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(self.client.post(self.url(self.a), self.receipt(csrfmiddlewaretoken="")).status_code, 403)
        self.assertEqual(self.records(), before)
        member = get_user_model().objects.create_user(username="allocation-staff")
        TradeAssignment.objects.create(order=self.a, member=member, duty="payment")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.a.pk}&tab=payment"
        self.assertNotContains(staff.get(url), 'name="receipt_total"')
        before = self.records()
        self.assertEqual(staff.post(url, self.receipt()).status_code, 403)
        self.assertEqual(staff.post(url, self.receipt(receipt_total=["100", ""])).status_code, 403)
        self.assertEqual(self.records(), before)
        self.assertEqual(staff.post(url, self.receipt(receipt_total="")).status_code, 302)
        self.assertEqual(state(self.a)["paid"], 60)
        self.assertNotIn("receipt_total", self.a.steps.get(kind="payment").details)

    def test_equal_portions_on_two_orders_are_valid_but_cannot_be_replayed(self):
        for order in (self.a, self.b):
            data = self.receipt(ref="Portion", amount="50.000000", receipt_total="100.000000")
            self.assertEqual(self.client.post(self.url(order), data).status_code, 302)
            before = self.records()
            self.assertContains(self.client.post(self.url(order), data), "本单已更新")
            self.assertContains(self.client.post(self.url(order), dict(data, revision=1)), "已登记")
            self.assertEqual(self.records(), before)
        self.assertEqual(state(self.a)["paid"] + state(self.b)["paid"], 100)
