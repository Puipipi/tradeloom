"""Owner retrospectives on real order routes, using isolated synthetic records."""
from decimal import Decimal
from html import unescape
import re
from types import SimpleNamespace

from django.test.html import parse_html
from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, TradeEnablement, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_order_review import _delivery, order_review

from . import test_trade_complaint_trace as complaints
from . import test_trade_handoff as flow
from . import test_trade_reconciliation as finance


class RetrospectiveTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    create_sourcing = flow.TradeHandoffTests.create_sourcing
    reply_fields = flow.TradeHandoffTests.reply_fields
    add_reply = flow.TradeHandoffTests.add_reply
    quote_fields = flow.TradeHandoffTests.quote_fields
    post = staticmethod(flow.TradeHandoffTests.post)
    member = finance.ReconciliationTests.member
    submit = finance.ReconciliationTests.submit

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.tasks = reverse("enterprise-trade-tasks")

    def new_order(self, number="REVIEW", due=7):
        self.order = TradeOrder.objects.create(
            number=number, customer="测试", owner=self.owner, currency="CNY", due=flow.day(due))

    def sign(self):
        self.step("contract", contract="TEST", amount=100, deposit=0,
                  balance_date=flow.day(9), terms="模拟")

    def review(self, tab="payment"):
        before = self.order.revision, self.order.steps.count()
        page = self.client.get(self.step_url(tab))
        self.assertContains(page, 'id="order-review"', count=1)
        self.assertContains(page, 'href="#order-review"', count=1)
        self.assertContains(page, "trade-retrospective.css", count=1)
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.count()), before)
        section = page.content.decode().split('id="order-review"', 1)[1].split("</section>", 1)[0]
        return page.context["order_review"]["board"], section

    def test_review_stays_off_unpriced_orders_and_respects_holds(self):
        self.new_order()
        self.assertNotContains(self.client.get(self.step_url("cost")), "trade-retrospective")
        self.sign()
        snapshot = state(self.order)
        with self.assertNumQueries(0):
            self.assertIsNone(order_review(self.order, dict(snapshot, payment_issue=True), None))
            self.assertIsNone(order_review(self.order, dict(snapshot, adjustments={"ar_hold": True}), None))
            self.assertIsNotNone(order_review(self.order, snapshot, None))
        board, html = self.review()
        self.assertIsNone(board["verified_net"])
        self.assertNotIn("<progress", html)
        self.assertIn("暂无客户流水", html)
        self.assertIn("尚无抽检记录", html)
        self.assertIn("收支净额不是实际利润", html)

    def test_linked_quote_exposes_target_and_returns_to_the_exact_revision(self):
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        _, response = flow.TradeHandoffTests.quote(self, sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        url = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        response = self.client.post(url, dict(number="Q", due=flow.day(14), confirm_quote="on",
                                              csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.order = TradeOrder.objects.get()
        _, html = self.review("cost")
        self.assertRegex(html, r"报价目标毛利率</dt><dd>[\d.]+%")
        self.assertIn("报价减预计成本", html)
        self.assertIn(f"draft={draft.pk}&amp;revision=1", html)
        self.assertNotIn("实际毛利率", html)

    def test_amount_and_count_follow_verification_and_withdrawal(self):
        self.new_order()
        self.sign()
        self.url = self.shipping + f"?order={self.order.pk}&tab=reconcile"
        self.work = self.tasks + f"?order={self.order.pk}&tab=reconcile"
        self.payment = self.tasks + f"?order={self.order.pk}&tab=payment"
        reviewer = self.member("review-staff", "reconcile")
        row = self.step("payment", day=flow.day(), direction="客户到账", amount=90, note="对照", ref="R")
        self.step("payment", day=flow.day(), direction="客户退款", amount=10, note="对照", ref="F")
        expense = self.step("payment", day=flow.day(), direction="实际支出", amount=7, note="包装",
                            ref="E", expense_budget=5)
        before, html = self.review()
        self.assertEqual((before["verified_net"], before["verified_count"]), (0, 0))
        self.assertIn("登记净收 80", html)
        self.assertIn('value="0" max="2"', html)
        self.assertIn("实付 7，预计 5，差额 2", html)
        self.assertEqual(html.count(f'#order-entry-{expense.pk}"'), 1)
        self.assertIn(f'id="trr-payment-{expense.pk}"', html)
        self.submit(row, client=reviewer)
        board, html = self.review("cost")
        self.assertEqual((board["verified_net"], board["verified_count"]), (Decimal("90"), 1))
        self.assertIn('value="1" max="2"', html)
        self.assertIn(f"tab=reconcile#payment-{row.pk}", html)
        self.assertContains(self.client.get(self.url), f'id="payment-{row.pk}"')
        self.assertTrue(board["customer_rows"][-1]["verified"])
        snapshot = state(self.order)
        with self.assertNumQueries(0):
            self.assertEqual(order_review(self.order, snapshot, None)["board"]["verified_net"], 90)
        self.submit(row, "withdraw")
        self.assertEqual(self.review()[0]["verified_net"], 0)
        self.assertNotContains(reviewer.get(self.work), "trade-retrospective")

    def test_sales_lesson_persists_on_this_order_and_stopped_followup_has_no_date(self):
        self.new_order()
        self.sign()
        fields = dict(channel="展会", segment="批发商", source="展会纪要", preference="偏好<样品>小包装")
        self.step("lead", stage="老客维护", next_date=flow.day(3), action="确认下一批包装规格", **fields)
        board, html = self.review("cost")
        self.assertFalse(board["stopped"])
        self.assertIn("确认下一批包装规格", html)
        self.assertIn("偏好&lt;样品&gt;小包装", html)
        self.assertIn(f"下次跟进 {flow.day(3)}", html)
        self.assertIn(f"?order={self.order.pk}&amp;tab=lead#step-form", html)
        self.assertContains(self.client.get(self.step_url("lead")), 'id="step-form"')
        self.step("lead", stage="拒绝联系", action="已明确拒绝", next_date=flow.day(1), **fields)
        board, html = self.review()
        self.assertTrue(board["stopped"])
        self.assertIn("拒绝联系 · 不安排联系", html)
        self.assertNotIn("确认下一批包装规格", html)
        self.assertNotIn(f"下次跟进 {flow.day(1)}", html)
        self.new_order("OTHER")
        self.sign()
        self.assertNotIn("偏好&lt;样品&gt;小包装", self.review()[1])

    def test_hidden_domain_links_and_notes_are_absent(self):
        self.new_order()
        self.sign()
        self.step("lead", channel="展会", segment="批发商", source="依据", stage="暂停", action="销售专用备注")
        phase = TradeEnablement.objects.create(owner=self.owner, mode="production")
        _, html = self.review()
        for marker in ("销售专用备注", "tab=lead", "tab=contract", "tab=cost"):
            self.assertNotIn(marker, html)
        phase.mode = "sales"
        phase.save()
        _, html = self.review()
        self.assertIn("销售专用备注", html)
        for marker in ("班组改进记录", "tab=plan", "tab=report", "tab=pack", "tab=quality"):
            self.assertNotIn(marker, html)

    def test_reinspection_and_rework_do_not_double_count(self):
        plan, = flow.TradeHandoffTests.prepare_reports(self)
        self.sign()
        fields = dict(plan=plan.pk, day=flow.day(), operator="班", hours=2, waste=0)
        first = self.step("report", **fields, good=97, bad=3, used=100, report_kind="首报",
                          note="换色后先检查首卷")
        repair = self.step("report", **fields, good=3, bad=0, used=0, report_kind="返工", first_report=first.pk)
        quality = dict(item="A", day=flow.day(), checked=10, note="核对色卡")
        self.step("quality", **quality, defects=1, decision="待返工")
        self.assertEqual(self.review()[0]["waiting"], 1)
        latest = self.step("quality", **quality, defects=0, decision="复检通过")
        board, html = self.review()
        self.assertEqual((board["reports"], board["rework"], board["waiting"]), (2, 1, 0))
        self.assertEqual([x.pk for x in board["inspections"]], [latest.pk])
        self.assertIn("换色后先检查首卷", html)
        self.assertIn(f"tab=report#order-entry-{first.pk}", html)
        self.assertIn(f"tab=report#order-entry-{repair.pk}", html)
        self.assertContains(self.client.get(self.step_url("report")), f'id="order-entry-{first.pk}"')
        self.assertIn("复检通过", html)
        self.assertNotIn("抽检 20 件", html)

    def test_signed_order_distinguishes_open_plan_forecast_from_departure(self):
        flow.TradeHandoffTests.prepare_reports(self)
        self.sign()
        self.order.due = flow.day(-2)
        self.order.save(update_fields=["due"])
        board, html = self.review()
        self.assertIn("已过交期 2 天，未见出运记录", html)
        self.assertEqual(len(board["late_plans"]), 1)
        self.assertIn("预计超过交期", html)
        self.assertNotIn("天出运", html)
        saved = [point["row"].pk for point in board["milestones"]]
        self.assertEqual(saved, sorted(saved))

    def test_bill_of_lading_never_replaces_a_recorded_departure(self):
        self.new_order(due=-4)
        def shipment(*days):
            rows = [SimpleNamespace(details={"stage":"已出运", "day":day}) for day in days]
            rows.append(SimpleNamespace(details={"stage":"已交提单副本", "day":str(flow.day())}))
            return _delivery(self.order, {"groups":{"ship":rows}, "shipment":"已交提单副本"}, flow.day())
        self.assertEqual(shipment(str(flow.day(-2)))["label"], "晚 2 天出运")
        self.assertEqual(shipment(str(flow.day(-6)))["label"], "提前 2 天出运")
        self.assertEqual(shipment(str(flow.day(-4)))["label"], "交期当天出运")
        for days in ((), ("invalid",), (str(flow.day(2)),), (str(flow.day()), str(flow.day()))):
            self.assertIn("待核对", shipment(*days)["label"])

    def test_nested_evidence_opens_for_actuals_and_anchors_are_unique(self):
        self.new_order("长单号" * 24)
        self.sign()
        item = self.step("payment", day=flow.day(), direction="客户到账", amount=100, note="核对", ref="IN")
        url = self.step_url("payment") + "&actuals=1"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        content = page.content.decode()
        start = content.index('<section class="trade-retrospective"')
        root = parse_html(content[start:content.index("</section>", start) + len("</section>")])

        def elements(node):
            yield node
            for child in node.children:
                if not isinstance(child, str):
                    yield from elements(child)

        nodes = list(elements(root))
        attrs = [dict(n.attributes) for n in nodes]
        ids = [a["id"] for a in attrs if "id" in a]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn(f"trr-payment-{item.pk}", ids)
        self.assertIn("actuals", ids)
        for node in nodes:
            if node.name == "details":
                self.assertEqual(node.children[0].name, "summary")
                a = dict(node.attributes)
                if a.get("id") in ("order-review", "actuals") or a.get("class") == "trr-evidence":
                    self.assertIn("open", a)
        self.assertEqual(sum("trr-card" in a.get("class", "").split() for a in attrs), 4)
        self.assertFalse(any(n.name in ("iframe", "script") for n in nodes))
        self.assertEqual([a.get("value") for a in attrs if a.get("name") == "action"], ["review_actuals"])
        for a in attrs:
            href = a.get("href", "")
            if "?order=" in href:
                self.assertIn(f"?order={self.order.pk}&", href)

    def test_latest_case_and_resolution_link_back_to_scoped_form(self):
        plan, = flow.TradeHandoffTests.prepare_reports(self)
        self.sign()
        self.step("report", plan=plan.pk, day=flow.day(), operator="班", hours=4,
                  good=100, bad=0, used=100, waste=0)
        self.step("quality", item="A", day=flow.day(), checked=8, defects=0, decision="通过", note="核对色卡")
        self.step("pack", item="A", first=21, length=40, width=30, height=20, net=9,
                  gross=10, marks="模拟", confirmed_marks="on")
        for i, stage in enumerate(("已订舱", "已报关", "已出运"), start=1):
            self.step("ship", stage=stage, day=flow.day(), ref=f"S-{i}", note="出运依据")
        case = complaints.ComplaintTraceTests.report(self, "外箱压痕")
        self.assertEqual(self.review()[0]["open_cases"], 1)
        updated = complaints.ComplaintTraceTests.report(
            self, "外箱压痕", prior=case.pk, status="已结案", outcome="客户确认改用加厚外箱", follow_up="")
        board, html = self.review()
        self.assertEqual((len(board["cases"]), board["open_cases"]), (1, 0))
        self.assertEqual(board["delivery"]["sent"], flow.day())
        self.assertEqual([p["title"] for p in board["milestones"] if p["tab"] == "ship"],
                         ["已订舱", "已报关", "已出运"])
        self.assertIn("客户确认改用加厚外箱", html)
        link = next(unescape(x) for x in re.findall(r'href="([^"]+)"', html) if f"case={updated.pk}#" in x)
        self.assertEqual(link, self.step_url("pack") + f"&case={updated.pk}#complaint")
        page = self.client.get(link)
        self.assertContains(page, 'id="complaint"')
        self.assertEqual(str(page.context["complaint_form"]["prior"].value()), str(updated.pk))
        self.assertNotIn(f"case={case.pk}#", html)
