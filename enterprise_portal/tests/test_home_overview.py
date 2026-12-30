"""Exercise the desktop overview through its existing verified-session routes."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import PurchaseReturn, TradeContact, TradeOrder, TradeStep
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase


class HomeOverviewTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = get_user_model().objects.create_user("overview-owner")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.peer = get_user_model().objects.create_superuser("overview-peer")
        cls.home = reverse("enterprise-workbench-overview")
        cls.ops = reverse("enterprise-trade-operations")
        cls.dates = reverse("enterprise-deadlines")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.today = timezone.localdate()

    def order(self, number, days, *, owner=None, signed=True, stages=()):
        order = TradeOrder.objects.create(
            owner=owner or self.owner, number=number, customer="样例客户", currency="USD",
            due=self.today + timedelta(days=days),
        )
        if signed:
            order.steps.create(actor=order.owner, kind="contract", details={
                "amount": "100", "deposit": "0", "balance_date": str(self.today + timedelta(days=30)),
            })
        for stage in stages:
            order.steps.create(actor=order.owner, kind="ship", details={"stage": stage})
        return order

    def test_private_overview_same_stage_flags_are_byte_identical_across_owners_and_volumes(self):
        from enterprise_portal.models import OrderAttachment

        url = self.ops + "?report=display&scope=overview"
        empty = self.client.get(url)
        self.assertEqual(empty.status_code, 200)
        once = self.order("low-volume", 3)
        OrderAttachment.objects.create(step=once.steps.get(), content=b"hidden workspace")
        once.steps.create(actor=self.owner, kind="sensitive-custom-label", details={"vendor": "not-for-display"})
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first.content, empty.content)
        for i in range(4):
            other = TradeOrder.objects.create(owner=self.peer, number=f"other-{i}", customer="Other private name",
                currency="JPY", market="Other market", due=self.today + timedelta(days=30))
            other.steps.create(actor=self.peer, kind="contract", details={"amount": "418122.89", "unit_cost": "8.63"})
        self.client.force_login(self.peer)
        second = self.client.get(url)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.content, first.content)
        other.steps.create(actor=self.peer, kind="quality", details={"reference": "never rendered"})
        self.assertNotEqual(self.client.get(url).content, second.content)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).content, first.content)

    def test_empty_home_keeps_actions_and_has_no_filled_bars(self):
        page = self.client.get(self.home)
        self.assertContains(page, 'class="jr-metric', count=3)
        self.assertContains(page, 'class="jr-value">0</strong>', count=3)
        self.assertNotContains(page, 'class="jr-fill"')
        self.assertContains(page, '还没有单据')
        for url in (
            self.ops + "?new=1", self.ops + "?report=risks", self.dates, self.dates + "?pending=1",
            self.ops + "?directory=buyers", self.ops + "?directory=suppliers", self.ops + "?directory=staff",
            reverse("enterprise-trade-shipping"), reverse("enterprise-owner-quote-drafts"),
            reverse("enterprise-owner-quote-sourcing"), reverse("enterprise-dot"),
        ):
            self.assertContains(page, f'href="{url}"')
        self.assertContains(page, 'href="#record-new"')
        self.assertContains(page, 'href="#record-log"')
        self.assertContains(page, 'href="#owner-quote-entry-title"')
        self.assertContains(page, 'enterprise_portal/registration-tabs.js', count=1)
        self.assertNotContains(page, 'class="record-switch"')

    def test_recent_order_matches_shipping_after_overpayment_and_refund(self):
        order = self.order("HOME-OVER", 3)
        shipping = reverse("enterprise-trade-shipping")
        page = self.client.get(self.home)
        self.assertContains(page, "<span>待收 100 USD</span>")
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": page.context["snapshot_version"]}
        for revision, (direction, amount, expected) in enumerate((
            ("客户到账", "105.125", "超收 5.125 USD"),
            ("客户退款", "5.125", "待收 0.000 USD"),
            ("客户退款", "2.25", "待收 2.250 USD"),
        )):
            response = self.client.post(f"{shipping}?order={order.pk}&tab=payment", {
                "revision": revision, "direction": direction, "day": self.today,
                "amount": amount, "ref": f"HOME-{revision}", "note": "合成测试",
            })
            self.assertEqual(response.status_code, 302)
            detail = self.client.get(shipping)
            self.assertContains(detail, f"<span>{expected}</span>")
            page = self.client.get(self.home)
            self.assertNotContains(page, "待收 -")
            self.assertContains(page, f"<span>{expected}</span>")
            snapshot = self.client.get(self.home, **headers).json()
            self.assertIn(f"<span>{expected}</span>", snapshot["html"])
            self.assertNotIn("待收 -", snapshot["html"])
            headers["HTTP_X_TRADELOOM_VERSION"] = snapshot["version"]

    def test_delivery_window_matches_signed_unshipped_orders_beyond_recent_five(self):
        self.order("older", -2)
        self.order("today", 0, stages=("已订舱", "已报关"))
        self.order("tomorrow", 1)
        self.order("last", 7)
        self.order("later", 8)
        self.order("inquiry", 1, signed=False)
        self.order("shipped", 0, stages=("已出运",))
        self.order("copy", -1, stages=("已出运", "已交提单副本"))
        self.order("private", 1, owner=self.peer)
        page = self.client.get(self.home)
        self.assertNotContains(page, "older")
        self.assertNotContains(page, "private")
        self.assertContains(page, "已到交期 2 · 未来 7 天 2")
        self.assertContains(page, 'class="jr-value">4</strong>')
        self.assertContains(page, 'class="jr-fill" width="2"', count=2)
        report = self.client.get(self.ops + "?report=risks")
        self.assertContains(report, "已到交期，未出运", count=2)
        self.assertContains(report, "一周内交货", count=2)

    def test_form_submissions_refresh_metrics_and_drill_through_without_editing(self):
        initial = self.client.get(self.home)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": initial.context["snapshot_version"]}
        self.assertEqual(self.client.get(self.home, **headers).status_code, 204)
        self.assertEqual(self.client.post(self.ops + "?new=1", {
            "number": "SHIP-01", "customer": "示例", "currency": "USD", "due": self.today,
        }).status_code, 302)
        order = TradeOrder.objects.get(owner=self.owner)
        self.assertEqual(self.client.post(f"{self.ops}?order={order.pk}&tab=contract", {
            "revision": 0, "contract": "C-01", "amount": 100, "deposit": 0,
            "balance_date": self.today + timedelta(days=15), "terms": "合成测试",
        }).status_code, 302)
        self.assertEqual(self.client.post(self.dates + "?new=1", {
            "action": "save", "title": "登记参展", "category": "展会", "contact": "示例",
            "lead_days": 0, "due": self.today,
        }).status_code, 302)
        PurchaseReturn.objects.create(order=order, vendor="甲厂", purchase="PO1", sent=self.today)
        TradeContact.objects.create(owner=self.owner, kind="buyers", label="需跟进", next_day=self.today)
        TradeContact.objects.create(owner=self.owner, kind="buyers", label="已停联", next_day=self.today, status="拒绝联系")
        TradeContact.objects.create(owner=self.peer, kind="buyers", label="他人联系", next_day=self.today)
        changed = self.client.get(self.home, **headers)
        self.assertIn("no-store", changed["Cache-Control"])
        html = changed.json()["html"]
        self.assertIn("已到交期 1 · 未来 7 天 0", html)
        self.assertIn("客户档案 0 · 名录 1", html)
        self.assertIn("事项提醒 1 · 待跟进采购 1", html)
        self.assertIn("需跟进", html)
        for fragment in ("已停联", "他人联系", "<script", "<form", 'class="jr-fill" width="0"'):
            self.assertNotIn(fragment, html)
        self.assertContains(self.client.get(self.dates + "?pending=1"), "登记参展")
        self.assertContains(self.client.get(self.ops + "?report=risks&agenda=1"), "需跟进")
        self.assertEqual(TradeStep.objects.filter(order=order).count(), 1)

    def test_unverified_restricted_and_revoked_roles_do_not_get_owner_totals(self):
        self.order("owner-only-order", 0)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(self.home).status_code, 302)
        first = self.client.get(self.home)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": first.context["snapshot_version"]}
        self.owner.groups.add(Group.objects.get(name="服务运维员"))
        self.assertNotContains(self.client.get(self.home, **headers), "owner-only-order")
        registrar = get_user_model().objects.create_user("overview-registrar")
        registrar.groups.add(Group.objects.get(name="工厂登记员"))
        for user in (self.owner, registrar, get_user_model().objects.create_user("overview-no-access")):
            self.client.force_login(user)
            page = self.client.get(self.home)
            self.assertNotContains(page, 'class="jr-metric')
            self.assertNotContains(page, "owner-only-order")
            self.assertNotContains(page, "?report=risks")
            self.assertContains(page, "当前账号无权查看经营概览")
            if user == registrar:
                self.assertContains(page, 'href="#record-new"')
                self.assertContains(page, 'href="#record-log"')
