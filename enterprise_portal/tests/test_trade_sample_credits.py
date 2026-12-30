"""Synthetic development-fee corrections through the existing owner forms."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class SampleCreditTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.design = dict(item="A", name="模拟丝带", spec="25mm", request="模拟", color="红",
                           qty=100, per_box=50, sample="S29")
        self.fee = dict(item="A", sample_id="S29", edition="新制", plate="100.25", film="25.50",
                        proof_fee="14.25", payer="客户", minimum=100)
        self.open_order("F1", "模拟甲")

    def open_order(self, number, customer):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer=customer,
                                               currency="CNY", due=flow.day(20))
        self.step("design", **self.design)
        self.step("contract", contract=f"C-{number}", amount=1000, deposit=0, balance_date=flow.day(10),
                  terms="模拟条款")

    def record(self, amount, evidence, **changes):
        return self.step("sample", **dict(self.fee, deducted=amount, evidence=evidence, **changes))

    def fees(self, tab="sample"):
        page = self.client.get(self.step_url(tab))
        self.assertEqual(page.status_code, 200)
        snapshot = state(self.order)
        self.assertEqual(snapshot["balance"], 1000)
        self.assertFalse(snapshot["groups"]["payment"])
        return page.context["samples"]

    def check_superseded_copy(self, row, expected):
        url = self.step_url("sample") + f"&copy={row.pk}"
        history = self.client.get(self.step_url("sample"))
        self.assertContains(history, f"copy={row.pk}")
        page = self.client.get(url)
        values = {field.name: field.value() for field in page.context["form"]}
        self.assertEqual(values["evidence"], row.details["evidence"])
        self.assertEqual(values["deducted"], row.details["deducted"])
        revision = self.order.revision
        self.assertEqual(page.context["order"].revision, revision)
        original = list(self.order.steps.filter(kind="sample").values_list("details", flat=True))
        response = self.client.post(url, dict(values, revision=revision, csrfmiddlewaretoken=self.csrf))
        self.order.refresh_from_db()
        self.assertEqual((response.status_code, self.order.revision - revision, self.fees()["applied"]),
                         (200, 0, Decimal(expected)))
        self.assertContains(response, "请核对后填写新的凭据")
        self.assertEqual(response.context["form"]["evidence"].value(), values["evidence"])
        self.assertEqual(list(self.order.steps.filter(kind="sample").values_list("details", flat=True)), original)

    def test_copy_cannot_reinstate_cancelled_partial_credit_with_original_proof(self):
        original = self.record("50.25", "CREDIT-1")
        self.record(0, "CANCEL-1")
        self.check_superseded_copy(original, 0)
        self.record("50.2500", "REVIEWED-1")
        self.assertEqual(self.fees("payment")["available"], Decimal("89.75"))

    def test_copy_of_old_zero_cannot_cancel_a_later_credit(self):
        self.record(20, "CREDIT-1")
        cancellation = self.record(0, "CANCEL-1")
        self.record(35, "CREDIT-2")
        self.check_superseded_copy(cancellation, 35)
        self.record(0, "CANCEL-2")
        self.assertEqual(self.fees()["available"], 140)

    def test_partial_correction_replay_ignores_decimal_format_and_preserves_later_changes(self):
        self.record(80, "FIRST")
        self.record("25.50", "PARTIAL")
        self.record(65, "SECOND")
        self.step("sample", "请核对后填写新的凭据", **dict(self.fee, deducted="25.5000", evidence="PARTIAL"))
        self.assertEqual(self.fees()["applied"], 65)
        self.record("25.50", "REVIEWED")
        self.assertEqual(self.fees()["available"], Decimal("114.50"))

    def test_fee_revisions_and_quantity_recheck_leave_contract_and_payments_unchanged(self):
        revision = self.order.revision
        self.record(50, "FIRST")
        stale = self.client.post(self.step_url("sample"), dict(self.fee, revision=revision, deducted=50,
                                 evidence="FIRST", csrfmiddlewaretoken=self.csrf))
        self.assertContains(stale, "本单已更新")
        self.assertEqual(self.order.steps.filter(kind="sample").count(), 1)
        self.record(50, "FIRST")
        for tab in ("sample", "cost", "contract", "payment"):
            summary = self.fees(tab)
            self.assertEqual((len(summary["lines"]), summary["customer"], summary["applied"],
                              summary["available"]), (1, 140, 50, 90))
        self.step("sample", "调低已抵", **self.fee)
        self.step("sample", "不能超过", **dict(self.fee, deducted=150, evidence="INVALID"))
        self.step("design", **dict(self.design, qty=99, color="蓝"))
        below = self.fees()
        self.assertTrue(below["lines"][0]["review"])
        self.assertEqual((below["applied"], below["available"]), (50, 0))
        self.step("sample", "数量没有达到", **dict(self.fee, deducted=55, evidence="INVALID"))
        self.record(0, "CANCEL")
        self.step("design", **dict(self.design, qty=101))
        self.assertEqual(self.fees()["available"], 140)
        self.step("sample", **dict(self.fee, sample_id="S30", edition="沿用旧版", previous="S29",
                                   plate=0, film=0, proof_fee=8, payer="自担", minimum=""))
        summary = self.fees()
        self.assertEqual((summary["own"], summary["customer"], summary["applied"]), (8, 140, 0))

    def test_repeated_reference_on_another_style_or_sample_is_independent(self):
        self.record(35, "BATCH-REF")
        self.record(0, "CORRECTION")
        self.step("design", **dict(self.design, item="B"))
        self.record(35, "BATCH-REF", item="B")
        self.record(35, "BATCH-REF", sample_id="S30", edition="改版")
        fees = self.fees()
        self.assertEqual((fees["customer"], fees["applied"], fees["available"]), (420, 70, 350))
        self.assertEqual({(line["item"], line["code"]): line["applied"] for line in fees["lines"]},
                         {("A", "S29"): 0, ("B", "S29"): 35, ("A", "S30"): 35})

    def test_same_style_and_proof_on_separate_orders_and_buyers_stay_independent(self):
        original = self.record(35, "BATCH-REF")
        self.record(0, "CORRECTION")
        first = self.order
        for number, buyer in (("F2", "模拟甲"), ("F3", "模拟乙")):
            self.open_order(number, buyer)
            page = self.client.get(self.step_url("sample") + f"&copy={original.pk}")
            self.assertFalse(page.context["form"]["evidence"].value())
            self.record(35, "BATCH-REF")
            self.assertEqual(self.fees()["applied"], 35)
        self.order = first
        self.assertEqual(self.fees()["applied"], 0)
        peer, token = self.verified_client(self.other_owner)
        url = self.step_url("sample") + f"&copy={original.pk}"
        self.assertNotContains(peer.get(url), "BATCH-REF", status_code=404)
        denied = peer.post(url, dict(self.fee, csrfmiddlewaretoken=token, revision=first.revision,
                                     deducted=55, evidence="OTHER"))
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.fees()["applied"], 0)
