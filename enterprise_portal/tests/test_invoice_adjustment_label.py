"""Invoice adjustment instructions follow the two entered amounts, not their net."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class InvoiceAdjustmentLabelTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="INV-FEE", customer="模拟",
                                               currency="USD", due=flow.day(10))
        style = self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红",
                          qty=10, per_box=5, sample="样")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(4), terms="模拟")
        self.step("pack", action="booking_info", shipper="发货", consignee="收货", load_port="甲港",
                  unload_port="乙港", equipment="拼箱", terms="FOB 甲港", payment_terms="到付", source="模拟")
        self.url = self.step_url("pack") + "&invoice=1"
        self.sale = f"sale_{style.pk}"
        self.invoice = dict(action="invoice_info", invoice_no="INV-1", issued=flow.day(), buyer="买方",
                            seller="卖方", sale_terms="模拟", sale_source="内部", extra="0", deduction="0",
                            **{self.sale: "10"})

    def check_label(self, page):
        self.assertEqual(page.status_code, 200)
        field = page.context["invoice_info_form"]["breakdown"]
        self.assertFalse(field.field.required)
        self.assertNotIn(" required", field.as_widget())
        self.assertEqual(field.field.required_when, "费用或折扣大于 0 时必填")
        self.assertContains(page, "另列费用或折扣说明（费用或折扣大于 0 时必填）", count=1)
        self.assertNotContains(page, "另列费用或折扣说明（选填）")

    def test_zero_adjustments_keep_explanation_optional_on_entry_and_reopen(self):
        fresh = self.client.get(self.url)
        saved = self.step("pack", **self.invoice)
        self.assertEqual(saved.details["breakdown"], "")
        self.check_label(fresh)
        self.check_label(self.client.get(self.url))

    def test_each_positive_adjustment_needs_explanation_even_when_net_zero(self):
        for fee, discount, price in (("1", "0", "9.90"), ("0", "1", "10.10"), ("1", "1", "10")):
            with self.subTest(fee=fee, discount=discount):
                data = dict(self.invoice, extra=fee, deduction=discount, **{self.sale: price})
                revision = self.order.revision
                page = self.client.post(self.url, dict(data, breakdown="  ", revision=revision,
                                                       csrfmiddlewaretoken=self.csrf))
                self.assertContains(page, "请说明另列费用或折扣")
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, revision)
                self.assertFalse(self.order.steps.filter(kind="invoice_info").exists())
                self.check_label(page)
        self.step("pack", **dict(self.invoice, extra="1", deduction="1", breakdown="运费和折扣"))
        reopened = self.client.get(self.url)
        self.assertEqual(reopened.context["invoice_info_form"]["breakdown"].value(), "运费和折扣")
        self.check_label(reopened)
