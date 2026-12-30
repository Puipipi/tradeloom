"""A refund committed while a release request waits must invalidate its rendered balance."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal.trade_logic import state
from . import test_payment_evidence_boundaries as examples


class PaymentConflictReadbackTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_refund_during_release_must_not_represent_the_order_as_paid(self):
        self.owner = get_user_model().objects.create_superuser("concurrent-release-owner")
        order = examples.IncompletePaymentTests.ready_order(self)
        base = reverse("enterprise-trade-shipping") + f"?order={order.pk}&tab="
        receiver, releaser = EmailVerifiedClient(), EmailVerifiedClient()
        for client in (receiver, releaser):
            client.force_login(self.owner)
        reading, resume = Event(), Event()

        def release():
            # Pause between the page snapshot and the actual locking read. Never mock a result.
            def wait_for_refund(execute, sql, params, many, context):
                if order._meta.db_table in sql and "FOR UPDATE" in sql:
                    reading.set()
                    self.assertTrue(resume.wait(20))
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(wait_for_refund):
                    return releaser.post(base + "release", dict(
                        revision=0, channel="电放", proof="synthetic", confirm="on"))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(release)
            try:
                self.assertTrue(reading.wait(20))
                self.assertEqual(receiver.post(base + "payment", dict(
                    revision=0, direction="客户退款", day=str(timezone.localdate()),
                    amount=20, ref="SYN-20", note="synthetic")).status_code, 302)
            finally:
                resume.set()
            page = pending.result(timeout=20)
        self.assertContains(page, "本单已更新")
        self.assertFalse("金额已核齐" in page.content.decode(), "stale release response claims full receipt")
        self.assertNotContains(page, "保存 · 放单确认")
        self.assertContains(page, f'href="{base.replace("&", "&amp;")}release"')
        self.assertContains(releaser.get(base + "release"), "还差 20")
        order.refresh_from_db()
        self.assertEqual(order.revision, 1)
        self.assertFalse(order.steps.filter(kind="release").exists())
        self.assertEqual(state(order)["balance"], 20)
