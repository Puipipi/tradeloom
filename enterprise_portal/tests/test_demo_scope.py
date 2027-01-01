"""Check both privacy entries, the practice page and the normal owner dashboard."""
from html import unescape
import re

from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeOrder
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class DemoScopeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    customer, vendor, amount = "Customer&4389", "Supplier-5726", "81735.62"
    hourly, unit, piece = "67.8912", "0.678912", "1.742913"
    hint = "ContactHint-7846"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.home = reverse("enterprise-workbench-overview")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Order-5284", customer=self.customer,
                                               currency="CNY", due=flow.day(4))
        self.step("design", item="A", name="Ribbon", request="Test", spec="Roll", color="Blue",
                  qty=100, per_box=50, sample="Sample")
        self.step("offer", vendor=self.vendor, item="A", position="固定", reference="Test", unit="码",
                  price="48.9371", tax="含税含运", moq=20, need=100, extra=0, lead=2, quality="稳定", priority="价格")
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=self.hourly, factor=100)
        self.step("contract", contract="Contract-3498", amount=self.amount, deposit=0,
                  balance_date=flow.day(6), terms="Test")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor=self.vendor,
                  name="Thread", purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样",
                  unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="Sample", note="Checked")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=flow.day(), amount=100,
                      bad=0, location="Store", note="Checked")
        plan = self.step("plan", item="A", process="卷带", station="Line", operator="Team", start=flow.day(),
                         task_sample="Sample", machines=1, workers=1, rate=100, sequence=1)
        report = self.step("report", plan=plan.pk, used=100, good=100, operator="Team",
                           day=flow.day(), hours=3, bad=0, waste=0)
        self.wages = self.step_url("report") + "&wages=1"
        response = self.client.post(self.wages, dict(action="work_rate", report_id=report.pk,
            method="按合格件", wage_rate=self.piece, shift="早班", payee="Worker-2385", evidence="Checked",
            revision=self.order.revision, csrfmiddlewaretoken=self.csrf, confirm="on"))
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        TradeContact.objects.create(owner=self.owner, kind="suppliers", label=self.vendor,
                                    specialty=self.hint, next_day=flow.day())

    def display(self, path):
        return self.client.post(path + "?report=display",
                                dict(csrfmiddlewaretoken=self.csrf, selected_order=self.order.pk))

    def check_document(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        # Inspect the complete HTML including titles, hints, hidden nodes, links and ARIA attributes.
        body = unescape(response.content.decode())
        for value in (self.customer, self.vendor, self.amount, self.hourly, self.unit, self.piece,
                      self.hint, self.order.number, str(self.order.pk), "48.9371", "Worker-2385",
                      "生意进度", "老板常用业务", "jr-chart", "<script"):
            self.assertNotIn(value, body)
        return body

    def test_private_views_hide_all_four_classes_and_keep_working_data(self):
        baseline = self.order.revision
        for path in (self.ops, self.shipping):
            self.assertIn("本单已登记的环节", self.check_document(self.display(path)))
        self.assertIn("模拟资料 · 仅本页", self.check_document(self.client.get(self.ops + "?report=practice")))
        # The authorized full page and refresh fragment remain ordinary working surfaces.
        home = self.client.get(self.home)
        refresh = self.client.get(self.home, HTTP_X_TRADELOOM_PANEL=ui_policy_snapshot(self.owner)["ui_revision"])
        for body in (home.content.decode(), refresh.json()["html"]):
            for value in (self.customer, self.vendor, self.hint, self.amount, 'aria-label="老板常用业务"'):
                self.assertIn(value, unescape(body))
        self.assertContains(self.client.get(self.step_url("offer")), self.vendor)
        labor = self.client.get(self.step_url("labor"))
        for value in (self.hourly, self.unit):
            self.assertContains(labor, value)
        self.assertContains(self.client.get(self.wages), self.piece)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, baseline)

    def test_scope_is_clear_before_entry_and_at_the_start_of_display(self):
        for tab in ("offer", "payment"):
            with self.subTest(tab=tab):
                page = self.client.get(self.step_url(tab))
                button = re.search(r'<form action="\?report=display".*?<button([^>]*)>([^<]+)</button>',
                                   page.content.decode(), re.S)
                self.assertIsNotNone(button)
                self.assertIn("仅本单进度", button[2])
                self.assertIn("工作总览和其他窗口", button[1])
                for label in ("客户", "供应商", "金额", "工价"):
                    self.assertIn(label, button[1])
                body = self.check_document(self.display(page.wsgi_request.path))
                self.assertIn("工作总览", body.split("<section>")[0])
                self.assertIn("请先结束对外展示", body)
