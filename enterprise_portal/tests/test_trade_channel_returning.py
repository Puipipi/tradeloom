"""Acquisition trials through the owner's existing order and report forms."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_handoff as flow


class ReturningBuyerChannelTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.ops + "?report=channels"

    def _start(self, number, buyer):
        response = self.client.post(self.ops, dict(
            number=number, customer=buyer, currency="CNY", due=flow.day(15), csrfmiddlewaretoken=self.csrf,
        ))
        self.assertEqual(response.status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner, number=number)

    def _follow(self, channel, stage, **kwargs):
        return self.step("lead", channel=channel, segment="批发商", source="Synthetic visit",
                         stage=stage, next_date=flow.day(2), action="Synthetic review", **kwargs)

    def test_confirmed_customer_links_survive_aliases_and_merges_without_reassigning_the_channel(self):
        a, b, c = [Customer.objects.create(display_name=n) for n in ("A", "B", "C")]
        for name, customer in (("One", a), ("Another", b), ("One", c)):
            self._start("R-" + customer.display_name, name)
            page = self.client.get(self.step_url("lead"))
            self.assertContains(page, "获客统计用的客户档案")
            self._follow("展会", "已联系", buyer_record=customer.pk)
            self._follow("当地搜索", "等回复")
            self._sign()
        self.assertEqual(self._report()[1]["acquired"], 3)
        a.merged_into = b
        a.save()
        b.merged_into = c
        b.save()
        result = self._report()[1]
        self.assertEqual((result["acquired"], result["cost"]), (1, Decimal("120")))
        self.assertEqual(result["rows"][0]["converted"], 3)

    def test_unconfirmed_or_late_binding_cannot_change_a_signed_order(self):
        active = Customer.objects.create(display_name="Same")
        retired = Customer.objects.create(display_name="Former", merged_into=active)
        self._start("R-4", "Synthetic label")
        page = self.client.get(self.step_url("lead"))
        self.assertNotContains(page, "Former")
        self.assertFalse(page.context["form"]["buyer_record"].value())
        message = "请在签约前选择有效的客户档案"
        self._follow("展会", "已联系", buyer_record=retired.pk, reject=message)
        self._follow("展会", "已联系", buyer_record="unverified", reject=message)
        self._follow("展会", "等回复")
        self._sign()
        self._follow("转介绍", "已联系", buyer_record=active.pk, reject=message)
        self.assertEqual(self._report()[1]["acquired"], 1)

    def test_wrong_profile_can_be_cleared_before_contract_and_remains_in_history(self):
        record = Customer.objects.create(display_name="Specific company")
        for number in ("U-1", "U-2"):
            self._start(number, number)
            self._follow("展会", "已联系", buyer_record=record.pk)
            page = self.client.get(self.step_url("lead"))
            self.assertContains(page, "登记时的获客统计选择")
            self.assertContains(page, "取消关联")
            if number == "U-2":
                self._follow("展会", "已联系", buyer_record="unlink")
            self._sign()
        self.assertEqual(self._report()[1]["acquired"], 2)

    def _sign(self):
        self.step("contract", contract=self.order.number, amount=800, deposit=0,
                  balance_date=flow.day(10), terms="Synthetic contract")

    def _report(self):
        page = self.client.post(self.url, dict(
            start=flow.day(), end=flow.day(), channel="展会", spend="120", contribution="",
            csrfmiddlewaretoken=self.csrf,
        ))
        self.assertEqual(page.status_code, 200)
        return page, page.context["channel_report"]

    def test_maintenance_stage_keeps_the_conversion_but_excludes_the_returning_buyer_from_cac(self):
        self._start("FAIR-1", "Synthetic repeat")
        self._follow("展会", "老客维护")
        self._sign()
        self._start("FAIR-2", "Synthetic first")
        self._follow("展会", "已联系")
        self._sign()
        page, result = self._report()
        self.assertEqual((result["acquired"], result["cost"]), (1, Decimal("120.00")))
        self.assertEqual(result["rows"], [dict(name="展会", inquiries=2, converted=2, new=1, rate=100)])
        self.assertContains(page, "每家新客花费 120.00 元")
        self.assertNotIn("profit", result)
        self.assertNotIn("roi", result)
        self.assertNotContains(page, "扣除获客费用后剩余")
        self.assertNotContains(page, "净回报")

    def test_returning_customer_mark_before_signing_never_moves_the_first_channel(self):
        self._start("FAIR-3", "Synthetic known")
        self._follow("展会", "等回复")
        self._follow("老客户", "已联系")
        self._sign()
        self._start("FAIR-4", "Synthetic returning")
        self._follow("展会", "已联系")
        self._follow("转介绍", "老客维护")
        self._sign()
        page, result = self._report()
        self.assertEqual((result["acquired"], result["cost"]), (0, None))
        self.assertEqual(result["rows"], [dict(name="展会", inquiries=2, converted=2, new=0, rate=100)])
        self.assertContains(page, "没有新客，无法计算单客成本")

    def test_later_maintenance_or_pause_never_rewrites_a_first_sale_or_adds_another_buyer(self):
        self._start("FAIR-5", "Synthetic Group")
        self._follow("展会", "已联系")
        self._sign()
        self._follow("老客户", "老客维护")
        paused = self._follow("转介绍", "暂停")
        self.assertIsNone(paused.details["next_date"])
        self._start("FAIR-6", "ＳYNTHETIC   group")
        self._follow("转介绍", "已联系")
        self._sign()
        _, result = self._report()
        rows = {row["name"]: row for row in result["rows"]}
        self.assertEqual(rows["展会"], dict(name="展会", inquiries=1, converted=1, new=1, rate=100))
        self.assertEqual(rows["转介绍"], dict(name="转介绍", inquiries=1, converted=1, new=0, rate=100))
        self.assertEqual((result["acquired"], result["cost"]), (1, Decimal("120.00")))

    def test_historical_split_keeps_distinct_customer_links_and_order_balances(self):
        from enterprise_portal.trade_cash import receivables
        from enterprise_portal.trade_logic import state
        from enterprise_portal.trade_turnover import months

        # Replay recorded allocations only. A reporting link is not proof of who paid.
        orders = []
        for i, amount in enumerate(("37.125", "62.875")):
            buyer = Customer.objects.create(display_name="Same")
            self._start("Saved-" + str(i), "Same")
            self._follow("展会", "已联系", buyer_record=buyer.pk)
            self.step("contract", contract=self.order.number, amount=100, deposit=0,
                      balance_date=flow.day(10), terms="Fixture")
            self.order.steps.create(actor=self.owner, kind="payment", details=dict(
                direction="客户到账", ref="Saved", day=str(flow.day()), amount=amount, receipt_total="100"))
            orders.append(self.order)
        a, b = orders
        a.steps.create(actor=self.owner, kind="payment", details=dict(
            direction="客户退款", ref="Refund", day=str(flow.day()), amount="1.125"))
        self.assertEqual(self._report()[1]["acquired"], 2)
        self.assertEqual((state(a)["paid"], state(b)["paid"]), (Decimal("36"), Decimal("62.875")))
        self.assertEqual({pk: value for _, value, _, pk in receivables(self.owner, "CNY")},
                         {a.pk: Decimal("64"), b.pk: Decimal("37.125")})
        series = months(self.owner, flow.day(), "CNY")["series"][-1]
        self.assertEqual((series["count"], series["net"]), (3, Decimal("98.875")))
