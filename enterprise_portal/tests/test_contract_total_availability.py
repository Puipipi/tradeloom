"""Unusable historical contract amounts must not certify a balance or permit release."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_cash import forecast, receivables
from enterprise_portal.trade_logic import state
from . import test_payment_evidence_boundaries as ledger


class ContractTotalTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(ledger.IncompletePaymentTests.setUpTestData.__func__)
    verified_client = ledger.IncompletePaymentTests.verified_client
    ready_order = ledger.IncompletePaymentTests.ready_order
    release = ledger.IncompletePaymentTests.release
    url = ledger.IncompletePaymentTests.url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.today = timezone.localdate()
        self.shipping = reverse("enterprise-trade-shipping")
        self.operations = reverse("enterprise-trade-operations")

    def history(self, number, amount, *receipts, currency="USD", owner=None):
        actor = owner or self.owner
        order = TradeOrder.objects.create(owner=actor, number=number, customer="模拟", due=self.today, currency=currency)
        terms = {"balance_date": str(self.today), "deposit": "0"}
        if amount is not None:
            terms["amount"] = amount
        order.steps.create(kind="contract", actor=actor, details=terms)
        for raw in receipts:
            direction = "客户退款" if raw.startswith("-") else "客户到账"
            order.steps.create(kind="payment", actor=actor, details={
                "day": str(self.today), "direction": direction, "amount": raw.lstrip("-"), "ref": "PRIVATE-REF",
            })
        return order

    def test_unavailable_never_becomes_zero_excess_or_a_partial_forecast(self):
        for i, raw in enumerate((None, "", "0", "待核实", "NaN", "-1", "1e9", "1e-7")):
            with self.subTest(amount=raw):
                order = self.history(f"BAD-{i}", raw, "50")
                s = state(order)
                self.assertIsNone(s["balance"])
                self.assertIsNone(s["excess"])
                self.assertFalse(s["can_release"])
                self.assertIn("合同总额", s["payment_issue"])
        valid = self.history("GOOD", "1E+2", "30", "-10")
        other = self.history("OTHER", "100", "100", currency="EUR")
        self.history("FOREIGN", None, currency="EUR", owner=self.other_owner)
        gaps = set()
        self.assertEqual([(amount, pk) for _, amount, _, pk in receivables(self.owner, "USD", incomplete=gaps)],
                         [(Decimal("80"), valid.pk)])
        self.assertEqual(len(gaps), 8)
        self.assertEqual(state(other)["balance"], 0)
        self.assertEqual(forecast(self.owner, self.today, "EUR", Decimal(0), [])["periods"][0]["income"], 0)
        page = self.client.post(self.operations + "?report=risks", {
            "action": "forecast", "currency": "USD", "opening": "0", "csrfmiddlewaretoken": self.csrf,
        })
        self.assertEqual(page.context["cash"]["incomplete"], 8)
        self.assertContains(page, "暂不能试算")
        self.assertNotContains(page, "预计无缺口")
        self.assertNotContains(page, "FOREIGN")

    def test_owner_detail_and_risks_keep_delivery_without_a_false_receivable(self):
        order = self.history("INCOMPLETE", None, "50")
        self.history("OK-USD", "100", "30")
        before = list(order.steps.values_list("pk", "details"))
        report = self.client.get(self.operations + "?report=risks&level=0")
        self.assertEqual(report.context["risks"]["total"], 2)
        self.assertContains(report, "已到交期，未出运", count=2)
        self.assertContains(report, "应收尾款今天到期 · 70 USD")
        self.assertContains(report, f'order={order.pk}&amp;tab=payment">合同总额待核对')
        for path in (self.operations, self.shipping, self.url(order),
                     self.url(order).replace("tab=payment", "tab=release"),
                     f"{self.operations}?order={order.pk}&tab=contract",
                     reverse("enterprise-workbench-overview")):
            page = self.client.get(path)
            self.assertContains(page, "合同总额待核对")
            for text in ("超收 50", "到账超过合同额", "金额已核齐", "超收 · USD", "<b>None</b>"):
                self.assertNotContains(page, text)
        self.assertEqual(list(order.steps.values_list("pk", "details")), before)

    def test_unavailable_amount_blocks_otherwise_ready_release_without_writes(self):
        good = self.ready_order()
        order = TradeOrder.objects.create(owner=self.owner, number="OLD", customer="模拟", currency="CNY", due=good.due)
        ids = {}
        for step in good.steps.exclude(kind="payment"):
            details = step.details.copy()
            for key in ("plan", "offer", "design_id"):
                if key in details:
                    details[key] = type(details[key])(ids[int(details[key])])
            if step.kind == "contract":
                details.pop("amount")
            ids[step.pk] = order.steps.create(kind=step.kind, actor=self.owner, details=details).pk
        snapshot = state(order)
        self.assertTrue(snapshot["ready"])
        self.assertEqual(snapshot["shipment"], "已交提单副本")
        self.assertFalse(snapshot["can_release"])
        before = order.steps.count()
        page = self.release(order)
        self.assertContains(page, "暂不可放单")
        self.assertNotContains(page, "金额已核齐")
        order.refresh_from_db()
        self.assertEqual((order.revision, order.steps.count()), (0, before))
        self.assertFalse(order.steps.filter(kind="release").exists())
        self.assertTrue(state(good)["can_release"])

    def test_invoice_cannot_confirm_an_unavailable_contract_amount(self):
        order = self.history("INVOICE", None)
        design = order.steps.create(actor=self.owner, kind="design", details=dict(
            item="A", name="花带", request="模拟", spec="卷带", color="蓝", qty=50, per_box=50, sample="样"))
        order.steps.create(actor=self.owner, kind="booking_info", details=dict(
            shipper="甲", consignee="乙", load_port="A", unload_port="B", equipment="拼箱",
            terms="FOB A", payment_terms="到付 B", source="模拟"))
        path = self.url(order).replace("tab=payment", "tab=pack")
        before = list(order.steps.values_list("pk", "details"))
        response = self.client.post(path, dict(
            action="invoice_info", invoice_no="001", issued=str(self.today), buyer="买家", seller="卖家",
            sale_terms="模拟", sale_source="内部", extra=0, deduction=0, revision=0,
            csrfmiddlewaretoken=self.csrf, **{f"sale_{design.pk}": 2}))
        self.assertContains(response, "合同总额待核对，暂不能确认成交价。")
        self.assertNotContains(response, "已核对成交总额")
        self.assertEqual(list(order.steps.values_list("pk", "details")), before)

    def test_only_assigned_finance_receives_a_generic_review_notice(self):
        order = self.history("DUTY", "", "50")
        member = get_user_model().objects.create_user("total-member")
        order.assignments.create(member=member, duty="report")
        client = EmailVerifiedClient()
        client.force_login(member)
        route = reverse("enterprise-trade-tasks") + f"?order={order.pk}&tab="
        self.assertNotContains(client.get(route + "report"), "合同总额待核对")
        self.assertEqual(client.get(route + "payment").status_code, 403)
        order.assignments.create(member=member, duty="payment")
        page = client.get(route + "payment")
        self.assertContains(page, "请联系负责人")
        for text in ("合同总额待核对", "PRIVATE-REF", "超收 · USD", "待收 · USD", self.shipping):
            self.assertNotContains(page, text)
        self.assertNotContains(client.get(route + "report"), "请联系负责人")
