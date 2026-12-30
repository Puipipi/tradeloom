from types import SimpleNamespace

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_payment_review import PARTIES, review_state
from . import test_trade_handoff as workflow


def documented():
    return dict(buyer_name="模拟甲", buyer_country="甲地", paying_bank="模拟乙", paying_country="乙地",
                receiving_bank="模拟丙", receiving_country="丙地", source_version="模拟版次",
                bank_note="模拟复核记录", confirmed_review=True, decision="已人工复核",
                checked_on=str(workflow.day()))


class HumanReviewHistoryTests(SimpleTestCase):
    def test_review_history_only_explicit_holds_and_documented_decisions_change_state(self):
        def row(**details):
            return SimpleNamespace(details=details, created=timezone.now())

        order = SimpleNamespace(market="")
        self.assertFalse(review_state(order, [])["hold"])
        stopped = row(decision="暂缓放单")
        resolved = row(**documented())
        for change in ([{}] + [{k: " "} for k in (*PARTIES, "bank_note", "source_version")] +
                       [dict(confirmed_review=False), dict(confirmed_review="false"),
                        dict(checked_on="2027-02-29"), dict(checked_on=str(workflow.day(1))),
                        dict(decision="待核对")]):
            incomplete = row(**dict(documented(), **change)) if change else row()
            original = incomplete.details.copy()
            self.assertFalse(review_state(order, [incomplete])["hold"])
            self.assertTrue(review_state(order, [stopped, incomplete])["hold"])
            self.assertFalse(review_state(order, [stopped, resolved, incomplete])["hold"])
            self.assertEqual(incomplete.details, original)
        self.assertTrue(review_state(order, [stopped, resolved, stopped])["hold"])


class HumanReviewFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def test_review_history_keeps_hold_after_incomplete_record_and_stale_change(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Human-01", customer="模拟",
                                               market="ＲＵ", currency="USD", due=workflow.day(8))
        previous = self.order.revision
        self.assertTrue(state(self.order)["bank_review"]["note"])
        self.assertFalse(state(self.order)["bank_review"]["hold"])
        self.step("contract", action="bank_review", buyer_name="模拟甲", buyer_country="甲地",
                  bank_note="模拟待查", decision="暂缓放单")
        old = self.order.steps.create(actor=self.owner, kind="bank_review",
                                      details={"decision": "已人工复核", "result": "历史记录"})
        self.assertTrue(state(self.order)["bank_review"]["hold"])
        self.assertContains(self.client.get(self.step_url("payment")), "原暂停尚未解除")
        entry = dict(documented(), action="bank_review", confirmed_review="on")
        stale = self.client.post(self.step_url("payment"), dict(entry, revision=previous, csrfmiddlewaretoken=self.csrf))
        self.assertContains(stale, "本单已更新")
        self.assertTrue(state(self.order)["bank_review"]["hold"])
        self.step("payment", **entry)
        result = state(self.order)
        self.assertFalse(result["bank_review"]["hold"])
        self.assertIn("目的市场", result["bank_review"]["note"])
        self.assertFalse(result["can_release"])
        old.refresh_from_db()
        self.assertEqual(old.details, {"decision": "已人工复核", "result": "历史记录"})
        self.assertFalse(self.order.steps.filter(kind__in=("payment", "release")).exists())

    def test_buyer_switch_does_not_copy_review_parties_or_remove_a_hold(self):
        from workbench.models import Customer

        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Review-Party", customer="Same",
                                               currency="CNY", due=workflow.day(8))
        first, second = [Customer.objects.create(display_name="Same") for _ in range(2)]

        def select(link):
            self.step("lead", channel="展会", segment="批发商", source="Fixture", stage="已联系",
                      next_date=workflow.day(2), action="Review", buyer_record=link)

        select(first.pk)
        entry = dict(documented(), action="bank_review", confirmed_review="on")
        held = self.step("payment", **dict(entry, decision="暂缓放单", confirmed_review="", bank_note="Old-proof"))
        select(first.pk)
        select("")
        self.assertEqual(self.client.get(self.step_url("contract")).context["bank_review_form"]["buyer_name"].value(),
                         entry["buyer_name"])
        select(second.pk)
        for tab in ("contract", "payment", "release"):
            page = self.client.get(self.step_url(tab))
            self.assertContains(page, "客户关联已变更，请重新核对当前客户和双方银行，仍暂停放单")
            self.assertContains(page, "Old-proof")
            for name in PARTIES:
                self.assertFalse(page.context["bank_review_form"][name].value())
            for name in ("buyer_name", "paying_bank", "receiving_bank"):
                self.assertFalse(page.context["name_form"][name].value())
        self.assertTrue(state(self.order)["bank_review"]["hold"])
        self.step("payment", **dict(entry, buyer_name="New-buyer"))
        fresh = self.client.get(self.step_url("payment"))
        self.assertNotContains(fresh, "客户关联已变更")
        self.assertEqual(fresh.context["bank_review_form"]["buyer_name"].value(), "New-buyer")
        select("unlink")
        select(first.pk)
        old = self.client.get(self.step_url("payment"))
        self.assertContains(old, "客户关联已变更")
        self.assertFalse(old.context["bank_review_form"]["buyer_name"].value())
        self.assertFalse(state(self.order)["bank_review"]["hold"])
        self.assertEqual(self.order.steps.get(pk=held.pk).details, held.details)
        self.assertFalse(self.order.steps.filter(kind__in=("payment", "release")).exists())
