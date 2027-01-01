"""Synthetic operations only. A walkthrough is a reproducible document, never a saved order."""
from html import unescape
from itertools import product
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal import trade_practice
from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class PracticeScenarioTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.base = self.ops + "?report=practice"
        self.selected = self.base + "&qty=135&vendor=2&margin=20"
        self.order = TradeOrder.objects.create(owner=self.owner, number="PRIVATE-REF-783",
            customer="PRIVATE-CUSTOMER-239", currency="USD", due=flow.day(10))

    def page(self, url):
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertIn("noindex", response["X-Robots-Tag"])
        html = unescape(response.content.decode())
        for value in (self.order.number, self.order.customer, self.owner.username, str(self.order.pk),
                      "<script", "localStorage", 'method="post"', "csrfmiddlewaretoken"):
            self.assertNotIn(value, html)
        self.assertIn("模拟资料 · 仅本页", html)
        self.assertIn("其他窗口", html)
        self.assertIn("练习条件和进度不存入账户", html)
        # The desktop host supplies a live shortcut unless the page owns its exit.
        self.assertEqual(html.count('data-tl-panel-home='), 1)
        self.assertEqual(html.count(f'href="{self.ops}"'), 1)
        exit_panel = html.split('<details><summary>退出模拟练习</summary>', 1)[1].split('</details>', 1)[0]
        self.assertIn("请先停止对外展示", exit_panel)
        for label in ("生产与采购", "采购询价", "＋ 新建询盘或订单", "不带入样例"):
            self.assertIn(label, exit_panel)
        self.assertIn(f'<a data-tl-panel-home="1" href="{self.ops}">结束演示，回到单据列表', exit_panel)
        sql = "\n".join(q["sql"].lower() for q in captured)
        for table in ("enterprise_portal_trade", "workbench_customer", "enterprise_portal_businessquote",
                      "enterprise_portal_ownercustomer", "enterprise_portal_ownersupplier"):
            self.assertNotIn(table, sql)
        return html

    def link(self, html, rel):
        matches = re.findall(fr'<a rel="{rel}" href="([^"]+)"', html)
        self.assertEqual(len(matches), 1, rel)
        self.assertTrue(matches[0].startswith("?report=practice&"))
        return self.ops + matches[0]

    def test_full_walk_follows_local_links_and_preserves_each_boundary(self):
        first = self.page(self.selected + "&paid=100&cargo=copy")
        url = self.link(first, "start")
        previous = []
        for i, (stage, fact) in enumerate((
            ("quote", "5.7639 元"), ("deposit", "233.44 元"), ("stock", "余料 8.1 米"),
            ("inspect", "发现 1 件不合格"), ("pack", "第 5 箱 · 每箱 15 件"),
            ("ship", "请先交提单副本"), ("copy", "还要收齐 544.69 元"),
            ("paid", "可以交给负责人复核放单"), ("release", "模拟放单完成"),
        ), 1):
            self.assertEqual(parse_qs(urlsplit(url).query), dict(report=["practice"], walk=[stage],
                qty=["135"], vendor=["2"], margin=["20"]))
            html = self.page(url)
            self.assertIn(f"第 {i} / 9 步", html)
            self.assertIn(fact, html)
            if stage == "inspect":
                self.assertIn("暂不能出运", html)
            if stage == "pack":
                self.assertIn("复检通过", html)
            if stage != "release":
                self.assertNotIn("模拟放单完成", html)
            if stage != "paid":
                self.assertNotIn("可以交给负责人复核放单", html)
            if previous:
                self.assertEqual(self.link(html, "prev"), previous[-1][0])
            previous.append((url, html))
            if stage != "release":
                url = self.link(html, "next")
        self.assertNotIn('rel="next"', html)
        self.assertIn("778.13 元", html)
        self.assertIn('href="?report=practice">恢复初始样例', html)
        self.assertEqual(self.page(self.link(html, "prev")), previous[-2][1])
        self.assertEqual(self.page(previous[3][0]), previous[3][1])
        self.assertIn("暂不能放单", self.page(self.base))
        self.assertContains(self.client.get(self.ops), self.order.number)
        baseline = self.order.revision
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, baseline)
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertFalse(TradeStep.objects.exists())

    def test_first_order_and_sourcing_have_no_example_values_after_exit(self):
        client, _ = self.verified_client(self.other_owner)
        last = client.get(self.base + "&qty=240&vendor=3&margin=25&walk=release")
        self.assertContains(last, "模拟放单完成")
        self.assertContains(last, f'data-tl-panel-home="1" href="{self.ops}"', count=1)
        listing = client.get(self.ops)
        self.assertContains(listing, "＋ 新建询盘或订单")
        self.assertNotContains(listing, self.order.number)
        order = listing.context["new"]
        self.assertFalse(order.is_bound)
        for name in ("number", "customer", "market", "due", "carton_limit"):
            self.assertFalse(order[name].value(), name)
        path = reverse("enterprise-owner-quote-sourcing")
        self.assertContains(listing, f'href="{path}">采购询价</a>')
        inquiry = client.get(path)
        self.assertContains(inquiry, "新建询价需求")
        self.assertFalse(inquiry.context["prefill"])
        self.assertFalse(any(inquiry.context["initial"].values()))
        self.assertFalse(inquiry.context["quantities"])
        self.assertFalse(TradeOrder.objects.filter(owner=self.other_owner).exists())
        self.assertFalse(TradeStep.objects.exists())

    def test_parameter_boundaries_and_existing_role_and_method_guards(self):
        target = self.selected + "&walk=release"
        self.assertIn("模拟放单完成", self.page(target))
        for invalid in ("&walk=ship", "&qty=135", "&report=display", "&cargo=copy", "&paid=100",
                        "&order=" + str(self.order.pk), "&next=/", "&buyer=private", "&released=1"):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.get(target + invalid).status_code, 403)
        for invalid in ("&walk=", "&walk=unknown", "&walk=RELEASE", "&walk=release&stage=paid"):
            self.assertEqual(self.client.get(self.selected + invalid).status_code, 403)
        self.assertEqual(self.client.get(target.replace("qty=135", "qty=136")).status_code, 403)
        self.assertEqual(self.client.post(target, {"csrfmiddlewaretoken": self.csrf}).status_code, 403)
        self.assertEqual(self.client.get(target, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.client.get(target.replace(self.ops, reverse("enterprise-trade-shipping"))).status_code, 403)
        registrar = EmailVerifiedClient(enforce_csrf_checks=True)
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(target).status_code, 403)
        self.assertFalse(TradeStep.objects.exists())

    def test_replay_validates_each_event_and_never_reads_the_database(self):
        def replay(qty, vendor, margin, stage):
            query = QueryDict(f"report=practice&qty={qty}&vendor={vendor}&margin={margin}&walk={stage}")
            with self.assertNumQueries(0):
                return trade_practice.practice(query).content.decode()

        with patch.object(trade_practice, "validate", wraps=trade_practice.validate) as validate:
            result = replay(120, 3, 25, "release")
        self.assertIn("1056.00 元", result.replace(",", ""))
        self.assertNotIn("（尾箱）", replay(120, 3, 25, "pack"))
        self.assertIn("8.8000 元", replay(120, 3, 25, "quote"))
        calls = validate.call_args_list
        self.assertEqual([c.args[2] for c in calls],
            ["design", "offer", "labor", "cost", "contract", "payment", "material", "review",
             "stock", "stock", "plan", "report", "quality", "quality", "pack",
             "ship", "ship", "ship", "ship", "payment", "release"])
        self.assertEqual([c.args[1]["stage"] for c in calls if c.args[2] == "ship"],
                         ["已订舱", "已报关", "已出运", "已交提单副本"])
        self.assertTrue(calls[-1].args[3]["can_release"])
        self.assertEqual(calls[-1].args[3]["balance"], 0)
        self.assertFalse(calls[-2].args[3]["can_release"])
        self.assertFalse(calls[13].args[3]["ready"])
        self.assertTrue(calls[15].args[3]["ready"])
        for qty, vendor, margin in product((120, 135, 240), (2, 3), (20, 25)):
            with self.subTest(qty=qty, vendor=vendor, margin=margin):
                self.assertIn("模拟放单完成", replay(qty, vendor, margin, "release"))

    def test_different_sessions_share_no_choice_or_business_state(self):
        other, _ = self.verified_client(self.other_owner)
        before = self.client.get(self.base).content
        different = self.base + "&qty=120&vendor=3&margin=25&walk=paid"
        self.assertIn("可以交给负责人复核放单", self.page(different))
        self.assertEqual(other.get(self.base).content, before)
        self.assertEqual(other.get(different).content, self.client.get(different).content)
        self.assertEqual(self.client.get(self.base).content, before)
        self.assertFalse(TradeStep.objects.exists())
