"""A withdrawal applies to a text step reference within its own order."""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.trade_risks import workshop


class WorkshopCancellationReferenceTests(TestCase):
    def test_withdrawal_is_scoped_to_the_order_and_preserves_active_time(self):
        owner = get_user_model().objects.create_user("workshop-example")
        today = date(2026, 12, 10)

        def order(number):
            return TradeOrder.objects.create(
                owner=owner, number=number, customer="Sample", currency="CNY", due=today,
            )

        def step(job, kind, **details):
            return TradeStep.objects.create(order=job, actor=owner, kind=kind, details=details)

        first, second = order("A"), order("B")
        plan = step(first, "plan", process="Cut")
        common = {"day": str(today), "plan": str(plan.pk), "people": 2}
        void = step(first, "idle", minutes=10, reason="withdrawn", **common)
        keep = step(first, "idle", minutes=30, reason="active", **common)
        step(first, "idle_cancel", original=str(void.pk), explanation="Duplicate")
        # A stale reference on a different order must not hide a valid interval.
        step(second, "idle_cancel", original=str(keep.pk), explanation="Different order")

        with self.assertNumQueries(3):
            result = workshop(owner, today, "Cut")
        self.assertEqual(result["lost"], 60)
        self.assertEqual(result["days"][-1]["reasons"], [("active", 60)])
        self.assertEqual(result["days"][-1]["orders"], [(first.pk, first.number)])
