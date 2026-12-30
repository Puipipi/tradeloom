"""Synthetic owner channel trials. No communication is sent and no customer data is edited."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import OwnerCustomerCommunication, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_channels import ChannelTrial
from workbench.models import Customer
from . import test_trade_channel_returning as existing
from . import test_trade_handoff as flow


class AttributionJourneyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    start = existing.ReturningBuyerChannelTests._start
    sign = existing.ReturningBuyerChannelTests._sign

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.ops + "?report=channels"
        self.inputs = dict(start=flow.day(), end=flow.day(), channel="展会", spend="120",
                           contribution="", csrfmiddlewaretoken=self.csrf)

    def touch(self, channel, note, buyer=None, stage="已联系"):
        link = {} if buyer is None else {"buyer_record": buyer.pk}
        return self.step("lead", channel=channel, segment="批发商", source=note, stage=stage,
                         next_date=flow.day(2), action="Synthetic review", **link)

    def report(self, **fields):
        before = list(TradeStep.objects.values_list("pk", "details"))
        page = self.client.post(self.url, dict(self.inputs, **fields))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(list(TradeStep.objects.values_list("pk", "details")), before)
        return page, page.context["channel_report"]

    def test_fair_email_none_one_two_orders_have_one_acquisition(self):
        buyer = Customer.objects.create(display_name="Fixture group")
        self.start("F01", "Fixture desk")
        self.touch("展会", "Synthetic fair", buyer)
        self.touch("其他", "Synthetic email reply")
        self.touch("其他", "Second email note")
        stages = []
        for orders in range(3):
            if orders == 1:
                self.sign()
            if orders == 2:
                self.start("F02", "Fixture alias")
                self.touch("其他", "Synthetic email reorder", buyer)
                self.sign()
            page, result = self.report()
            rows = {row["name"]: row for row in result["rows"]}
            first = int(orders > 0)
            self.assertEqual(rows["展会"], dict(name="展会", inquiries=1, converted=first, new=first, rate=100*first))
            if orders < 2:
                self.assertNotIn("其他", rows)
            else:
                self.assertEqual(rows["其他"], dict(name="其他", inquiries=1, converted=1, new=0, rate=100))
            totals = [sum(r[k] for r in rows.values()) for k in ("inquiries", "converted", "new")]
            self.assertEqual(totals, [max(1, orders), orders, first])
            self.assertEqual((result["spend"], result["acquired"], result["cost"]), (120, first, 120 if first else None))
            self.assertEqual(self.report()[1], result)
            self.assertNotIn("profit", result)
            self.assertNotIn("roi", result)
            self.assertNotContains(page, "扣除获客费用后剩余")
            self.assertNotContains(page, "净回报")
            self.assertNotContains(page, "800 元")
            if not orders:
                self.assertContains(page, "没有新客，无法计算单客成本")
            else:
                self.assertContains(page, "每家新客花费 120.00 元", count=1)
            stages.append(totals)
        self.assertEqual(self.report(channel="其他")[1]["acquired"], 0)
        trial_page, trial = self.report(contribution="180")
        self.assertEqual((trial["spend"], trial["profit"], trial["roi"]), (120, 60, 50))
        self.assertContains(trial_page, "净回报 50.00 元", count=1)
        self.assertContains(trial_page, "仅用于试算")
        self.assertNotIn("roi", self.report()[1])
        self.assertEqual(TradeOrder.objects.filter(owner=self.owner).count(), 2)
        self.assertEqual(TradeStep.objects.filter(kind="lead").count(), 4)
        signed = TradeStep.objects.filter(kind="contract")
        self.assertEqual(signed.count(), 2)
        total = sum(Decimal(s.details["amount"]) for s in signed)
        self.assertEqual(total, 1600)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.observed = dict(inquiries_converted_new=stages, contract_total=int(total), spend=int(trial["spend"]),
                             manual_trial=[int(trial["profit"]), int(trial["roi"])], no_automatic_return=True)

    def test_old_customer_and_maintenance_are_cut_off_at_signing(self):
        cases = [("PRE", "老客户", "已联系", True), ("MAINT", "其他", "老客维护", True),
                 ("POST", "老客户", "老客维护", False)]
        for code, source, stage, early in cases:
            self.start(code, "Fixture " + code)
            self.touch("展会", "Booth")
            if early:
                self.touch(source, "Synthetic follow-up", stage=stage)
            self.sign()
            if not early:
                self.touch(source, "Later follow-up", stage=stage)
        page, result = self.report()
        row, = result["rows"]
        self.assertEqual(row, dict(name="展会", inquiries=3, converted=3, new=1, rate=100))
        self.assertEqual(result["cost"], 120)
        self.assertContains(page, "成单 3 条（100.00%），新客 1 家")
        wording = page.content.decode()
        self.observed = dict(converted=row["converted"], acquired=row["new"],
                             timing_explained="签约后补记不改变原来的新客统计" in wording)
        self.assertTrue(self.observed["timing_explained"], "returning-buyer cutoff missing from report")
        self.assertIn("签约前", wording)
        self.assertIn("「老客户」", wording)
        self.assertIn("「老客维护」", wording)
        self.assertNotIn("排除标明老客户的单据", wording)

    def test_mixed_linkage_remains_an_explicit_manual_review_boundary(self):
        buyer = Customer.objects.create(display_name="Shared")
        for number, link in (("L1", buyer), ("L2", None)):
            self.start(number, "Shared")
            self.touch("展会", "Synthetic fair", link)
            self.sign()
        page, result = self.report()
        self.assertEqual((result["acquired"], result["cost"]), (2, 60))
        self.assertContains(page, "只关联部分单据的情况请另核")
        self.observed = dict(mixed_linkage_keys=result["acquired"], confirmed_distinct_people=False)

    def test_returns_require_independent_period_inputs_and_never_sum_contracts(self):
        self.start("TRIAL", "Synthetic")
        self.touch("展会", "Booth")
        self.sign()
        # Repeated historical contract entries on one order cannot add a conversion.
        self.order.steps.create(actor=self.owner, kind="contract", details={"amount": "9900"})
        page, blank = self.report(spend="")
        self.assertEqual([r["converted"] for r in blank["rows"]], [1])
        self.assertTrue(set(blank).isdisjoint({"spend", "cost", "profit", "roi"}))
        self.assertNotContains(page, "净回报")
        self.assertNotContains(page, "9900")
        for changes, field in [({"spend": "", "contribution": "180"}, "spend"),
                               ({"channel": "邮件"}, "channel"), ({"spend": "-1"}, "spend"),
                               ({"contribution": "USD 5"}, "contribution")]:
            invalid = self.client.post(self.url, dict(self.inputs, **changes))
            self.assertIn(field, invalid.context["channel_form"].errors)
            self.assertNotIn("channel_report", invalid.context)
        for cost, income, net, ratio in (("120","180",60,50), ("120","0",-120,-100), ("0","180",180,None)):
            page, r = self.report(spend=cost, contribution=income)
            self.assertEqual((r["profit"], r["roi"]), (net, ratio))
            self.assertContains(page, "仅用于试算")
            if ratio is None:
                self.assertContains(page, "费用为零，无法计算回报率")
                self.assertNotContains(page, "净回报")
        self.assertEqual(self.report()[1].get("profit"), None)
        channels = [value for value, _ in ChannelTrial().fields["channel"].choices]
        self.assertEqual(channels, "老客户 展会 当地搜索 公开目录 社交平台 转介绍 其他".split())
        self.observed = dict(channels=channels, blank_profit="profit" in blank, duplicate_contract_conversion=1)

    def test_channel_scope_and_denials(self):
        self.start("PRIVATE", "Owner only")
        self.touch("展会", "Synthetic visit")
        self.sign()
        other, csrf = self.verified_client(self.other_owner)
        page = other.post(self.url, dict(self.inputs, csrfmiddlewaretoken=csrf))
        self.assertEqual(page.context["channel_report"]["acquired"], 0)
        self.assertEqual(page.context["channel_report"]["rows"][0]["inquiries"], 0)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(reverse("enterprise-trade-shipping") + "?report=channels").status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.inputs, csrfmiddlewaretoken="")).status_code, 403)
        self.observed = dict(peer_inquiries=0, registrar=403, wrong_view=403, missing_csrf=403)
