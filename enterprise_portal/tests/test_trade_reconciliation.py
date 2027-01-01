"""M8-01. Synthetic, CSRF-protected order and duty flows on the real views."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class ReconciliationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.tasks = reverse("enterprise-trade-tasks")
        self.today = timezone.localdate()
        self.previous = self.today.replace(day=1) - timedelta(days=1)
        self.order = TradeOrder.objects.create(owner=self.owner, number="M801-A", customer="PRIVATE-BUYER",
                                               currency="CNY", due=flow.day(15))
        self.url = self.shipping + f"?order={self.order.pk}&tab=reconcile"
        self.work = self.tasks + f"?order={self.order.pk}&tab=reconcile"
        self.payment = self.tasks + f"?order={self.order.pk}&tab=payment"

    def snapshot(self):
        from enterprise_portal.trade_reconciliation import finance_state
        return finance_state(self.order, user=self.owner)

    def contract(self, deposit=30):
        self.step("contract", contract="C-1", amount=100, deposit=deposit, deposit_date=self.previous,
                  balance_date=flow.day(9), terms="PRIVATE-TERMS")

    def pay(self, ref, amount, direction="客户到账", day=None):
        return self.step("payment", ref=ref, day=day or self.today, direction=direction,
                         amount=amount, note="PRIVATE-BANK")

    def member(self, name, duty):
        person = get_user_model().objects.create_user(username=name)
        self.step("assign", member=name, duty=duty, method="分配")
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(person)
        url = self.tasks + f"?order={self.order.pk}&tab={duty}"
        self.assertEqual(client.get(url).status_code, 200)
        return client

    def submit(self, row, decision="verify", *, client=None, expected=302, url=None, **changes):
        client = client or self.client
        url = url or (self.url if client is self.client else self.work)
        if "csrftoken" not in client.cookies:
            client.get(url)
        fields = dict(action="finance_review", revision=self.order.revision, payment_id=row.pk,
                      decision=decision, reason="凭据 R-9 已对照", confirmed="on",
                      checked_amount=row.details.get("amount", "") if decision == "verify" else "",
                      csrfmiddlewaretoken=client.cookies["csrftoken"].value)
        before = self.order.revision, self.order.steps.count()
        result = client.post(url, urlencode(fields | changes, doseq=True),
                             content_type="application/x-www-form-urlencoded")
        self.order.refresh_from_db()
        self.assertEqual(result.status_code, expected, result.content[:180])
        increment = int(expected == 302)
        self.assertEqual((self.order.revision, self.order.steps.count()), tuple(x + increment for x in before))
        if increment:
            self.assertEqual(result.url, url + f"#payment-{row.pk}")
            self.assertEqual(self.order.steps.last().kind, "finance_review")
        return result

    def test_owner_path_shows_posted_not_independently_verified(self):
        self.contract()
        self.pay("DEP", 30, day=self.previous)
        self.pay("END", 70)
        self.assertContains(self.client.get(self.step_url("payment")), "应收应付核销")
        page = self.client.get(self.url)
        self.assertContains(page, "待业务核销")
        self.assertContains(page, "不能核销本人登记的流水")
        self.assertFalse(page.context["ledger"]["ar"]["cleared"])
        self.assertEqual(page.context["ledger"]["ar"]["net"], 100)
        self.assertEqual(page.context["ledger"]["ar"]["verified_net"], 0)

    def test_finance_post_business_returns_owner_verifies_then_reopens(self):
        self.contract()
        finance = self.member("cashbook", "payment")
        reviewer = self.member("sales", "reconcile")
        self.assertContains(reviewer.get(self.tasks), "业务核销")
        self.assertContains(reviewer.get(self.tasks + f"?order={self.order.pk}"), "应收应付核销")
        prior = self.order.revision
        response = finance.post(self.payment, dict(direction="客户到账", amount=30, day=self.previous,
            note="PRIVATE-REMIT", ref="BANK-R1", revision=prior, csrfmiddlewaretoken=finance.cookies["csrftoken"].value))
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        first = self.order.steps.last()
        self.assertEqual(first.actor.username, "cashbook")
        page = reviewer.get(self.work)
        self.assertContains(page, "跨月待核销")
        self.assertContains(page, "BANK-R1")
        for text in ("PRIVATE-BUYER", "PRIVATE-TERMS", "PRIVATE-REMIT", "分配本单业务核销"):
            self.assertNotContains(page, text)
        self.assertEqual(finance.get(self.work).status_code, 403)
        self.assertEqual(reviewer.get(self.payment).status_code, 403)
        reason = "回单金额需复查"
        self.submit(first, "return", client=reviewer, reason=reason)
        self.assertContains(finance.get(self.payment), reason)
        self.assertContains(reviewer.get(self.work), "退回核对")
        self.submit(first, "return", client=reviewer, expected=403)
        self.submit(first)
        self.assertContains(finance.get(self.payment), "业务核对 · 已核销")
        data = self.snapshot()
        self.assertEqual((data["ar"]["net"], data["ar"]["verified_net"], data["ar"]["deposit_open"],
                          data["ar"]["balance_open"], data["ar"]["cleared"]), (30, 30, 0, 70, False))
        p = data["payments"][0]
        self.assertEqual((p["id"], p["day"], p["verified_on"]), (first.pk, self.previous, self.today))
        self.assertEqual([h["result"] for h in p["history"]], ["退回核对", "已核销"])
        self.assertNotContains(reviewer.get(self.work), "跨月待核销")
        self.submit(first, "withdraw", client=reviewer, expected=403)
        self.submit(first, "withdraw")
        self.assertContains(reviewer.get(self.work), "跨月待核销")
        self.assertIsNone(self.snapshot()["payments"][0]["verified_on"])
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 1)
        self.assertEqual(self.order.steps.get(pk=first.pk).details, first.details)

    def test_exact_clearance_refund_excess_and_retraction(self):
        self.contract()
        other = self.member("reviewer", "reconcile")
        first = self.pay("D1", "30", day=self.previous)
        last = self.pay("FINAL", "70")
        self.submit(first, expected=403)
        self.submit(last, client=other)
        self.assertFalse(self.snapshot()["ar"]["cleared"])
        self.submit(first, client=other)
        self.assertTrue(self.snapshot()["ar"]["cleared"])
        self.assertContains(self.client.get(self.url), "收退款已逐笔核销，金额相符")
        refund = self.pay("RETURN", "10", "客户退款")
        ar = self.snapshot()["ar"]
        self.assertEqual((ar["net"], ar["verified_net"], ar["open"], ar["cleared"]), (90, 100, 10, False))
        self.submit(refund, client=other)
        extra = self.pay("EXTRA", "11")
        self.submit(extra, client=other)
        self.assertEqual(self.snapshot()["ar"]["open"], -1)
        self.assertContains(other.get(self.work), "超收待核对")
        fix = self.pay("CHANGE", "1", "客户退款")
        self.assertFalse(self.snapshot()["ar"]["cleared"])
        self.submit(fix, client=other)
        self.assertTrue(self.snapshot()["ar"]["cleared"])
        self.submit(first, "withdraw", client=other)
        ar = self.snapshot()["ar"]
        self.assertEqual((ar["net"], ar["verified_net"], ar["cleared"]), (100, 70, False))
        self.submit(first, client=other)
        self.assertTrue(self.snapshot()["ar"]["cleared"])
        self.assertFalse(self.order.steps.filter(kind="release").exists())

    def test_assignment_and_reconciliation_reject_ambiguous_targets(self):
        user = get_user_model().objects.create_user("manual-review")
        fields = dict(member=user.username, duty="reconcile", method="分配", revision=0, csrfmiddlewaretoken=self.csrf)
        for change in (dict(member=["other", user.username]), dict(method=["撤回", "分配"]),
                       dict(duty=["payment", "reconcile"]), dict(revision=["0", "0"])):
            self.assertEqual(self.client.post(self.step_url("assign"), fields | change).status_code, 403)
        self.assertEqual(self.client.get(self.url + "&report=display").status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(csrfmiddlewaretoken=self.csrf, action="settle")).status_code, 403)
        self.assertFalse(self.order.assignments.exists())
        self.assertFalse(self.order.steps.exists())

    def test_duplicate_stale_mixed_parameters_and_role_loss(self):
        self.contract()
        reviewer = self.member("case-review", "reconcile")
        first = self.pay("D1", 30)
        rev = self.order.revision
        for changes in (dict(confirmed="true"), dict(payment_id=[first.pk, first.pk]), dict(reason=["a","b"]),
                        dict(revision=[rev, rev]), dict(decision=["return", "verify"]), dict(action=["finance_review","payment"]),
                        dict(extra="unsafe"), dict(csrfmiddlewaretoken=""), dict(checked_amount=[30, 30])):
            self.submit(first, client=reviewer, expected=403, **changes)
        for changes in (dict(reason=" "), dict(checked_amount=""), dict(checked_amount="NaN"),
                        dict(checked_amount="29.99"), dict(checked_amount="0")):
            self.submit(first, client=reviewer, expected=409, **changes)
        self.assertEqual(reviewer.get(self.work + "&tab=payment").status_code, 403)
        self.assertEqual(reviewer.get(self.work + "&order=" + str(self.order.pk)).status_code, 403)
        self.assertEqual(reviewer.get(self.work, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.pay("LATER", "70")
        self.submit(first, client=reviewer, expected=409, revision=rev)
        self.submit(first, client=reviewer)
        self.submit(first, client=reviewer, expected=403)
        self.step("assign", member="case-review", duty="reconcile", method="撤回")
        self.submit(first, "withdraw", client=reviewer, expected=403)
        self.assertEqual(reviewer.get(self.work).status_code, 403)
        self.assertTrue(self.snapshot()["payments"][0]["verified"])

    def test_order_and_account_boundaries_and_no_self_review_with_two_duties(self):
        from enterprise_portal.trade_reconciliation import finance_state
        self.contract()
        person = self.member("both-duties", "payment")
        self.step("assign", member="both-duties", duty="reconcile", method="分配")
        self.assertEqual(person.post(self.payment, dict(direction="客户到账", amount=100, day=self.today,
            note="凭证", ref="X", revision=self.order.revision, csrfmiddlewaretoken=person.cookies["csrftoken"].value)).status_code, 302)
        self.order.refresh_from_db()
        item = self.order.steps.last()
        self.submit(item, client=person, expected=403)
        second = TradeOrder.objects.create(owner=self.owner, number="M801-B", customer="other", currency="USD", due=self.today)
        foreign = TradeStep.objects.create(order=second, kind="payment", actor=self.owner,
            details=dict(ref="not-mine", day=self.today.isoformat(), direction="客户到账", amount="20"))
        self.submit(foreign, client=person, expected=403)
        self.assertEqual(person.get(self.work.replace(str(self.order.pk), str(second.pk))).status_code, 404)
        self.assertNotContains(person.get(self.work), "not-mine")
        for account in (None, self.other_owner, self.registrar, get_user_model().objects.get(username="both-duties")):
            with self.assertRaises(PermissionDenied):
                finance_state(self.order, user=account)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(self.work).status_code, 403)
        self.submit(item)
        self.assertTrue(self.snapshot()["ar"]["cleared"])

    def test_split_receipt_posts_only_this_share_and_month_and_preserves_existing_forecast(self):
        from enterprise_portal.trade_cash import receivables
        self.contract(deposit=20)
        other = TradeOrder.objects.create(owner=self.owner, number="M801-B", customer=self.order.customer,
                                          currency="CNY", due=self.today)
        TradeStep.objects.create(order=other, kind="contract", actor=self.owner, details=dict(
            amount="80", deposit="0", balance_date=self.today.isoformat()))
        reviewer = self.member("sales-check", "reconcile")
        data = dict(ref="SHARED", direction="客户到账", day=self.previous, receipt_total=90, note="拆分")
        part = self.step("payment", amount=60, **data)
        self.assertEqual(self.client.post(self.step_url("payment").replace(str(self.order.pk), str(other.pk)),
                         dict(data, amount=30, revision=0, csrfmiddlewaretoken=self.csrf)).status_code, 302)
        self.submit(part, client=reviewer)
        ar = self.snapshot()["ar"]
        self.assertEqual((ar["net"], ar["verified_net"], ar["deposit_open"], ar["balance_open"]), (60, 60, 0, 40))
        self.assertEqual([r[1] for r in receivables(self.owner, "CNY") if r[3] == self.order.pk], [40])
        self.assertEqual(self.snapshot()["payments"][0]["day"], self.previous)
        self.assertEqual(other.steps.filter(kind="finance_review").count(), 0)
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 1)

    def test_incomplete_legacy_history_and_old_whole_order_review_are_not_clearance(self):
        self.contract(deposit=0)
        self.pay("PAID", 100)
        TradeStep.objects.create(order=self.order, kind="erp_reconcile", actor=self.owner, details={"basis":{"result":"已核销"}})
        self.assertFalse(self.snapshot()["ar"]["cleared"])
        for details in ({"direction":"客户到账","day":str(self.today),"amount":"NaN","ref":"N"},None):
            if details is None:
                details = []
            TradeStep.objects.create(order=self.order, actor=self.owner, kind="payment", details=details)
        data = self.snapshot()
        self.assertIsNone(data["ar"]["net"])
        self.assertIsNone(data["ar"]["open"])
        self.assertFalse(data["ar"]["cleared"])
        self.assertContains(self.client.get(self.url), "客户流水不完整")
        self.assertNotContains(self.client.get(self.url), "收退款已逐笔核销")

    def test_invalid_historical_split_never_verifies_more_than_the_whole_receipt(self):
        self.contract()
        reviewer = self.member("split-reader", "reconcile")
        TradeStep.objects.create(order=self.order, kind="payment", actor=self.owner, details={
            "direction": "客户到账", "ref": "R", "amount": "100", "receipt_total": "50", "day": str(self.today)})
        snapshot = self.snapshot()
        self.assertTrue(snapshot["ar"]["issue"])
        self.assertFalse(snapshot["ar"]["cleared"])
        self.assertIsNone(snapshot["ar"]["open"])
        self.assertNotContains(reviewer.get(self.work), "确认核销")

    def test_zero_deposit_foreign_order_with_actual_spend_separate_from_receipts(self):
        self.order.currency = "USD"
        self.order.save(update_fields=["currency"])
        self.contract(deposit=0)
        reviewer = self.member("dollar-review", "reconcile")
        row = self.pay("USD-ONLY", 100)
        self.pay("OTHER", 15, "实际支出")
        self.submit(row, client=reviewer)
        snapshot = self.snapshot()
        self.assertTrue(snapshot["ar"]["cleared"])
        self.assertEqual(snapshot["ar"]["net"], 100)
        self.assertEqual(snapshot["ar"]["deposit_open"], 0)
        self.assertIsNone(snapshot["ar"]["deposit_due"])
        self.assertFalse(snapshot["payments"][1]["verified"])
        self.assertEqual(snapshot["ap"], [])
        self.assertContains(reviewer.get(self.work), "无有效采购关联")

    def purchase(self):
        self.step("design", item="A", name="模拟件", request="模拟", spec="10 mm", color="红", qty=100,
                  per_box=5, sample="样")
        line = self.step("material", item="A", material="M1", category="标准件", spare=0, vendor="甲厂",
                         name="材料", purchase="PO-1", tax="含税", arrival=self.today, sequence=1,
                         checks="对样", unit="米", unit_price="1", usage=1)
        self.step("review", decision="核对通过", sample="样", note="合格")
        terms = dict(purchase_group=line.pk, total_cny=100, advance=30, advance_due=self.today,
                     credit_days=60, terms_proof="约定交付")
        self.step("payable", **terms)
        return line, terms

    def test_purchase_advance_credit_starts_at_full_qualified_then_undo_and_relink(self):
        from enterprise_portal.trade_cash import supplier_schedule
        reviewer = self.member("ap-check", "reconcile")
        line, terms = self.purchase()
        deposit = self.pay("AP-D", 30, "实际支出")
        def settle(p, target):
            self.step("payable", action="settle", transaction_ref=p.pk, target_bill=target, basis="模拟采购凭据")
        self.assertNotContains(reviewer.get(self.work), "确认核销")
        settle(deposit, line.pk)
        self.submit(deposit, client=reviewer)
        lot = dict(material="M1", movement="到货验收", day=flow.day(-2), amount=60, bad=0, location="仓",
                   note="验收", lot="X", lot_units=20, draw_pct=10, drawn=2, failed=1, allowed_bad=0, inspection_rule="约定")
        self.step("stock", **lot)
        self.step("stock", **dict(lot, failed=0, day=flow.day(-1)))
        a = self.snapshot()["ap"][0]
        self.assertEqual((a["paid"], a["verified_paid"], a["advance_open"], a["balance_open"]), (30, 30, 0, 70))
        self.assertEqual(a["advance_due"], self.today)
        self.assertIsNone(a["due"])
        self.assertContains(reviewer.get(self.work), "尾款未起算")
        self.step("stock", **dict(lot, lot="Y", amount=40, failed=0, day=self.today))
        a = self.snapshot()["ap"][0]
        self.assertEqual((a["full"], a["due"]), (self.today, self.today + timedelta(days=60)))
        self.assertEqual([(r[0], r[1]) for r in supplier_schedule(self.owner)], [(a["due"], 70)])
        final = self.pay("AP-B", 70, "实际支出")
        settle(final, line.pk)
        self.assertFalse(self.snapshot()["ap"][0]["cleared"])
        self.submit(final, client=reviewer)
        self.assertTrue(self.snapshot()["ap"][0]["cleared"])
        settle(final, "undo")
        self.submit(final, client=reviewer, expected=403)
        a = self.snapshot()["ap"][0]
        self.assertEqual((a["paid"], a["verified_paid"], a["open"], a["cleared"]), (30, 30, 70, False))
        self.assertContains(self.client.get(self.url), "原依据已变化")
        settle(final, line.pk)
        self.assertFalse(self.snapshot()["payments"][-1]["verified"])
        self.submit(final, client=reviewer)
        self.step("payable", **dict(terms, credit_days=45))
        a = self.snapshot()["ap"][0]
        self.assertEqual((a["paid"], a["verified_paid"], a["cleared"], a["due"]), (100, 0, False, flow.day(45)))
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 2)

    def test_purchase_split_foreign_settlement_uses_allocations_once_and_checks_source(self):
        from .test_supplier_payment_distribution import SupplierPaymentDistributionTests as Supplies
        self.expense = Supplies.expense.__get__(self)
        self.split = Supplies.split.__get__(self)
        Supplies.prepare(self, "USD")
        reviewer = self.member("split-buyer", "reconcile")
        posted = Supplies.post(self, self.split(amount_cny="125.10"))
        self.assertEqual(posted.status_code, 302)
        # The shared PO fixture created a different order and used self.url for its settlement page.
        self.url = self.shipping + f"?order={self.order.pk}&tab=reconcile"
        self.work = self.tasks + f"?order={self.order.pk}&tab=reconcile"
        self.assertContains(reviewer.get(self.work), "确认核销")
        self.submit(self.transfer, client=reviewer, expected=409, checked_amount="125.10")
        self.submit(self.transfer, client=reviewer)
        state = self.snapshot()
        self.assertEqual(state["currency"], "USD")
        self.assertEqual([p["amount"] for p in state["payments"]], [Decimal("18.05")])
        self.assertEqual(sum(b["verified_paid"] for b in state["ap"]), Decimal("125.10"))
        self.assertEqual([b["currency"] for b in state["ap"]], ["CNY"]*3)
        self.assertEqual(len(state["payments"][0]["allocations"]), 2)
        self.assertNotContains(self.client.get(self.url), "PRIVATE-TERMS")
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="settle", details={
            "transaction_ref":"9999999","target_bill":"bad","amount_cny":"1","vendor":"甲厂","purchase":"PO-A"})
        state = self.snapshot()
        self.assertTrue(state["ap_issue"])
        self.assertFalse(state["ap"])
        self.assertFalse(state["payments"][0]["verified"])


    def test_finance_state_reads_fresh_does_not_reuse_prefetch_or_accept_unverified_corrections(self):
        from enterprise_portal.trade_reconciliation import finance_state
        self.contract()
        reviewer = self.member("correction", "reconcile")
        row = self.pay("FULL", 100)
        cached = TradeOrder.objects.prefetch_related("steps").get(pk=self.order.pk)
        self.submit(row, client=reviewer)
        self.assertTrue(finance_state(cached, user=self.owner)["ar"]["cleared"])
        refund = self.pay("REFUND", 15, "客户退款")
        replacement = self.pay("REPLACED", 15)
        self.assertFalse(finance_state(cached, user=self.owner)["ar"]["cleared"])
        self.submit(replacement, client=reviewer)
        current = finance_state(cached, user=self.owner)
        self.assertEqual((current["ar"]["open"], current["ar"]["verified_net"], current["ar"]["cleared"]),
                         (0, 115, False))
        self.submit(refund, client=reviewer)
        self.assertTrue(finance_state(cached, user=self.owner)["ar"]["cleared"])
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 3)


class ConcurrentReviewTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_one_order_revision_cannot_produce_two_reviews(self):
        owner = get_user_model().objects.create_superuser("review-owner")
        poster = get_user_model().objects.create_user("review-poster")
        today = timezone.localdate()
        order = TradeOrder.objects.create(owner=owner, number="Concurrent", customer="test", currency="USD", due=today)
        TradeStep.objects.create(order=order, kind="contract", actor=owner,
                                 details=dict(amount="100", deposit="0", balance_date=str(today)))
        item = TradeStep.objects.create(order=order, kind="payment", actor=poster,
            details=dict(day=str(today), direction="客户到账", ref="TO-CHECK", amount="100"))
        url = reverse("enterprise-trade-shipping") + f"?order={order.pk}&tab=reconcile"
        barrier = Barrier(2)
        clients = [EmailVerifiedClient(enforce_csrf_checks=True) for _ in range(2)]
        for client in clients:
            client.force_login(owner)
            self.assertContains(client.get(url), "确认核销")

        def post(client):
            close_old_connections()
            try:
                barrier.wait(timeout=15)
                response = client.post(url, dict(action="finance_review", payment_id=item.pk, decision="verify",
                    reason="凭证", checked_amount=100, revision=0, confirmed="on",
                    csrfmiddlewaretoken=client.cookies["csrftoken"].value))
                return response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(post, clients)), [302, 409])
        order.refresh_from_db()
        self.assertEqual(order.revision, 1)
        self.assertEqual(order.steps.filter(kind="finance_review").count(), 1)
        self.assertEqual(order.steps.filter(kind="payment").count(), 1)
