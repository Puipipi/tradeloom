"""Legacy receipt review on actual owner routes, using synthetic rows."""
from django.urls import reverse
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class LegacyReceiptReview(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    pricing_case = flow.TradeHandoffTests.pricing_case
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        self.url = self.step_url("documents") + "&kind=payment"

    def movement(self, **fields):
        return self.order.steps.create(actor=self.order.owner, kind="payment", details={
            "direction": "客户到账", "day": "2026-01-02", "amount": 10, **fields})

    def post(self, **fields):
        response = self.client.post(self.url, dict(fields, revision=self.order.revision,
                                                    csrfmiddlewaretoken=self.csrf))
        self.order.refresh_from_db()
        return response

    def paper(self, amount="10"):
        response = self.post(action="read", batch="QA",
            pasted=f"凭证号\t金额\t币种\t日期\nAbC\t{amount}\t{self.order.currency}\t2026-01-02")
        self.assertEqual(response.status_code, 302)
        return self.order.steps.get(kind="paper").pk

    def test_no_reference_is_not_a_match(self):
        for missing in ({}, {"ref": 7}, {"ref": None}, {"ref": "  "}):
            self.movement(**missing)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.paper()
        page = self.client.get(self.url)
        self.assertContains(page, "尚未找到本单同号流水")
        self.assertNotIn("payment_id", page.context["pending"][0])

    def test_numeric_amount_and_difference(self):
        self.movement(ref="ABC", amount=10.3)
        source = self.paper("10.2")
        self.assertContains(self.client.get(self.url), "同号流水金额为 10.3")
        self.assertContains(self.post(action="confirm", source=source), "有未解决的问题")
        self.assertFalse(self.order.steps.filter(kind="paper_check").exists())

    def test_duplicate_reference_is_not_last_wins(self):
        source = self.paper()
        self.movement(ref="ABC", amount="5")
        self.movement(ref="abc", amount="10")
        self.assertContains(self.client.get(self.url), "多条同号流水")
        self.assertContains(self.post(action="confirm", source=source), "有未解决的问题")
        self.assertFalse(self.order.steps.filter(kind="paper_check").exists())

    def test_unique_receipt_then_ambiguity_keeps_history_only(self):
        entry = self.movement(ref="ABC", amount=10.3)
        source = self.paper("10.30")
        self.assertContains(self.client.get(self.url), "与已登记到账一致")
        self.assertEqual(self.post(action="confirm", source=source).status_code, 302)
        saved = self.order.steps.get(kind="paper_check")
        self.assertEqual(saved.details["snapshot"]["payment_id"], entry.pk)
        self.movement(ref="abc", amount="10.30")
        page = self.client.get(self.url)
        self.assertContains(page, "多条同号流水")
        self.assertNotIn("payment_id", page.context["checked"][0])
        self.assertEqual(self.order.steps.get(kind="paper_check").details, saved.details)

    def test_export_keeps_unreadable_movement_without_disclosing_to_assignee(self):
        import json
        from io import BytesIO
        from zipfile import ZipFile
        from django.contrib.auth import get_user_model
        from enterprise_portal.testing import EmailVerifiedClient
        record = self.order.steps.create(actor=self.owner, kind="payment", details=["legacy-ref"])
        member = get_user_model().objects.create_user(username="test-receipt-finance")
        self.order.assignments.create(member=member, duty="payment")
        colleague = EmailVerifiedClient()
        colleague.force_login(member)
        denied = colleague.post(self.url, {"action": "evidence", "revision": self.order.revision})
        self.assertIn(denied.status_code, (403, 404))
        self.assertNotContains(denied, "legacy-ref", status_code=denied.status_code)
        response = self.post(action="evidence")
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(b"".join(response.streaming_content))) as pack:
            self.assertIn("未填编号，无法比对原件", pack.read("01-先看这里.txt").decode("utf-8-sig"))
            self.assertIn("流水结构待核对", pack.read("02-操作与凭据.txt").decode())
            rows = [json.loads(r) for r in pack.read("03-原始记录.jsonl").splitlines()]
            self.assertEqual(next(r["details"] for r in rows if r["number"] == record.pk), record.details)

    def test_invalid_amount_with_same_reference_never_means_verified(self):
        self.movement(ref="abc", amount="10")
        self.movement(ref="ABC", amount=None)
        source = self.paper()
        page = self.client.get(self.url)
        self.assertContains(page, "多条同号流水")
        self.assertNotContains(page, "与已登记到账一致")
        self.assertContains(self.post(action="confirm", source=source), "有未解决的问题")
