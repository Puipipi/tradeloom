from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

from enterprise_portal.dot_views import claim
from enterprise_portal.models import DotRule, DotRun


@skipUnless(connection.vendor == "postgresql", "Two independent PostgreSQL sessions required")
class ConcurrentClaims(TransactionTestCase):
    def test_two_desktops_only_receive_one_copy(self):
        owner = get_user_model().objects.create_user("qa-dot-claims")
        now = timezone.now()
        rule = DotRule.objects.create(owner=owner, kind="daily", role="product", clock="00:00",
                                      prompt="合成检查", activated=now-timedelta(days=1))
        ready = Barrier(2, timeout=12)

        def receive():
            try:
                account = get_user_model().objects.get(pk=owner.pk)
                ready.wait()
                return claim(account, now)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            for retry in (False, True):
                if retry:
                    rule.runs.update(status="pending", retry_receipt="a" * 32, claimed=None)
                futures = [pool.submit(receive) for _ in range(2)]
                jobs = [f.result(timeout=15) for f in futures]
                run = DotRun.objects.get(rule=rule)
                self.assertEqual(run.status, "sending")
                self.assertCountEqual(jobs, [None, {"id": run.retry_receipt or run.pk, "kind": "daily",
                                                     "role": "product", "text": "合成检查"}])
