"""A legacy partial payment must not erase the dashboard or imply a balance."""
from html import unescape
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import trade_practice
from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_home_overview as home


class PartialBalanceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(home.HomeOverviewTests.setUpTestData.__func__)
    order = home.HomeOverviewTests.order

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.today = timezone.localdate()
        self.shipping = reverse("enterprise-trade-shipping")

    def record(self, order, **details):
        return order.steps.create(actor=order.owner, kind="payment", details={"day": str(self.today), **details})

    def test_incomplete_receipt_keeps_delivery_and_valid_order_visible(self):
        other = self.order("FOREIGN", 0, owner=self.peer)
        self.record(other, direction="客户到账")
        valid = self.order("VALID", 0)
        self.record(valid, direction="客户到账", amount="1E+1")
        self.record(valid, direction="客户退款", amount="0.125")
        order = self.order("INCOMPLETE", 3)
        row = self.record(order, direction="客户到账")
        before = TradeStep.objects.count()
        page = self.client.get(self.home)
        self.assertContains(page, "已到交期 1 · 未来 7 天 1")
        self.assertContains(page, "待收 90.125 USD")
        self.assertContains(page, "流水待核对")
        self.assertNotContains(page, "FOREIGN")
        link = re.search(r'<a class="jr-row" href="([^"]+)"><b>INCOMPLETE', page.content.decode())[1]
        detail = self.client.get(unescape(link))
        self.assertEqual(detail.context["tab"], "design")
        self.assertContains(detail, 'id="order-steps"')
        self.assertContains(detail, f"流水 #{row.pk}")
        self.assertContains(detail, "返回工作总览")
        self.assertNotContains(detail, "待收 100")
        for listing in (self.ops, self.shipping):
            index = self.client.get(listing)
            self.assertContains(index, "流水待核对")
            self.assertContains(index, "待收 90.125 USD")
            self.assertNotContains(index, "待收 100")
            self.assertNotContains(index, "FOREIGN")
        report = self.client.get(self.ops + "?report=risks&level=0")
        self.assertContains(report, "已到交期，未出运")
        self.assertContains(report, "一周内交货")
        self.assertContains(report, "流水待核对")
        self.assertContains(report, f'{self.shipping}?order={order.pk}&amp;tab=payment">流水待核对')
        self.assertContains(report, f'?order={order.pk}&amp;tab=plan">一周内交货')
        self.assertEqual(report.context["risks"]["total"], 2)
        self.assertEqual(TradeStep.objects.count(), before)

    def test_missing_or_unknown_movements_never_mean_zero_or_refund(self):
        for i, data in enumerate((dict(direction="客户到账", amount=""), dict(amount="10"),
                                  dict(direction="待核", amount="20"), dict(direction="实际支出", amount="bad"),
                                  dict(direction="客户退款", amount=None), dict(direction="客户到账", amount="0"),
                                  dict(direction="客户到账", amount="100", day="2028-02-30"))):
            with self.subTest(case=i):
                self.record(self.order(f"LEGACY-{i}", 0, stages=("已出运",)), **data)
                page = self.client.get(self.home)
                self.assertContains(page, "流水待核对")
                self.assertContains(page, f"LEGACY-{i}")
                self.assertNotContains(page, "<span>待收 ")
                self.assertNotContains(page, "<span>超收 ")
        self.assertNotContains(self.client.get(self.ops + "?report=risks"), "已到交期，未出运")
        display = self.client.get(self.ops + "?report=display&scope=overview")
        self.assertNotContains(display, "LEGACY-")
        self.assertNotContains(display, "流水待核对")

    def test_partial_subtotal_is_not_a_balance_and_delivery_stays_accessible(self):
        order = self.order("ON-TIME", 0, signed=False)
        order.steps.create(kind="contract", actor=self.owner, details={
            "amount": "100", "deposit": "0", "balance_date": str(self.today),
        })
        self.record(order, direction="客户到账", amount="20")
        self.record(order, direction="实际支出", amount="5", expense_type="其他", ref="OK")
        row = self.record(order, direction="客户到账", amount="80", day="2025-02-29")
        report = self.client.get(self.ops + "?report=risks&level=0")
        self.assertContains(report, "已到交期，未出运")
        self.assertContains(report, "流水待核对")
        self.assertNotContains(report, "应收尾款")
        for tab in ("plan", "report", "cost", "ship", "payment", "release"):
            with self.subTest(tab=tab):
                path = self.ops if tab in ("plan", "report", "cost") else self.shipping
                detail = self.client.get(f"{path}?order={order.pk}&tab={tab}")
                self.assertContains(detail, f"流水 #{row.pk}")
                self.assertContains(detail, 'id="order-steps"')
                self.assertEqual(detail.context["tab"], tab)
                for label in ("实收 · USD", "收支净额", "待收 · USD", "超收 · USD",
                              "金额已核齐", "尚待收款", "扣除退款后实收", "尾款到期"):
                    self.assertNotContains(detail, label)
                for field in ("paid", "balance", "excess", "net"):
                    self.assertIsNone(detail.context.get(field))
                self.assertFalse(detail.context.get("difference_text"))
                self.assertFalse(detail.context.get("can_release"))
                if tab == "payment":
                    self.assertNotIn("principal", detail.context["bank_form"].initial)
                    self.assertNotContains(detail, "本单支出 · 按柜号和用途核对")
                    self.assertIsNone(detail.context.get("expense_ledger"))
        self.assertEqual(order.steps.get(pk=row.pk).details["day"], "2025-02-29")

    def test_only_assigned_finance_gets_a_generic_review_state(self):
        order = self.order("DUTY", 1)
        self.record(order, direction="客户到账", amount="20")
        row = self.record(order, direction="客户退款", amount="0", ref="owner-private-ref")
        member = get_user_model().objects.create_user("partial-member")
        order.assignments.create(member=member, duty="report")
        self.client.force_login(member)
        tasks = reverse("enterprise-trade-tasks")
        base = f"{tasks}?order={order.pk}&tab="
        for path in (tasks, base + "report", self.home):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            for token in ("流水待核对", "tab=payment", "owner-private-ref", "实收 · USD", "待收 · USD",
                          f"流水 #{row.pk}", self.shipping):
                self.assertNotContains(page, token)
        self.assertEqual(self.client.get(base + "payment").status_code, 403)
        role = order.assignments.create(member=member, duty="payment")
        finance = self.client.get(base + "payment")
        self.assertContains(finance, "流水待核对")
        for token in (f"流水 #{row.pk}", "owner-private-ref", "实收 · USD", "待收 · USD", self.shipping):
            self.assertNotContains(finance, token)
        for field in ("paid", "balance", "excess", "contract"):
            self.assertIsNone(finance.context.get(field))
        self.assertNotContains(self.client.get(base + "report"), "流水待核对")
        role.delete()
        self.assertEqual(self.client.get(base + "payment").status_code, 403)

    def test_fresh_and_fully_paid_orders_remain_definitive(self):
        order = self.order("FRESH", 2)
        self.assertContains(self.client.get(self.home), "待收 100 USD")
        self.record(order, direction="客户到账", amount="100")
        detail = self.client.get(f"{self.shipping}?order={order.pk}&tab=release")
        self.assertContains(detail, "金额已核齐")
        self.assertNotContains(detail, "流水待核对")
        self.assertEqual(detail.context["balance"], 0)

    def test_shipped_order_stays_on_priority_board_without_a_false_amount(self):
        order = self.order("SHIPPED", 7, stages=("已出运",))
        self.record(order, direction="客户到账", amount="100")
        self.record(order, direction="客户退款", amount="0")
        risk = self.client.get(self.ops + "?report=risks&level=0")
        self.assertContains(risk, f'{self.shipping}?order={order.pk}&amp;tab=payment">流水待核对')
        self.assertNotContains(risk, "未出运")
        self.assertNotContains(risk, "应收尾款")
        self.assertNotContains(self.client.get(self.ops + "?report=risks&level=2"), "SHIPPED")
        self.assertNotContains(self.client.get(self.home), "待收 0 USD")

    def test_non_object_payment_does_not_hide_other_orders(self):
        good = self.order("UNRELATED", 1)
        order = self.order("MALFORMED", 2)
        row = order.steps.create(kind="payment", actor=self.owner, details=["old"])
        for path in (self.home, self.ops, self.shipping, self.ops + "?report=risks"):
            page = self.client.get(path)
            self.assertContains(page, good.number)
            self.assertContains(page, "流水待核对")
        payment = self.client.get(f"{self.shipping}?order={order.pk}&tab=payment")
        self.assertContains(payment, f"流水 #{row.pk}")
        self.assertNotContains(payment, "实收 · USD")

    def test_pending_payment_does_not_redirect_workshop_links_to_quality(self):
        demo = trade_practice._Example()
        with patch.object(trade_practice, "_Example", return_value=demo):
            trade_practice.calculation(dict(qty="120", vendor="2", margin="20"), stage="inspect")
        order = TradeOrder.objects.create(owner=self.owner, number="PRODUCTION", customer="Demo",
                                          currency="CNY", due=demo.due)
        plan = next(row for row in demo.steps.all() if row.kind == "plan")
        TradeStep.objects.bulk_create([
            TradeStep(pk=r.pk, actor=self.owner, order=order, kind=r.kind, details=r.details)
            for r in demo.steps.all() if r.pk < plan.pk
        ])
        order.steps.create(pk=plan.pk, actor=self.owner, kind="payment",
                           details={"day": "2025-02-29", "direction": "客户到账", "amount": "20"})
        for tab in ("plan", "report"):
            if tab == "report":
                order.steps.create(pk=plan.pk + 1, actor=self.owner, kind="plan", details=plan.details)
            page = self.client.get(self.home)
            target = f"{self.ops}?order={order.pk}&tab={tab}"
            self.assertContains(page, f'href="{target}"')
            detail = self.client.get(target)
            self.assertContains(detail, f"流水 #{plan.pk}")
            self.assertContains(detail, 'id="order-steps"')
