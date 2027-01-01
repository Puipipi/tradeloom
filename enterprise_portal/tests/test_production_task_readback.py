"""Closed production work remains readable at the original owner and duty links."""
import re

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class ProductionTaskReadbackTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    prepare_reports = flow.TradeHandoffTests.prepare_reports

    def test_shipment_closes_only_production_entry_and_preserves_readback(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        plan, = self.prepare_reports()
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(15), terms="合成")
        user = get_user_model().objects.create_user("workshop-colleague")
        worker = EmailVerifiedClient(enforce_csrf_checks=True)
        worker.force_login(user)
        duties = ("design", "material", "review", "stock", "report")
        for duty in duties:
            self.step("assign", member=user.username, duty=duty, method="分配")
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab="
        report = tasks + "report"
        opened = worker.get(report)
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', opened.content.decode())[1]
        values = dict(csrfmiddlewaretoken=token, revision=self.order.revision, plan=plan.pk,
                      day=flow.day(), operator="甲班", hours=3, good=100, bad=0, waste=0, used=100, note="班组留存")
        saved = worker.post(report, values)
        self.assertEqual(saved.status_code, 302)
        self.order.refresh_from_db()
        self.assertContains(worker.get(saved.url), "已保存 · 生产日报")
        self.step("quality", item="A", day=flow.day(), checked=10, defects=0, decision="通过", note="合成")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=9, gross=10,
                  marks="合成", confirmed_marks="on")
        for stage in ("已订舱", "已报关"):
            self.step("ship", stage=stage, day=flow.day(), ref=stage, note="合成")
        previous = worker.get(report)
        self.assertContains(previous, 'id="step-form"')
        self.assertContains(previous, 'id="quick-report"')
        in_progress = dict(values, revision=self.order.revision, note="本人未保存内容")
        for stage in ("已出运", "已交提单副本"):
            self.step("ship", stage=stage, day=flow.day(), ref=stage, note="合成")
            if stage == "已交提单副本":
                self.step("payment", direction="客户到账", day=flow.day(), amount=100, ref="TEST", note="合成")
                from .bl_bank_review import verify_order_receipts
                verify_order_receipts(self, self.order)
                self.step("release", channel="电放", proof="合成", confirm="on")
            before = self.order.steps.count()
            for duty in duties:
                for client, link in ((worker, tasks + duty), (self.client, self.step_url(duty))):
                    page = client.get(link)
                    self.assertContains(page, "本单生产登记已结束，仅可查看已有记录。")
                    self.assertNotContains(page, 'id="step-form"')
                    self.assertNotContains(page, 'id="quick-report"')
                    self.assertNotContains(page, "用这条记录再填一次")
                    if client is worker:
                        self.assertNotContains(page, "实收 ·")
                        self.assertNotContains(page, 'id="artwork"')
                    elif duty == "design":
                        self.assertContains(page, 'id="artwork"', count=1)
                    if duty == "report":
                        self.assertContains(page, "班组留存")
                        self.assertContains(page, "今日车间任务")
                        self.assertContains(page, "floor=1")
            self.assertContains(self.client.get(self.step_url("assign")), 'id="step-form"')
            self.assertContains(self.client.get(self.step_url("payment")), 'id="step-form"')
            stale = worker.post(report, in_progress)
            self.assertContains(stale, "<fieldset disabled><legend>本次填写的内容（未保存）</legend>")
            self.assertContains(stale, "本人未保存内容")
            self.assertNotContains(stale, 'id="step-form"')
            self.assertNotContains(stale, "已保存 · 生产日报")
            self.assertEqual(before, self.order.steps.count())
