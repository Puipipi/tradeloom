"""Owner-private historical observations when an order's original customer was merged."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.customer_followups import (
    evaluate_owner_silence_followup, owner_followup_backtest, reconcile_owner_followup_outcomes,
)
from enterprise_portal.models import OwnerCustomerFollowupOutcome
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.customers.service import merge_customers
from workbench.models import Customer

from . import test_customer_evidence_private as evidence
from .test_workbooks import initialize_test_store


class OwnerOutcomeMergeTests(EmailVerifiedTestCase):
    fixtures_class = evidence.PrivateCustomerEvidenceReviewTests
    setUpTestData = classmethod(fixtures_class.setUpTestData.__func__)
    _post = staticmethod(fixtures_class._post)
    _owned_inquiry = fixtures_class._owned_inquiry
    _owned_order = fixtures_class._owned_order

    def _workbook(self, unit, order_ref, buyer, *, alternatives=False):
        # Keep the displayed alias independent of the private reference in the shared order fixture.
        return self.fixtures_class._workbook(
            unit, order_ref, f"Synthetic buyer {uuid4().hex[:10]}", alternatives=alternatives,
        )

    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory(prefix="tradeloom-owner-observation-")
        self.addCleanup(scratch.cleanup)
        data = Path(scratch.name).resolve()
        staged = override_settings(
            TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
            MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static",
        )
        staged.enable()
        self.addCleanup(staged.disable)
        self.owner.user_permissions.add(Permission.objects.get(
            content_type__app_label="workbench", codename="change_customeraction",
        ))
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.today = timezone.localdate()
        self.cutoff = self.today - timedelta(days=60)
        # Today's verified inquiry gives full coverage beyond the 30-day observation window.
        self.customer, _, _ = self._owned_inquiry(order_ref="COVERAGE")
        for days in (40, 30, 20):
            self._owned_order(self.customer, self.cutoff - timedelta(days=days), f"BASE-{days}")
        self.prediction, _ = evaluate_owner_silence_followup(self.owner, self.customer.pk, self.cutoff)
        self.assertEqual(self.prediction.result, "recommended")
        self.receipts = OwnerCustomerFollowupOutcome.objects.filter(prediction=self.prediction)

    def _backtest(self):
        return owner_followup_backtest(self.owner, self.customer.pk, self.cutoff, self.cutoff)

    def _confirm(self):
        return reconcile_owner_followup_outcomes(self.owner, self.customer.pk, self.today)

    def test_merge_does_not_turn_an_unverified_order_into_a_confirmed_miss(self):
        source = Customer.objects.create(display_name="Synthetic former customer")
        _, original = self._owned_order(source, self.cutoff + timedelta(days=8), "OLD-PRIVATE")
        merge_customers(source.pk, self.customer.pk)
        original.refresh_from_db()
        self.assertEqual(original.customer_id, source.pk)
        self.assertEqual(original.alias.customer_id, self.customer.pk)
        detail = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        form = {"operation": "backtest", "start": self.cutoff.isoformat(), "end": self.cutoff.isoformat()}
        page = self._post(self.client, detail, form)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(self.receipts.exists())
        confirm = {"operation": "reconcile", "as_of": self.today.isoformat(), "confirm": "yes"}
        self.assertEqual(self._post(self.client, detail, confirm).status_code, 302)
        self.assertEqual(
            (page.context["backtest"]["hit_rate"], self.receipts.values_list("outcome", flat=True).first()),
            ("—", None),
        )
        self.assertContains(page, "订单来源、单号或日期待核对，暂不计入命中率")
        self.assertNotContains(page, "OLD-PRIVATE")
        self.assertEqual(self._post(self.client, reverse(
            "enterprise-workbench-customer-detail", args=[source.pk],
        ), confirm).status_code, 409)
        _, verified = self._owned_order(self.customer, self.cutoff + timedelta(days=12), "VERIFIED")
        self.assertEqual(self._post(self.client, detail, form).context["backtest"]["hit_rate"], "100.0%")
        for _ in range(2):
            self.assertEqual(self._post(self.client, detail, confirm).status_code, 302)
            receipt = self.receipts.get()
            self.assertEqual((receipt.outcome, receipt.event_id), ("order_placed", verified.pk))

    def test_transitive_merge_at_horizon_preserves_frozen_inputs_and_pending_status(self):
        source = Customer.objects.create(display_name="Synthetic original")
        middle = Customer.objects.create(display_name="Synthetic intermediate")
        self._owned_order(source, self.cutoff + timedelta(days=30), "BASE-40")
        merge_customers(source.pk, middle.pk)
        merge_customers(middle.pk, self.customer.pk)
        result = self._backtest()
        row = result["rows"][0]
        self.assertEqual(row["input_event_ids"], [x["event_id"] for x in self.prediction.input_snapshot["orders"]])
        self.assertEqual((row["outcome"], row["needs_review"], row["next_order_event_id"]), ("censored", True, None))
        self.assertEqual(result["summary"]["resolved_recommendation_count"], 0)
        self.assertEqual(self._confirm(), {"resolved_count": 0, "pending_count": 1})

    def test_excludes_other_owner_namesakes_and_out_of_window_merged_orders(self):
        source = Customer.objects.create(display_name="Synthetic old name")
        namesake = Customer.objects.create(display_name=self.customer.display_name)
        self._owned_order(namesake, self.cutoff + timedelta(days=9), "UNRELATED")
        for day in (0, 31):
            self._owned_order(source, self.cutoff + timedelta(days=day), f"OUTSIDE-{day}")
        self.peer.user_permissions.add(*self.owner.user_permissions.all())
        self.client.force_login(self.peer)
        self._owned_order(source, self.cutoff + timedelta(days=7), "PEER-ONLY")
        merge_customers(source.pk, self.customer.pk)
        row = self._backtest()["rows"][0]
        self.assertEqual((row["outcome"], row["needs_review"], row["order_count"]), ("no_order", False, 3))
        self.assertEqual(self._confirm(), {"resolved_count": 1, "pending_count": 0})
        self.assertEqual(self.receipts.get().outcome, "no_order")
        peer_result = owner_followup_backtest(self.peer, self.customer.pk, self.cutoff, self.cutoff)
        self.assertTrue(peer_result["rows"][0]["needs_review"])
        self.assertEqual(peer_result["unassigned_event_count"], 1)

    def test_same_day_repeat_then_conflicting_date_waits_for_independent_order(self):
        for _ in range(2):
            self._owned_order(self.customer, self.cutoff + timedelta(days=4), "REPEAT")
        replay = self._backtest()
        self.assertEqual(replay["summary"]["order_placed_count"], 1)
        next_cutoff = self.cutoff + timedelta(days=5)
        later = owner_followup_backtest(self.owner, self.customer.pk, next_cutoff, next_cutoff)
        self.assertEqual(later["rows"][0]["order_count"], 4)
        self._owned_order(self.customer, self.cutoff + timedelta(days=6), "REPEAT")
        self.assertTrue(self._backtest()["rows"][0]["needs_review"])
        self.assertEqual(self._confirm()["resolved_count"], 0)
        _, verified = self._owned_order(self.customer, self.cutoff + timedelta(days=30), "DISTINCT")
        self.assertEqual(self._confirm()["resolved_count"], 1)
        self.assertEqual(self.receipts.get().event_id, verified.pk)
        self.assertEqual(self._confirm()["resolved_count"], 0)
