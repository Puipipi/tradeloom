from datetime import timedelta
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_downtime import Interval
from enterprise_portal.trade_logic import state


class DowntimeBoundaryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.day = workflow.day(-4)

    def enter(self, plan, start, end, **changes):
        self.order.refresh_from_db()
        fields = dict(action="idle", plan=plan.pk, people=3, reason="待料", note="模拟",
                      start=start, end=end, revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        return self.client.post(self.step_url("report") + "&idle=1", fields | changes)

    def test_downtime_does_not_infer_midnight_or_minutes_from_incomplete_values(self):
        plan, = self.prepare_reports()
        page = self.enter(plan, self.day, self.day + timedelta(days=1))
        self.assertContains(page, "请填写日期和时分")
        self.assertFalse(self.order.steps.filter(kind="idle").exists())
        for start, end in (("2025-12-30T09:30", "2025-12-31"), ("2025-12-30T08", "2025-12-30T09"),
                           ("2025-12-30T08:01:45", "2025-12-30T09:45:00"),
                           ("2025-12-30T09:00+08:00", "2025-12-30T09:01+08:00:30"),
                           ("2025-12-30T08:00", "2025-12-31T08:01")):
            form = Interval(dict(plan="1", start=start, end=end, people=1, reason="其他", note="模拟"), {"1": "工序"})
            self.assertFalse(form.is_valid())
        valid = Interval(dict(plan="1", start="2025-12-30 00:00", end="2025-12-31T00:00:00",
                              people=1, reason="其他", note="模拟"), {"1": "工序"})
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertEqual(valid.cleaned_data["minutes"], 1440)

    def test_downtime_overlap_adjacency_void_and_corrected_shift_are_order_local(self):
        first, second = self.prepare_reports(two_stages=True)
        url = self.step_url("report") + "&idle=1"
        evening, morning = str(self.day), str(self.day + timedelta(days=1))
        start, end = evening + "T23:50", morning + "T00:10"
        before = {k: r.left for k, r in state(self.order)["plans"].items()}
        self.assertEqual(self.enter(first, start, end).status_code, 302)
        old = self.order.steps.get(kind="idle")
        self.assertEqual((old.details["day"], old.details["minutes"]), (evening, 20))
        for a, b in ((start, end), (evening+"T23:49", morning+"T00:11"),
                     (evening+"T23:59", morning+"T00:00"), (morning+"T00:09", morning+"T00:15")):
            self.assertContains(self.enter(first, a, b), "重叠")
        self.assertEqual(self.enter(first, end, morning+"T00:20", people=1).status_code, 302)
        self.assertEqual(self.enter(second, start, end, people=2).status_code, 302)
        self.assertEqual(self.client.get(url).context["total"], 110)
        self.order.refresh_from_db()
        fields = dict(action="idle_cancel", original=old.pk, explanation="更正人数",
                      revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.client.post(url, dict(fields, revision=self.order.revision)).status_code, 200)
        self.assertEqual(self.order.steps.filter(kind="idle_cancel").count(), 1)
        self.assertEqual(self.enter(first, start, end, people=4).status_code, 302)
        report = self.client.get(url)
        self.assertEqual(report.context["total"], 130)
        self.assertContains(report, "已撤回，不计入统计")
        self.assertEqual({k: r.left for k, r in state(self.order)["plans"].items()}, before)
        self.assertFalse(self.order.steps.filter(kind__in=["payment", "work_rate", "report"]).exists())
        other, _ = self.verified_client(self.other_owner)
        self.assertIn(other.get(url).status_code, (403, 404))
        source = self.order
        self.order = TradeOrder.objects.create(owner=self.owner, number="Other", customer="模拟",
                                               currency="CNY", due=workflow.day(14))
        self.assertEqual(self.enter(first, start, end).status_code, 200)
        self.assertFalse(self.order.steps.exists())
        self.assertEqual(source.steps.filter(kind="idle").count(), 4)
