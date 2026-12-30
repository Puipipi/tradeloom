"""Missing contract totals cannot support a confirmed balance on the owner overview."""
from decimal import InvalidOperation
from unittest.mock import patch

from django.utils import timezone

from enterprise_portal.models import TradeStep
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_home_overview as home


class OverviewAvailabilityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(home.HomeOverviewTests.setUpTestData.__func__)
    order = home.HomeOverviewTests.order

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.client.force_login(self.owner)

    def history(self, number, total, receipt=None):
        order = self.order(number, 1, signed=False)
        data = {"deposit": "0", "balance_date": str(self.today)}
        if total is not None:
            data["amount"] = total
        order.steps.create(actor=self.owner, kind="contract", details=data)
        if receipt:
            order.steps.create(actor=self.owner, kind="payment", details={
                "direction": "客户到账", "day": str(self.today), "amount": receipt,
            })
        return order

    def test_missing_amount_is_neither_zero_nor_excess(self):
        for i, amount in enumerate((None, "", "0")):
            self.history(f"REVIEW-{i}", amount, "50" if i == 0 else None)
        self.history("PAID", "100", "100")
        self.history("EXCESS", "1E+2", "110")
        before = TradeStep.objects.count()
        page = self.client.get(self.home)
        recent = {o.number: o for o in page.context["journey"]["recent"]}
        for i in range(3):
            order = recent[f"REVIEW-{i}"]
            self.assertIsNone(order.outstanding)
            self.assertFalse(hasattr(order, "excess"))
            self.assertContains(page, f"?order={order.pk}&tab=")
        self.assertContains(page, "合同总额待核对", count=3)
        self.assertNotContains(page, "超收 50")
        self.assertContains(page, "待收 0 USD", count=1)
        self.assertContains(page, "超收 10 USD")
        self.assertContains(page, "已到交期 0 · 未来 7 天 5")
        self.assertEqual(TradeStep.objects.count(), before)

    def test_unreadable_amount_keeps_other_orders_visible_on_home_and_refresh(self):
        self.history("OPEN", "100", "10")
        first = self.client.get(self.home)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": first.context["snapshot_version"]}
        self.history("UNKNOWN", "待核实")
        page = self.client.get(self.home)
        update = self.client.get(self.home, **headers)
        self.assertEqual((page.status_code, update.status_code), (200, 200))
        for html in (page.content.decode(), update.json()["html"]):
            self.assertIn("UNKNOWN", html)
            self.assertIn("合同总额待核对", html)
            self.assertIn("待收 90 USD", html)
            self.assertIn('class="jr-value"', html)
            for text in ("待收 0 USD", "生意进度读取失败", "还没有单据"):
                self.assertNotIn(text, html)

    def test_unavailable_projection_does_not_turn_into_an_empty_or_unchanged_panel(self):
        first = self.client.get(self.home)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": first.context["snapshot_version"]}
        self.history("NEW", "100")
        with patch("enterprise_portal.home_overview.journey_overview", side_effect=InvalidOperation):
            page = self.client.get(self.home)
            update = self.client.get(self.home, **headers)
        self.assertContains(page, "生意进度读取失败")
        self.assertNotContains(page, 'class="jr-value"')
        self.assertNotContains(page, "还没有单据")
        self.assertContains(page, "批次与任务")
        self.assertContains(page, "新建询盘或订单")
        self.assertEqual(update.status_code, 200)
        self.assertIn("生意进度读取失败", update.json()["html"])
        self.assertNotIn('class="jr-value"', update.json()["html"])
