"""The delivery projection must agree with the current order state on historical data."""
from django.utils import timezone

from enterprise_portal.home_overview import delivery_window
from enterprise_portal.models import TradeStep
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_home_overview as home


class OverviewDeliveryHistoryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(home.HomeOverviewTests.setUpTestData.__func__)
    order = home.HomeOverviewTests.order

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.client.force_login(self.owner)

    def check_window(self, reached, upcoming):
        before = TradeStep.objects.count()
        report = self.client.get(self.ops + "?report=risks")
        self.assertEqual(report.status_code, 200)
        events = [event["message"] for row in report.context["risks"]["page"] for event in row["events"]]
        self.assertEqual(events.count("已到交期，未出运"), reached)
        self.assertEqual(events.count("一周内交货"), upcoming)
        with self.assertNumQueries(1):
            window = delivery_window(self.owner, self.today)
        self.assertEqual(window, {"reached": reached, "upcoming": upcoming})
        page = self.client.get(self.home)
        self.assertContains(page, f"已到交期 {reached} · 未来 7 天 {upcoming}")
        self.assertEqual(TradeStep.objects.count(), before)
        return page

    def test_empty_latest_contract_supersedes_earlier_nonempty_history(self):
        old = self.order("OLD", -2)
        old.steps.create(actor=self.owner, kind="contract", details={})
        self.order("FOREIGN", 0, owner=self.peer)
        self.order("UNSIGNED", 0, signed=False)
        # A missing amount prevents balance display, but a nonempty contract still counts.
        partial = self.order("PARTIAL", 0, signed=False)
        partial.steps.create(actor=self.owner, kind="contract", details={"deposit": "0"})
        self.check_window(1, 0)

    def test_latest_shipping_stage_and_snapshot_match_the_risk_report(self):
        order = self.order("HISTORY", 7, stages=("已订舱", "已报关", "已出运"))
        self.order("COPY", 0, stages=("已出运", "已交提单副本"))
        self.order("LATER", 8)
        self.order("NO-STAGE", -1).steps.create(actor=self.owner, kind="ship", details={})
        for n in range(6):
            self.order(f"OTHER-{n}", 14)
        first = self.check_window(1, 0)
        self.assertNotContains(first, "HISTORY")
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": first.context["snapshot_version"]}
        # Synthetic legacy history only. The current form enforces forward-only stages.
        order.steps.create(actor=self.owner, kind="ship", details={"stage": "已报关"})
        self.check_window(1, 1)
        changed = self.client.get(self.home, **headers)
        self.assertEqual(changed.status_code, 200)
        self.assertIn("已到交期 1 · 未来 7 天 1", changed.json()["html"])
        order.steps.create(actor=self.owner, kind="ship", details={"stage": "已出运"})
        self.check_window(1, 0)
