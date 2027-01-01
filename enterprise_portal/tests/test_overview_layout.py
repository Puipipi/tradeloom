"""Live server rendering contracts for the limited portal and refreshed owner pane."""
from datetime import timedelta
from html.parser import HTMLParser

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, Task


class Anchors(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.links = {}
        self.in_link = False
        self.feed(response)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a":
            if self.in_link:
                raise AssertionError("Nested dashboard links")
            self.in_link = True
            if attributes.get("id", "").startswith("jr-"):
                self.links[attributes["id"]] = attributes

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_link = False


class OverviewLayoutTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = User.objects.create_user("overview-layout")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.overview = reverse("enterprise-workbench-overview")
        cls.home = reverse("enterprise-home")
        cls.ops = reverse("enterprise-trade-operations")
        cls.bridge = reverse("enterprise-erp-bridge")
        cls.drafts = reverse("enterprise-owner-quote-drafts")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def test_owner_can_open_reconciliation_and_quote_entries_without_creating_an_order(self):
        page = self.client.get(self.overview)
        for url in (self.ops + "?workspace=erp", self.bridge, self.drafts):
            with self.subTest(url=url):
                self.assertContains(page, f'href="{url}"')
                result = self.client.get(url)
                self.assertEqual(result.status_code, 200)
        self.assertFalse(TradeOrder.objects.filter(owner=self.owner).exists())

    def test_full_and_refreshed_pane_retain_independent_dated_drilldowns(self):
        first = self.client.get(self.overview)
        self.assertContains(first, 'aria-label="待办与交期提醒"')
        self.assertContains(first, 'id="overview-redacted-copy"', count=1)
        self.assertContains(first, 'form="overview-redacted-copy"', count=1)
        self.assertContains(first, '还没有单据')
        self.assertContains(first, f'href="{self.bridge}"')
        self.assertContains(first, f'href="{self.drafts}"')
        today = timezone.localdate()
        order = TradeOrder.objects.create(owner=self.owner, number="PANE-01", customer="客户<批次>",
                                          currency="EUR", due=today)
        order.steps.create(actor=self.owner, kind="contract", details={
            "amount": "12.50", "deposit": "0", "balance_date": str(today + timedelta(days=3)),
        })
        fragment = self.client.get(
            self.overview, HTTP_X_TRADELOOM_PANEL=ui_policy_snapshot(self.owner)["ui_revision"],
            HTTP_X_TRADELOOM_VERSION=first.context["snapshot_version"],
        ).json()["html"]
        self.assertNotIn("<form", fragment)
        self.assertNotIn("还没有单据", fragment)
        self.assertIn("客户&lt;批次&gt;", fragment)
        self.assertIn("待收 12.50 EUR", fragment)
        self.assertIn(f'href="{self.bridge}"', fragment)
        self.assertIn("本单复盘", fragment)
        for html in (first.content.decode(), fragment):
            links = Anchors(html).links
            self.assertEqual(len(links), 6)
            for metric, parts in (("delivery", ("reached", "upcoming")), ("contact", ("customer", "directory"))):
                for part in ("", *parts):
                    key = "jr-" + metric + ("-" + part if part else "")
                    segment = "&segment=" + part if part else ""
                    self.assertEqual(links[key]["href"],
                                     f"{self.ops}?report=risks&reminder={metric}{segment}&asof={today}")
                    self.assertTrue(links[key]["aria-label"])

    def test_enterprise_home_shows_bounded_rows_and_authorized_links(self):
        now = timezone.now()
        batches = [Task.objects.create(title=f"示例批次-{n}", mode="test", status="awaiting_confirmation",
                                       created_at=now + timedelta(seconds=n), updated_at=now) for n in range(21)]
        Product.objects.create(task=batches[-1], position=1, sku="00017", name="包装<小号>",
                               created_at=now, updated_at=now)
        page = self.client.get(self.home)
        self.assertContains(page, '本页 20 批')
        self.assertContains(page, '本页 1 条')
        self.assertNotContains(page, batches[0].pk)
        self.assertContains(page, "00017")
        self.assertContains(page, "包装&lt;小号&gt;")
        self.assertContains(page, f'href="{self.bridge}"')
        self.assertContains(page, f'href="{self.drafts}"')
        detail = reverse("enterprise-batch-detail", args=[batches[-1].pk])
        self.assertContains(page, f'href="{detail}"')
        self.assertEqual(self.client.get(detail).status_code, 200)

    def test_registrar_and_ops_conflicts_hide_links_and_financial_rows(self):
        TradeOrder.objects.create(owner=self.owner, number="OWNER-ONLY", customer="Private",
                                  currency="EUR", due=timezone.localdate())
        for role in ("工厂登记员", "服务运维员"):
            with self.subTest(role=role):
                group = Group.objects.get(name=role)
                self.owner.groups.add(group)
                self.client.force_login(self.owner)
                for url in (self.overview, self.home):
                    page = self.client.get(url)
                    for value in ("OWNER-ONLY", self.bridge, self.drafts, 'id="jr-title"', 'class="eh-ledger"'):
                        self.assertNotContains(page, value)
                self.assertEqual(self.client.get(self.bridge).status_code, 403)
                self.owner.groups.remove(group)

    def test_private_display_is_only_presence_and_explicit_return(self):
        order = TradeOrder.objects.create(owner=self.owner, number="HIDDEN-77", customer="NeverShow",
                                          currency="USD", due=timezone.localdate())
        order.steps.create(actor=self.owner, kind="contract", details={"amount": "331.23"})
        page = self.client.get(self.ops + "?report=display&scope=overview")
        self.assertContains(page, 'class="od-present"', count=1)
        self.assertContains(page, "暂无记录", count=15)
        self.assertContains(page, "请只分享此窗格")
        self.assertContains(page, 'data-tl-panel-home="1"', count=1)
        for value in (order.customer, order.number, str(order.pk), "331.23", self.bridge, "<script", "<form"):
            self.assertNotContains(page, value)

    def test_balances_reconcile_on_shipping_and_snapshot_without_losing_precision(self):
        today = timezone.localdate()
        order = TradeOrder.objects.create(owner=self.owner, number="BAL-35", customer="测试",
                                          currency="USD", due=today)
        order.steps.create(actor=self.owner, kind="contract", details={
            "amount": "100", "deposit": "0", "balance_date": str(today + timedelta(days=5)),
        })
        first = self.client.get(self.overview)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": first.context["snapshot_version"]}
        shipping = reverse("enterprise-trade-shipping")
        for revision, (direction, amount, expected) in enumerate((
            ("客户到账", "105.125", "超收 5.125 USD"),
            ("客户退款", "5.125", "待收 0.000 USD"),
            ("客户退款", "2.25", "待收 2.250 USD"),
        )):
            result = self.client.post(f"{shipping}?order={order.pk}&tab=payment", {
                "revision": revision, "direction": direction, "day": today, "amount": amount,
                "ref": f"BAL-{revision}", "note": "合成测试",
            })
            self.assertEqual(result.status_code, 302)
            self.assertContains(self.client.get(shipping), expected)
            self.assertContains(self.client.get(self.overview), f"<span>{expected}</span>")
            current = self.client.get(self.overview, **headers).json()
            self.assertIn(f"<span>{expected}</span>", current["html"])
            self.assertNotIn("待收 -", current["html"])
            headers["HTTP_X_TRADELOOM_VERSION"] = current["version"]
