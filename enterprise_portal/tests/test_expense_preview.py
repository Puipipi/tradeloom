"""Contract between the local fee preview and the existing owner payment form."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class ExpensePreviewTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("expense-preview")
        self.client.force_login(self.owner)
        self.today = timezone.localdate()
        self.order = TradeOrder.objects.create(
            owner=self.owner, number="Q03-01", customer="样例", currency="CNY", due=self.today,
        )
        self.order.steps.create(actor=self.owner, kind="contract", details={
            "amount": "5000", "deposit": "0", "balance_date": str(self.today + timedelta(days=7)),
        })
        self.url = reverse("enterprise-trade-shipping") + f"?order={self.order.pk}&tab=payment"

    def test_preview_is_only_for_owner_payment_and_has_no_submitting_controls(self):
        def partial(tab, limited):
            return render_to_string("enterprise_portal/expense_preview.html", {
                "tab": tab, "limited": limited, "order": self.order,
            }).strip()

        self.assertFalse(partial("payment", True))
        self.assertFalse(partial("ship", False))
        html = partial("payment", False)
        self.assertIn('data-currency="CNY"', html)
        self.assertIn("expense-preview.js", html)
        self.assertNotIn("<form", html)
        self.assertNotIn(" name=", html)
        original, reader = html.split("<details data-receipt-ocr hidden>")
        self.assertEqual(original.count('type="button"'), 2)
        self.assertEqual(reader.count('type="button"'), 3)
        self.assertIn('type="file" accept="image/png,image/jpeg" autocomplete="off" disabled', reader)
        self.assertIn("receipt-ocr/v1/reader.js", reader)
        self.assertNotIn(" form=", reader)
        page = self.client.get(self.url)
        self.assertContains(page, 'id="step-form"', count=1)
        for name in ("day", "direction", "amount", "expense_lines", "ref"):
            self.assertIn(name, page.context["form"].fields)

    def test_user_submitted_breakdown_preserves_total_reference_and_budget_boundary(self):
        data = dict(direction="实际支出", day=self.today, amount="1377", ref="QA-01",
                    note="示例", expense_lines="850 拖车\n27 过磅\n500 报关", revision=0)
        self.assertContains(self.client.post(self.url, dict(data, amount=1400)), "与流水金额不一致")
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertContains(self.client.post(self.url, dict(data, revision=1)), "该流水号已登记")
        saved = self.order.steps.get(kind="payment").details
        self.assertEqual(saved["expense_lines"], data["expense_lines"])
        self.assertFalse(saved.get("expense_budget"))
        page = self.client.get(self.url)
        self.assertEqual(page.context["outflow"], 1377)
        self.assertEqual(page.context["balance"], 5000)

    def test_owner_compares_only_this_orders_expenses_with_no_ledger_writes(self):
        data = dict(direction="实际支出", day=self.today, amount="1377", ref="QA-01", note="PRIVATE-NOTE",
                    evidence="PRIVATE-PATH", expense_lines="850 拖车\n27 过磅\n500 报关", revision=0)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        for index, direction in enumerate(("客户到账", "客户退款"), 1):
            self.assertEqual(self.client.post(self.url, dict(direction=direction, day=self.today, amount="1377",
                ref=f"BUYER-{index}", note="模拟", revision=index)).status_code, 302)
        peer = get_user_model().objects.create_superuser("expense-peer")
        for owner, code, currency in [(peer, "FOREIGN", "CNY"), (self.owner, "OTHER", "CNY"),
                                       (self.owner, "DOLLAR", "USD")]:
            order = TradeOrder.objects.create(owner=owner, number=code, customer="模拟", currency=currency, due=self.today)
            order.steps.create(actor=owner, kind="payment", details=dict(data, ref=code, day=str(self.today)))
        self.order.refresh_from_db()
        before = self.order.revision, self.order.steps.count()
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["outflow"], 1377)
        self.assertEqual(page.context["balance"], 5000)
        self.assertTrue("data-expense-comparison" in page.content.decode(),
                        "Owner preview has an actual expense and buyer entries but offers no payment comparison")
        ledger = page.context["expense_ledger"]
        self.assertEqual([row["ref"] for row in ledger], ["QA-01"])
        self.assertEqual(ledger[0]["lines"], [["850", "拖车"], ["27", "过磅"], ["500", "报关"]])
        self.assertNotIn("PRIVATE-", str(ledger))
        self.assertContains(page, 'id="expense-ledger"', count=1)
        self.order.refresh_from_db()
        self.assertEqual(before, (self.order.revision, self.order.steps.count()))
        self.client.force_login(peer)
        self.assertNotContains(self.client.get(self.url), "expense-ledger", status_code=404)

    def test_supplier_history_free_text_and_limited_finance_access_stay_separate(self):
        def add(ref, **values):
            return self.order.steps.create(actor=self.owner, kind="payment", details=dict(
                direction="实际支出", ref=ref, amount="60", day=str(self.today), note="PRIVATE-NOTE", **values))

        payment = add("SUPPLIER")
        add("STAFF", expense_lines="60 PRIVATE-PERSON")
        add("WRONG-CURRENCY", currency="USD")
        link = dict(transaction_ref=str(payment.pk), target_bill="1", vendor="PRIVATE-VENDOR",
                    purchase="PRIVATE-PO", amount_cny="60")
        for target, state in (("1", "linked"), ("undo", "withdrawn")):
            self.order.steps.create(actor=self.owner, kind="settle", details=dict(link, target_bill=target))
            page = self.client.get(self.url)
            ledger = page.context["expense_ledger"]
            self.assertEqual(len(ledger), 2)
            self.assertEqual(ledger[0], {"ref": "SUPPLIER", "supplier": state})
            self.assertEqual(ledger[1]["lines"], [])
            self.assertNotIn("PRIVATE-", str(ledger))
        worker = get_user_model().objects.create_user(username="expense-limited")
        self.order.assignments.create(member=worker, duty="payment")
        self.client.force_login(worker)
        limited = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=payment"
        page = self.client.get(limited)
        self.assertNotContains(page, "expense-ledger")
        self.assertNotContains(page, "data-expense-comparison")
        self.assertNotIn("expense_ledger", page.context)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_missing_old_reference_and_nontext_detail_cannot_turn_into_a_match(self):
        from enterprise_portal.expense_comparison import expense_ledger

        data = dict(direction="实际支出", day=str(self.today), amount="60", expense_lines=["PRIVATE"])
        rows = expense_ledger({"disbursements": {"1": data}, "links": {}}, "CNY")
        self.assertEqual(rows[0]["ref"], "")
        self.assertEqual(rows[0]["lines"], [])
        self.assertNotIn("PRIVATE", str(rows))
