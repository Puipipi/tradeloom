from django.urls import reverse

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile, TradeContact
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_contacts import followups, picks
from enterprise_portal.trade_risks import agenda
from workbench.models import Customer
from . import test_trade_handoff as workflow


class FollowupSelectionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.customer = Customer.objects.create(display_name="同名")
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer)

    def log(self, happened, next_day, profile=None):
        OwnerCustomerCommunication.objects.create(profile=profile or self.profile, happened_on=workflow.day(happened),
                channel="phone", next_follow_up_on=next_day, summary="模拟私密跟进")

    def test_followup_selection_same_day_updates_backfill_clear_and_exact_cutoff(self):
        self.log(-3, workflow.day(-1))
        self.log(-3, workflow.day(7))
        self.log(-4, workflow.day(-2))
        other = OwnerCustomerProfile.objects.create(owner=self.other_owner, customer=self.customer)
        self.log(-1, workflow.day(), other)
        self.assertFalse(followups(self.owner, workflow.day())[1].exists())
        rows = list(agenda(self.owner, workflow.day(), {}))
        self.assertEqual([(r["label"], r["day"], r["timing"]) for r in rows],
                         [("同名", workflow.day(7), "即将到期")])
        self.assertNotContains(self.client.get(self.ops + "?report=risks"), "模拟私密跟进")
        self.log(-2, workflow.day(8))
        self.assertFalse(list(agenda(self.owner, workflow.day(), {})))
        self.log(-1, workflow.day())
        self.log(0, None)
        self.assertFalse(followups(self.owner, workflow.day(7))[1].exists())
        self.assertEqual(list(followups(self.other_owner, workflow.day())[1]), [other])

    def test_followup_selection_independent_supplier_and_buyer_directory_opt_out(self):
        self.log(-3, workflow.day(1))
        supplier = TradeContact.objects.create(owner=self.owner, label="同名", kind="suppliers", status="合作中",
                                               source="模拟", specialty="带", next_day=workflow.day(-1))
        TradeContact.objects.create(owner=self.other_owner, label="同名", kind="buyers", status="已联系",
                                    source="模拟", specialty="带", next_day=workflow.day())
        url = self.ops + "?directory=buyers"
        fields = dict(label="同名", source="模拟", specialty="带", status="已联系", next_day=workflow.day(),
                      csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        buyer = TradeContact.objects.get(owner=self.owner, kind="buyers", label="同名")
        rows = list(agenda(self.owner, workflow.day(), {}))
        self.assertEqual([(r["kind"], r["timing"]) for r in rows],
                         [("供应商跟进", "已逾期"), ("客户跟进", "今天"), ("客户回访", "即将到期")])
        self.assertIn(str(supplier.pk), rows[0]["url"])
        self.assertIn(str(buyer.pk), rows[1]["url"])
        self.assertIn(str(self.customer.pk), rows[2]["url"])
        edit = url + f"&edit={buyer.pk}"
        self.assertEqual(self.client.get(url + f"&edit={supplier.pk}").status_code, 404)
        self.assertEqual(self.client.post(edit, dict(fields, status="拒绝联系", version=buyer.version)).status_code, 302)
        self.assertContains(self.client.post(edit, dict(fields, version=buyer.version)), "资料已更新")
        buyer.refresh_from_db()
        self.assertIsNone(buyer.next_day)
        self.assertFalse(list(picks(self.owner, "buyers")))
        self.assertEqual(list(picks(self.owner, "suppliers")), [supplier])
        self.assertEqual([r["kind"] for r in agenda(self.owner, workflow.day(), {})], ["供应商跟进", "客户回访"])
        self.profile.details = {"outreach": "stop"}
        self.profile.save()
        self.assertEqual([r["kind"] for r in agenda(self.owner, workflow.day(), {})], ["供应商跟进"])
