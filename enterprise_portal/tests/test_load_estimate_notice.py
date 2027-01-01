"""The single-container estimate must explain its lifetime in the order's packing panel."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow


class LoadEstimateNoticeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="LOAD-N", customer="模拟",
                                               currency="USD", due=workflow.day(7))
        self.step("design", item="A", name="缎带", request="模拟", spec="卷带", color="蓝",
                  qty=10, per_box=10, sample="样")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=2, gross=3,
                  marks="模拟", confirmed_marks="on")
        self.url = self.step_url("pack")

    def panel(self, **changes):
        if changes:
            data = dict(action="check_load", capacity="20", payload="13575", share_by="cbm",
                        revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
            page = self.client.post(self.url, {**data, **changes})
        else:
            page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        return page.content.decode().split("<summary>装柜试算", 1)[1].split("</details>", 1)[0]

    def test_explains_before_entry_and_does_not_claim_an_invalid_result(self):
        for panel in (self.panel(), self.panel(capacity="")):
            intro = panel.split("<form", 1)[0]
            self.assertIn("这里填写的条件和试算结果不会保存", intro)
            self.assertIn("已保存的装箱、订舱和发票资料不受影响", intro)
            self.assertNotIn("重新打开订单后需再次试算", panel)

    def test_result_mentions_allocation_only_when_returned_and_reopen_clears_it(self):
        before = list(self.order.steps.order_by("pk").values_list("pk", "details"))
        for fee in ("", "0", "10.03"):
            with self.subTest(fee=fee):
                result = self.panel(freight_total=fee).split("</form>", 1)[1]
                self.assertIn("至少需要 1 柜", result)
                self.assertEqual("整批费用分摊" in result, bool(fee))
                subject = "试算结果和费用分摊" if fee else "试算结果"
                self.assertIn(subject + "不会保存，重新打开订单后需再次试算", result)
        reopened = self.panel()
        self.assertNotIn("整批费用分摊", reopened)
        self.assertNotIn("重新打开订单后需再次试算", reopened)
        self.assertEqual(list(self.order.steps.order_by("pk").values_list("pk", "details")), before)
