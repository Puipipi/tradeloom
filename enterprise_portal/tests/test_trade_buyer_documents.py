from django.urls import reverse
from enterprise_portal.tests import test_trade_handoff as handoff
from enterprise_portal.tests.test_trade_handoff import day
from enterprise_portal.models import TradeOrder, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer


class BuyerDocumentsTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(handoff.TradeHandoffTests.setUpTestData.__func__)
    verified_client = handoff.TradeHandoffTests.verified_client
    step_url = handoff.TradeHandoffTests.step_url
    step = handoff.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.a, self.b = [OwnerCustomerProfile.objects.create(
            owner=self.owner, customer=Customer.objects.create(display_name="Buyer-"+suffix))
            for suffix in ("A", "B")]
        create = self.client.post(self.ops, dict(number="BUYER-DOCS", customer="Desk",
            currency="CNY", due=day(30), csrfmiddlewaretoken=self.csrf))
        self.assertEqual(create.status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner)
        self.lead(self.a, "A-PRIVATE-ORIGIN")
        self.design = self.step("design", item="ST", name="SPEC-ST", request="test",
                spec="25mm", color="red", qty=100, per_box=50, sample="A-SAMPLE")
        self.booking = self.step("pack", action="booking_info", shipper="SENDER",
            consignee="A-CONSIGNEE", notify="A-NOTIFY", load_port="Port1", unload_port="Port2",
            equipment="拼箱", terms="FOB A", payment_terms="到付 A", source="A-BOOKING-SOURCE")
        self.customs = self.step("pack", action="customs_info", styles=["ST"], goods_code="0012345678",
            goods_name="Test", specification="Test", origin="Test", source_place="Test",
            final_market="A-TARGET", evidence="A-CUSTOMS-SOURCE")

    def lead(self, profile, src):
        return self.step("lead", buyer_record=getattr(profile, "customer_id", profile),
            channel="展会" if profile == self.a else "其他", segment="批发商", source=src,
            stage="已联系", next_date=day(3), action=src+"-ACTION")

    def page(self, extra=""):
        response = self.client.get(self.step_url("pack") + extra)
        self.assertEqual(response.status_code, 200)
        return response

    def test_old_booking_and_customs_no_longer_offered(self):
        self.assertContains(self.client.get(self.step_url("lead")), "选择客户档案不会改写单据上的客户简称")
        self.lead(self.b, "SOURCE-B")
        page = self.page()
        self.assertContains(page, "请为当前客户重新填写订舱资料、报关资料")
        for name in ("consignee", "notify", "source"):
            self.assertFalse(page.context["booking_info_form"][name].value())
        self.assertEqual(page.context["customs_missing"], 1)
        form = self.page("&customs=1&style=ST").context["customs_info_form"]
        for name in ("final_market", "evidence"):
            self.assertFalse(form[name].value())
        self.assertTrue(self.order.steps.filter(pk=self.booking.pk).exists())
        self.assertTrue(self.order.steps.filter(pk=self.customs.pk).exists())

    def test_blank_and_same_buyer_keep_booking_but_unlink_and_return_clear_it(self):
        self.lead(self.a, "SAME")
        self.lead("", "NO-CHANGE")
        page = self.page()
        self.assertEqual(page.context["booking_info_form"]["consignee"].value(), "A-CONSIGNEE")
        self.assertEqual(page.context["customs_missing"], 0)
        self.lead("unlink", "NO-BUYER")
        self.assertFalse(self.page().context["booking_info_form"]["consignee"].value())
        self.lead(self.a, "BACK")
        self.assertFalse(self.page().context["booking_info_form"]["consignee"].value())

    def test_invoice_requires_new_booking_and_all_sheets_use_current_data(self):
        from openpyxl import Workbook
        from enterprise_portal.trade_logic import state
        from enterprise_portal.trade_dispatch import (
            invoice_data, invoice_sheet, booking_sheet, customs_sheet, packing_lines,
        )

        self.lead(self.b, "SOURCE-B")
        self.step("contract", contract="B-CONTRACT", amount=100, deposit=0, balance_date=day(4), terms="test")
        self.assertNotContains(self.client.get(self.step_url("lead")), "选择客户档案不会改写单据上的客户简称")
        self.step("pack", item="ST", first=1, length=40, width=30, height=20, net=9, gross=10,
                  marks="B-Checked", confirmed_marks="on")
        fields = dict(action="invoice_info", invoice_no="B-001", issued=day(), buyer="Buyer-B",
                      seller="Test", sale_terms="Test", sale_source="Test", extra=0, deduction=0,
                      **{f"sale_{self.design.pk}": 1})
        self.step("pack", "请先在订舱资料中", **fields)
        self.assertFalse(self.order.steps.filter(kind="invoice_info").exists())
        booking = self.step("pack", action="booking_info", shipper="SENDER",
            consignee="B-CONSIGNEE", notify="B-NOTIFY", load_port="Port3", unload_port="Port4",
            equipment="拼箱", terms="FOB B", payment_terms="到付 B", source="B-BOOKING-SOURCE")
        self.assertEqual(self.page().context["recheck_documents"], ["报关资料"])
        self.step("pack", action="customs_info", styles=["ST"], goods_code="0012345678",
            goods_name="Test", specification="Test", origin="Test", source_place="Test",
            final_market="B-TARGET", evidence="B-CUSTOMS-SOURCE")
        invoice = self.step("pack", **fields)
        self.assertEqual(invoice.details["booking_id"], booking.pk)
        snapshot = state(self.order)
        self.assertEqual(snapshot["recheck_documents"], [])
        self.assertEqual(len(snapshot["groups"]["booking_info"]), 1)
        self.assertEqual(self.order.steps.filter(kind="booking_info").count(), 2)
        book = Workbook()
        inv = invoice_data(snapshot)
        lines = packing_lines(snapshot)
        invoice_sheet(book, self.order, snapshot, inv)
        booking_sheet(book, self.order, snapshot, {
            k: sum(row[k] for row in lines) for k in ("boxes", "units", "total_gross", "volume")
        })
        customs_sheet(book, self.order, snapshot, lines, inv)
        self.assertEqual(book["订舱托书核对稿"]["B4"].value, "B-CONSIGNEE")
        self.assertEqual(book["商业发票核对稿"]["B5"].value, "Buyer-B")
        self.assertEqual(book["商业发票核对稿"]["B6"].value, "B-CONSIGNEE")
        self.assertEqual(book["报关资料核对表"]["G5"].value, "B-TARGET")
