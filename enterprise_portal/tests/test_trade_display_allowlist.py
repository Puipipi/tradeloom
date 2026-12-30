"""Check the entire masked document against synthetic orders with equal stage presence."""
from html import unescape
import re

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


STAGES = {
    "design": "款式与规格", "offer": "供应商报价", "labor": "工时登记", "cost": "成本核算",
    "draft": "报价草稿", "contract": "合同登记", "material": "备料", "review": "指令核对",
    "stock": "出入库", "plan": "排产", "report": "生产日报", "quality": "验货",
    "pack": "装箱", "ship": "订舱与出运", "payment": "收支登记", "release": "放单",
}


class DisplayAllowlistTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()

    def order(self, marker, kinds):
        order = TradeOrder.objects.create(owner=self.owner, number=f"#{marker} / ０１２３",
                                          customer=f"零售&贸易<{marker}> «Δ» 🧵", market=marker,
                                          currency="EUR", due=workflow.day(7))
        for kind in kinds:
            order.steps.create(actor=self.owner, kind=kind, details={
                "customer_part": f"={marker}(1+1)", "material": f"藏青/{marker} 2.5寸",
                "lot": marker + "-A12", "vendor": "🏭 " + marker, "operator": marker,
                "progress": marker + " 98%", "status": marker + " 已结清", "decision": marker,
                "note": f"</small><b>{marker}</b>\u202e", "result": marker + " 已出运",
                "details": {"partner": marker}, "unit_cost": "5738.912345", "reference": marker,
            })
        return order

    def display(self, part, order):
        path = reverse("enterprise-trade-" + part)
        response = self.client.post(path + "?report=display", {
            "csrfmiddlewaretoken": self.csrf, "selected_order": order.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("noindex", response["X-Robots-Tag"])
        body = unescape(response.content.decode())
        self.assertEqual(re.findall(r'<a href="([^"]+)"', body), [path])
        self.assertEqual(len(re.findall(r"<a\b", body)), 1)
        self.assertEqual(body.count("data-tl-panel-home"), 1)
        self.assertRegex(body, r'(?s)<details>[^<]*<summary>退出隐私展示</summary>[^<]*<p>[^<]*</p>\s*'
                               r'<a href="[^"]+" data-tl-panel-home="1">[^<]+</a>\s*</details>')
        for text in (str(order.pk), order.market, order.customer, self.owner.username, str(order.due),
                     "5738.912345", "U-UNLISTED", "98%", "已结清", "已出运", "selected_order", "<script", "<form"):
            self.assertNotIn(text, body)
        return response.content

    def test_booking_and_outgoing_expense_do_not_imply_departure_or_payment_received(self):
        order = self.order("PENDING", [])
        order.steps.create(actor=self.owner, kind="ship", details={"stage": "已订舱"})
        order.steps.create(actor=self.owner, kind="payment", details={"direction": "实际支出"})
        bodies = [self.display("shipping", order).decode(),
                  self.client.get(reverse("enterprise-trade-operations") + "?report=display&scope=overview").content.decode()]
        for html in bodies:
            self.assertIn("订舱与出运", html)
            self.assertIn("收支登记", html)
            self.assertNotIn(">收款<", html)
            self.assertNotIn(">出运<", html)
            self.assertNotIn("实际支出", html)

    def test_only_fixed_stage_labels_and_presence_leave_the_order(self):
        first = self.order("SYN-A-Д", [*STAGES, "U-UNLISTED", "payment"])
        second = self.order("SYN-B-乙", reversed(STAGES))
        for part in ("operations", "shipping"):
            body = self.display(part, first)
            self.assertEqual(body, self.display(part, second))
            self.assertEqual(re.findall(r"<small>([^<]*)</small><b>([^<]*)</b>", body.decode()),
                             [(label, "有记录") for label in STAGES.values()])

    def test_unlisted_status_and_repeated_stages_never_create_extra_progress(self):
        blank = self.order("ZERO", [])
        other = self.order("HIDDEN", ["U-UNLISTED", "complaint", "claim", "invoice_info"])
        active = self.order("ACTIVE", ["plan", "plan", "report", "ship", "U-UNLISTED"])
        for part in ("operations", "shipping"):
            self.assertEqual(self.display(part, blank), self.display(part, other))
            body = self.display(part, active).decode()
            labels = re.findall(r"<small>([^<]*)</small><b>([^<]*)</b>", body)
            self.assertEqual(labels, [(label, "有记录" if kind in {"plan", "report", "ship"} else "暂无记录")
                                      for kind, label in STAGES.items()])

    def test_foreign_order_and_multiple_selections_are_refused_on_both_routes(self):
        first, second = self.order("LOCAL-A", ["design"]), self.order("LOCAL-B", ["release"])
        peer, token = self.verified_client(self.other_owner)
        for part in ("operations", "shipping"):
            url = reverse("enterprise-trade-" + part) + "?report=display"
            denial = peer.post(url, dict(csrfmiddlewaretoken=token, selected_order=first.pk))
            self.assertEqual(denial.status_code, 404)
            self.assertNotContains(denial, first.market, status_code=404)
            invalid = dict(csrfmiddlewaretoken=self.csrf, selected_order=[first.pk, second.pk])
            self.assertEqual(self.client.post(url, invalid).status_code, 403)
        for order in (first, second):
            order.refresh_from_db()
            self.assertEqual((order.revision, order.steps.count()), (0, 1))
