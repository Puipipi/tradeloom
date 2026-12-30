from datetime import timedelta

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerProfile, TradeContact, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_handoff as flow


class BuyerDirectoryScopeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.local = User.objects.create_superuser("fixture-110")
        self.client, self.token = self.verified_client(self.local)
        self.ops = reverse("enterprise-trade-operations")
        self.buyers = self.ops + "?directory=buyers"
        self.crm = reverse("enterprise-workbench-customers")

    def save_lead(self):
        result = self.client.post(self.buyers, dict(
            csrfmiddlewaretoken=self.token, label="模拟礼品商", area="模拟区", specialty="丝带",
            status="待核实", source="模拟展位", notes="独立线索记录", next_day=timezone.localdate(),
        ))
        self.assertEqual(result.status_code, 302)
        return self.client.get(result.url)

    def test_lead_save_and_owner_customer_empty_state_explain_separate_lists(self):
        receipt = self.save_lead()
        self.assertContains(receipt, "不会自动建立客户档案")
        empty = self.client.get(self.crm)
        self.assertContains(empty, "「找客户」中的线索单独保存")
        self.assertContains(empty, "核实后可点「新建客户」")
        other, _ = self.verified_client(self.other_owner)
        restricted = other.get(self.crm)
        self.assertContains(restricted, "「找客户」中的线索单独保存")
        self.assertNotContains(restricted, "核实后可点「新建客户」")
        self.assertNotContains(self.client.get(self.crm + "?status=active"), "线索单独保存")
        self.assertNotContains(self.client.get(self.crm + "?q=模拟"), "线索单独保存")
        self.assertFalse(Customer.objects.exists())
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(self.crm).status_code, 403)
        self.assertEqual(self.client.get(self.buyers).status_code, 403)

    def test_private_lead_and_shared_customer_have_separate_owner_and_order_boundaries(self):
        receipt = self.save_lead()
        self.assertContains(receipt, "待核实")
        lead = TradeContact.objects.get()
        self.assertEqual(lead.owner, self.local)
        self.assertFalse(Customer.objects.exists())
        self.assertFalse(OwnerCustomerProfile.objects.exists())
        overview = self.client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, self.buyers)
        self.assertContains(overview, "客户档案 0 · 名录 1")
        self.assertContains(overview, "销售渠道与跟进 · 1")
        empty = self.client.get(self.crm)
        self.assertContains(empty, "暂无客户资料")
        self.assertContains(empty, self.buyers)
        self.assertNotContains(empty, lead.label)
        other, token = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(self.buyers), lead.label)
        self.assertNotContains(other.get(self.crm), 'data-testid="customer-create"')
        prefill = self.ops + "?buyer=" + str(lead.pk)
        self.assertContains(receipt, prefill)
        self.assertEqual(other.get(prefill).status_code, 404)
        form = self.client.get(prefill).context["new"]
        self.assertEqual((form["customer"].value(), form["market"].value()), (lead.label, lead.area))
        self.assertFalse(form["due"].value())
        self.assertFalse(TradeOrder.objects.exists())
        payload = dict(operation="create_customer", display_name=lead.label, grade="A", status="active")
        self.assertEqual(other.post(self.crm + "?new=1", dict(payload, csrfmiddlewaretoken=token)).status_code, 403)
        self.assertContains(self.client.get(self.crm + "?new=1"), "共享身份")
        created = self.client.post(self.crm + "?new=1", dict(payload, csrfmiddlewaretoken=self.token))
        self.assertEqual(created.status_code, 302)
        self.assertContains(self.client.get(self.crm), lead.label)
        customer = Customer.objects.get()
        profile = OwnerCustomerProfile.objects.get()
        self.assertEqual((profile.customer, profile.owner), (customer, self.local))
        self.assertNotIn(lead.notes, str(profile.details))
        self.assertContains(other.get(self.crm), lead.label)
        self.assertNotContains(other.get(self.crm), lead.notes)
        self.assertFalse(OwnerCustomerProfile.objects.filter(owner=self.other_owner).exists())
        self.assertContains(self.client.get(self.buyers), "待核实")
        self.assertEqual(TradeContact.objects.get().version, 1)
        self.assertContains(self.client.post(self.crm + "?new=1", dict(payload, csrfmiddlewaretoken=self.token)), "不能重复建档")
        self.assertEqual(Customer.objects.count(), 1)

        data = dict(number="SAMPLE-110", customer=lead.label, market=lead.area,
                    due=timezone.localdate() + timedelta(days=14), currency="CNY", csrfmiddlewaretoken=self.token)
        self.assertEqual(self.client.post(prefill, data).status_code, 302)
        order = TradeOrder.objects.get()
        self.assertEqual(order.customer, lead.label)
        self.assertFalse(order.steps.exists())
        step = self.ops + f"?order={order.pk}&tab=lead"
        self.assertContains(self.client.get(step), "获客统计用的客户档案")
        posted = self.client.post(step, dict(
            revision=order.revision, csrfmiddlewaretoken=self.token, buyer_record=customer.pk,
            channel="展会", segment="待核实", source="模拟来源", stage="待联系",
            next_date=timezone.localdate() + timedelta(days=1), action="核对资料",
        ))
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(order.steps.get(kind="lead").details["buyer_record"], customer.pk)
        self.assertEqual(TradeContact.objects.get().version, 1)
        self.assertEqual(OwnerCustomerProfile.objects.count(), 1)
        self.assertEqual(TradeContact.objects.count(), 1)
        self.assertEqual(self.client.get(step).status_code, 200)
