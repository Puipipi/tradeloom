"""V34 owner cards. Synthetic persisted movements, existing routes, real permission checks."""
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import AnonymousUser, Group, User
from django.db import OperationalError, connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from enterprise_portal.erp_metrics import owner_cards
from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.policy import can_view_business_workflows
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures


class ErpMetricsTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.today = timezone.localdate()
        self.shipping = reverse("enterprise-trade-shipping")
        self.ops = reverse("enterprise-trade-operations")

    def order(self, number, currency="CNY", owner=None, customer="Synthetic"):
        return TradeOrder.objects.create(owner=owner or self.owner, number=number, customer=customer,
                                         currency=currency, due=self.today)

    def step(self, order, kind, **fields):
        return order.steps.create(actor=order.owner, kind=kind, details=fields)

    def payment(self, order, ref, amount, direction="客户到账", **changes):
        data = dict(ref=ref, amount=amount, direction=direction, day=self.today.isoformat(), note="Private memo")
        return self.step(order, "payment", **(data | changes))

    def ship(self, order, stage):
        return self.step(order, "ship", stage=stage, day=self.today.isoformat(), ref="Private shipping ref")

    def test_shape_empty_and_named_verified_destinations(self):
        cards = owner_cards(self.owner)
        self.assertEqual([c["title"] for c in cards], ["业务单与出运", "放单待确认", "本月净收款", "本月实际支出"])
        for card in cards:
            self.assertEqual(set(card), {"title", "value", "scope", "as_of", "href", "detail", "state"})
            self.assertTrue(all(isinstance(v, str) and v for v in card.values()))
            self.assertEqual(card["state"], "empty")
            self.assertIn("本账号", card["scope"])
            self.assertEqual(card["as_of"], self.today.isoformat())
            target = urlsplit(card["href"])
            self.assertFalse(target.netloc or target.scheme)
            self.assertTrue(target.path.startswith("/enterprise/"))
            self.assertIn(resolve(target.path).url_name, ("enterprise-trade-operations", "enterprise-trade-shipping"))
            self.assertEqual(self.client.get(card["href"]).status_code, 200)
        self.assertEqual(cards[2]["value"], "暂无流水")
        self.assertContains(self.client.get(self.ops + "?report=practice"), "模拟")
        self.assertEqual(owner_cards(self.owner), cards)

    def test_distinct_order_latest_shipping_pending_and_release_are_independent(self):
        a, b, c = self.order("A"), self.order("B"), self.order("C")
        self.order("inquiry")
        member = User.objects.create_user("multi-duty")
        for duty in ("report", "payment"):
            TradeAssignment.objects.create(member=member, order=a, duty=duty)
        TradeAssignment.objects.create(member=User.objects.create_user("second-worker"), order=a, duty="report")
        for order in (a, b):
            for stage in ("已订舱", "已出运", "已出运", "已交提单副本"):
                self.ship(order, stage)
        self.step(a, "release", channel="电放")
        self.ship(c, "已出运")
        self.ship(c, "已报关")  # Superseding legacy record. Use the latest status.
        self.payment(b, "F", "100")
        self.assertEqual(owner_cards(member), [])
        orders, waiting, receipts, spending = owner_cards(self.owner)
        self.assertEqual((orders["value"], waiting["value"]), ("4 单 · 已出运 2 单", "1 单"))
        self.assertIn("不代表签收", orders["detail"])
        self.assertEqual(waiting["href"], f"{self.shipping}?order={b.pk}&tab=release")
        self.assertEqual(self.client.get(waiting["href"]).status_code, 200)
        self.assertEqual(receipts["value"], "100 CNY")
        self.assertEqual(spending["state"], "empty")
        self.step(b, "release", channel="电放")
        self.step(b, "release", channel="电放")
        refreshed = owner_cards(self.owner)
        self.assertEqual(refreshed[0], orders)
        self.assertEqual(refreshed[1]["value"], "0 单")
        self.assertEqual(refreshed[1]["href"], self.shipping)
        self.assertEqual(refreshed[2], receipts)

    def test_real_allocations_refund_expense_readback_no_reference_or_review_cash(self):
        a, b = self.order("A"), self.order("B")
        for order in (a, b):
            self.step(order, "contract", amount="100", deposit="0", balance_date=str(self.today))

        def submit(order, ref, direction, amount, **extra):
            order.refresh_from_db()
            url = f"{self.shipping}?order={order.pk}&tab=payment"
            data = dict(csrfmiddlewaretoken=self.csrf, revision=order.revision, ref=ref, note="Private memo",
                        day=str(self.today), direction=direction, amount=amount, **extra)
            return self.client.post(url, data)

        self.assertEqual(submit(a, "WIRE", "客户到账", "60", receipt_total="100").status_code, 302)
        self.assertEqual(submit(b, "wire", "客户到账", "40", receipt_total="100").status_code, 302)
        self.assertEqual(submit(a, "REFUND", "客户退款", "4.123456").status_code, 302)
        self.assertEqual(submit(b, "BILL", "实际支出", "12", expense_type="包材", expense_budget="100",
                                expense_lines="5 甲\n7 乙", evidence="Private file").status_code, 302)
        before = owner_cards(self.owner)
        self.assertEqual([c["value"] for c in before[2:]], ["95.876544 CNY", "12 CNY"])
        self.assertIn("到账 100 CNY", before[2]["detail"])
        self.assertIn("4.123456 CNY", before[2]["detail"])
        self.assertEqual([c["state"] for c in before[2:]], ["ready", "ready"])
        for kind in ("paper", "paper", "paper_check", "finance_review", "cash_review",
                     "erp_reconcile", "settle", "release_copy", "attachment", "work_rate"):
            self.step(a, kind, ref="WIRE", amount="999999", day=str(self.today), direction="客户到账")
        self.assertEqual(owner_cards(self.owner), before)
        page = self.client.get(before[2]["href"])
        self.assertEqual(page.context["turnover"]["series"][-1]["amounts"],
                         ["100", "4.123456", "12", "83.876544"])
        self.assertNotIn("Private", str(before))
        self.assertNotIn("WIRE", str(before))

    def test_currency_and_owner_period_and_unknown_day(self):
        a, b = self.order("A"), self.order("B", "USD")
        peer = self.order("A", owner=self.other_owner)
        self.payment(peer, "R", "99999", day="2024-02-01")
        self.ship(peer, "已交提单副本")
        self.payment(a, "R", "1E+2", day="2024-02-01")
        self.payment(a, "Q", "12", "实际支出", day="2024-02-10", evidence="private file")
        self.payment(b, "R2", "0.000001", day="2024-02-29")
        self.payment(b, "R3", "15.15", "实际支出", day="2024-02-27")
        self.payment(b, "R4", "900", day="2024-01-31")
        self.payment(b, "R5", "901", day="2024-03-01")
        with patch("enterprise_portal.erp_metrics.timezone.localdate", return_value=date(2024, 2, 29)):
            cards = owner_cards(self.owner)
            self.assertEqual(cards[0]["value"], "2 单 · 已出运 0 单")
            self.assertEqual(cards[2]["value"], "100 CNY · 0.000001 USD")
            self.assertEqual(cards[3]["value"], "12 CNY · 15.15 USD")
            self.assertEqual(cards[2]["state"], "ready")
            self.assertIn("2024-02-01", cards[2]["scope"])
            self.assertEqual(cards[3]["state"], "incomplete")
            self.assertIn("1 笔未填凭证位置", cards[3]["detail"])
            self.assertNotIn("99999", str(cards))
            self.assertEqual(owner_cards(self.other_owner)[2]["value"], "99999 CNY")
            self.assertEqual(parse_qs(urlsplit(cards[2]["href"]).query), {"report": ["turnover"], "currency": ["CNY"]})
            self.payment(a, "BAD", "997", day="2024-02-30")
            self.payment(a, "BAD2", "998", day=None)
            updated = owner_cards(self.owner)
            self.assertEqual(updated[2]["value"], cards[2]["value"])
            self.assertEqual(updated[2]["state"], "incomplete")
            self.assertIn("2 笔日期", updated[2]["detail"])

    def test_incomplete_history_and_missing_sources_are_not_zero_or_approval(self):
        a = self.order("bad")
        self.step(a, "ship", stage="已交提单副本")
        self.step(self.order("other"), "ship", stage="unknown")
        self.payment(a, "ref", "NaN")
        self.payment(a, "legacy", "-7")
        self.payment(a, "unknown", "4", "旧记录")
        self.payment(a, "mismatch", "88", currency="USD")
        self.payment(self.order("missing", ""), "none", "20")
        self.payment(a, "after", "88", day=self.today.replace(day=1).isoformat() + "Z")
        a.steps.create(actor=self.owner, kind="payment", details=["invalid"])
        cards = owner_cards(self.owner)
        self.assertTrue(all(c["state"] == "incomplete" for c in cards))
        self.assertIn("2 单进度", cards[0]["detail"])
        self.assertEqual(cards[1]["value"], "1 单")
        self.assertEqual([c["value"] for c in cards[2:]], ["待核对", "待核对"])
        self.assertIn("7 笔日期", cards[2]["detail"])
        self.payment(a, "", "1")
        self.payment(a, None, "1")
        updated = owner_cards(self.owner)
        self.assertEqual(updated[2]["value"], "2 CNY")
        self.assertIn("2 笔未填流水号", updated[2]["detail"])

    def test_ambiguous_same_ref_or_excess_allocations_never_inflate_totals(self):
        a, b = self.order("A"), self.order("B")
        self.payment(a, "ok", "25")
        self.payment(a, "repeat", "11")
        self.payment(a, " REPEAT ", "11")
        self.payment(a, "large", "57", receipt_total="100")
        self.payment(b, "large", "44", receipt_total="100")
        self.payment(a, "other", "15", receipt_total="100")
        self.payment(self.order("C", customer="Different"), "other", "5", receipt_total="100")
        self.payment(a, "old", "15")
        self.payment(b, "OLD", "15", day="2001-01-01")
        self.payment(a, "not-a-total", "3", receipt_total="broken")
        result = owner_cards(self.owner)[2]
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["value"], "25 CNY")
        self.assertIn("8 笔同号或分配异常", result["detail"])

    def test_year_boundary_refund_only_explicit_zero_and_clock_not_cached(self):
        a = self.order("A", "GBP")
        b = self.order("B", "EUR")
        self.payment(a, "OLD", "900", day="2024-12-31")
        self.payment(a, "REFUND", "9.10", direction="客户退款", day="2025-01-01")
        self.payment(b, "IN", "4", day="2025-01-01")
        self.payment(b, "OUT", "4", direction="客户退款", day="2025-01-01")
        self.payment(b, "NEXT", "5", day="2025-01-02")
        with patch("enterprise_portal.erp_metrics.timezone.localdate", return_value=date(2025, 1, 1)):
            result = owner_cards(self.owner)[2]
        self.assertEqual(result["value"], "0 EUR · -9.1 GBP")
        self.assertEqual(result["state"], "incomplete")
        self.assertNotIn("900", result["detail"])
        with patch("enterprise_portal.erp_metrics.timezone.localdate", return_value=date(2025, 1, 2)):
            updated = owner_cards(self.owner)[2]
        self.assertEqual(updated["value"], "5 EUR · -9.1 GBP")
        self.assertEqual(updated["state"], "ready")
        self.assertEqual(updated["as_of"], "2025-01-02")

    def test_reviewer_and_reassignment_do_not_change_the_owner_of_a_movement(self):
        worker = User.objects.create_user("posting-member")
        order = self.order("test")
        assignment = TradeAssignment.objects.create(order=order, member=worker, duty="payment")
        order.steps.create(actor=worker, kind="payment", details={
            "day": str(self.today), "ref": "EMP", "direction": "实际支出", "amount": "0.000003",
            "evidence": "private", "expense_lines": "0.000001 甲\n0.000002 乙"})
        self.assertEqual(owner_cards(worker), [])
        initial = owner_cards(self.owner)
        self.assertEqual(initial[3]["value"], "0.000003 CNY")
        self.assertEqual(initial[3]["state"], "ready")
        assignment.delete()
        self.step(order, "finance_review", decision="withdraw", amount="0.000003")
        self.assertEqual(owner_cards(self.owner), initial)
        self.assertEqual(owner_cards(worker), [])
        self.assertEqual(owner_cards(self.other_owner)[3]["state"], "empty")

    def test_owner_boundary_refreshes_grants_even_when_django_has_cached_permissions(self):
        self.payment(self.order("private"), "REF", "67123")
        self.assertTrue(can_view_business_workflows(self.owner))
        self.assertEqual(owner_cards(self.owner)[2]["value"], "67123 CNY")
        for user in (None, AnonymousUser(), self.registrar, User.objects.create_user("no-owner")):
            self.assertEqual(owner_cards(user), [])
        plain = Client()
        plain.force_login(self.owner)
        self.assertIn(plain.get(owner_cards(self.owner)[2]["href"]).status_code, (302, 403))
        ops = Group.objects.create(name="服务运维员")
        self.owner.groups.add(ops)
        self.assertEqual(owner_cards(self.owner), [])
        self.owner.groups.remove(ops)
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        self.assertEqual(owner_cards(self.owner), [])
        User.objects.filter(pk=self.owner.pk).update(is_active=True)
        group = Group.objects.get(name="企业老板")
        group.permissions.clear()
        self.assertEqual(owner_cards(self.owner), [])

    def test_constant_query_count_no_writes_and_cap_never_publishes_partial_totals(self):
        def read():
            with CaptureQueriesContext(connection) as queries:
                result = owner_cards(self.owner)
            self.assertLessEqual(len(queries), 6)
            self.assertTrue(all(q["sql"].startswith("SELECT") for q in queries))
            return len(queries), result

        size, _ = read()
        for i in range(28):
            order = self.order(f"order-{i}")
            self.ship(order, "已出运")
            self.payment(order, f"r-{i}", "0.25")
        before = TradeStep.objects.count()
        count, result = read()
        self.assertEqual(count, size)
        self.assertEqual(result[2]["value"], "7 CNY")
        self.assertEqual(result[0]["value"], "28 单 · 已出运 28 单")
        with patch("enterprise_portal.erp_metrics._LIMIT", 27):
            bounded = owner_cards(self.owner)
            self.assertTrue(all(c["state"] == "incomplete" and c["value"] == "请分项核对" for c in bounded))
        self.assertEqual(TradeStep.objects.count(), before)

    def test_database_failure_is_scoped_never_reuses_yesterdays_amount_and_retries(self):
        a = self.order("A")
        self.payment(a, "A", "11")
        self.assertEqual(owner_cards(self.owner)[2]["value"], "11 CNY")
        error = OperationalError("private-internal-error")
        with patch("enterprise_portal.erp_metrics._movements", side_effect=error):
            failed = owner_cards(self.owner)
        self.assertEqual([c["state"] for c in failed], ["ready", "empty", "unavailable", "unavailable"])
        self.assertNotIn("private-internal-error", str(failed))
        self.assertNotIn("11 CNY", str(failed))
        self.payment(a, "B", "5")
        self.assertEqual(owner_cards(self.owner)[2]["value"], "16 CNY")
        with patch("enterprise_portal.erp_metrics._orders", side_effect=error):
            self.assertEqual([c["state"] for c in owner_cards(self.owner)],
                             ["unavailable", "unavailable", "ready", "empty"])
        with patch("enterprise_portal.erp_metrics.can_view_business_workflows", side_effect=error):
            self.assertEqual(owner_cards(self.owner), [])
