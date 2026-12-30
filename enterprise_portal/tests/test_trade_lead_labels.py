"""Follow-up fields depend on the stage, including on a bound form after rejection."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class LeadLabelTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="FOLLOW-1", customer="测试",
                                               currency="CNY", due=flow.day(7))
        self.lead = dict(channel="展会", segment="批发商", source="测试")

    def check_labels(self, page):
        self.assertContains(page, "下次跟进（暂停或拒绝联系时不保存日期，其他进展必填）")
        self.assertContains(page, "下一步或停止原因（暂停或拒绝联系时可留空，其他进展必填）")
        self.assertNotContains(page, "下次跟进（选填）")
        self.assertNotContains(page, "下一步或停止原因（选填）")
        self.assertContains(page, "当地语言搜索词（选填）")
        for key in ("next_date", "action"):
            self.assertFalse(page.context["form"].fields[key].required)

    def test_lead_requirements_visible_before_submit_and_on_error(self):
        url = self.step_url("lead")
        self.check_labels(self.client.get(url))
        for date, note in (("", "下次回访"), (flow.day(1).isoformat(), "")):
            previous = self.order.revision
            response = self.client.post(url, dict(self.lead, stage="等回复", next_date=date, action=note,
                                                  revision=previous, csrfmiddlewaretoken=self.csrf))
            self.assertContains(response, "请选择下次跟进日期和下一步行动。")
            self.check_labels(response)
            self.assertEqual(response.context["form"]["next_date"].value(), date)
            self.assertEqual(response.context["form"]["action"].value(), note)
            self.order.refresh_from_db()
            self.assertEqual(self.order.revision, previous)
            self.assertFalse(self.order.steps.exists())
        saved = self.step("lead", stage="等回复", next_date=flow.day(1), action="下次回访", **self.lead)
        self.assertEqual(saved.details["action"], "下次回访")
        self.assertEqual(saved.details["next_date"], flow.day(1).isoformat())

    def test_pause_and_refusal_allow_blank_fields_and_discard_any_supplied_date(self):
        for stage in ("暂停", "拒绝联系"):
            row = self.step("lead", stage=stage, **self.lead)
            self.assertFalse(row.details.get("next_date"))
            self.assertFalse(row.details.get("action"))
            row = self.step("lead", stage=stage, next_date=flow.day(1), action="保留说明", **self.lead)
            self.assertFalse(row.details.get("next_date"))
            self.assertEqual(row.details["action"], "保留说明")
            self.check_labels(self.client.get(self.step_url("lead")))
