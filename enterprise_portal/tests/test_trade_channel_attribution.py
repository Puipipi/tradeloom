from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_channels import channel_report
from . import test_trade_handoff as workflow


class ChannelAttributionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.url = reverse("enterprise-trade-operations") + "?report=channels"
        self.fields = dict(start=workflow.day(), end=workflow.day(), channel="展会", spend="10",
                           contribution="-2", csrfmiddlewaretoken=self.csrf)
        self.serial = 0

    def sale(self, name, source, *, owner=None, currency="USD", lead_delta=0, signed_delta=0):
        owner = owner or self.owner
        self.serial += 1
        order = TradeOrder.objects.create(owner=owner, number=f"CH{self.serial}", customer=name,
                                          currency=currency, due=workflow.day(10))
        now = timezone.now()
        for delta, kind, data in ((lead_delta, "lead", source), (signed_delta, "contract", {"amount": "500"})):
            with patch("django.utils.timezone.now", return_value=now + timedelta(days=delta)):
                TradeStep.objects.create(order=order, actor=owner, kind=kind, details=data)
        return order

    def test_channels_missing_malformed_or_unlabelled_lead_does_not_steal_credit(self):
        order = self.sale("Buyer", {})
        TradeStep.objects.create(order=order, actor=self.owner, kind="lead", details={"channel": "展会"})
        TradeStep.objects.create(order=order, actor=self.owner, kind="contract", details={"amount": "800"})
        self.sale("Buyer 2", {"channel": "  "})
        self.sale("Buyer 4", {"channel": " 老客户 "})
        self.sale("Buyer 5", {"channel": "春季展"})
        self.sale("Buyer 6", {"channel": "春展"})
        page = self.client.post(self.url, self.fields)
        self.assertContains(page, "没有新客")
        rows = {r["name"]: r for r in page.context["channel_report"]["rows"]}
        self.assertEqual(rows["未登记来源"], dict(name="未登记来源", inquiries=2, converted=2, new=2, rate=100))
        self.assertEqual(rows["老客户"]["new"], 0)
        self.assertEqual(rows["展会"]["inquiries"], 0)
        self.assertEqual((rows["春展"]["new"], rows["春季展"]["new"]), (1, 1))
        self.assertEqual(order.steps.first().details, {})

    def test_channels_non_text_source_does_not_break_the_report(self):
        self.sale("Buyer 3", {"channel": ["展会"]})
        self.assertContains(self.client.post(self.url, self.fields), "未登记来源")

    def test_channels_first_contract_prior_leads_names_and_owner_boundaries(self):
        self.sale("Ａcme   Tools", {"channel": "展会"}, lead_delta=-2, signed_delta=-1)
        self.sale("acme tools", {"channel": "转介绍"})
        self.sale("Group 2", {"channel": "展会"}, lead_delta=-1)
        self.sale("Group ²", {"channel": "展会"}, currency="CNY")
        self.sale("   ", {"channel": "公开目录"})
        self.sale("Foreign", {"channel": "展会"}, owner=self.other_owner)
        self.sale("Future", {"channel": "展会"}, signed_delta=1)
        with self.assertNumQueries(1):
            summary = channel_report(self.owner, workflow.day(), workflow.day(), spend=Decimal("10"))
        rows = {r["name"]: r for r in summary["rows"]}
        self.assertEqual(rows["转介绍"]["new"], 0)
        self.assertEqual((rows["展会"]["inquiries"], rows["展会"]["converted"]), (2, 1))
        self.assertEqual(rows["公开目录"]["new"], 0)
        self.assertEqual((summary["acquired"], summary["cost"]), (2, Decimal("5.00")))
        self.assertEqual(channel_report(self.other_owner, workflow.day(), workflow.day(), spend=10)["acquired"], 1)

    def test_channels_rmb_trial_negative_margin_zero_cost_and_currency_rejection(self):
        self.sale("Buyer A", {"channel": "展会"})
        self.sale("Buyer B", {"channel": "展会"}, currency="CNY")
        page = self.client.post(self.url, self.fields)
        self.assertContains(page, "两项都以人民币填写")
        r = page.context["channel_report"]
        self.assertEqual((r["profit"], r["roi"], r["cost"]), (-12, -120, 5))
        free = self.client.post(self.url, dict(self.fields, spend="0")).context["channel_report"]
        self.assertEqual((free["profit"], free["roi"], free["cost"]), (-2, None, 0))
        for value in ("", "-5", "USD 12"):
            page = self.client.post(self.url, dict(self.fields, spend=value))
            self.assertIn("spend", page.context["channel_form"].errors)
            self.assertNotIn("channel_report", page.context)
        self.assertEqual(TradeStep.objects.filter(order__owner=self.owner).count(), 4)
