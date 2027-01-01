"""Two independently locked orders must still share a single bank receipt limit."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import User
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient


class ConcurrentReceipts(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_orders_cannot_concurrently_exhaust_one_receipt(self):
        owner = User.objects.create_superuser("cash-concurrent")
        day = timezone.localdate()
        starts = Barrier(2)
        entries = []
        for number in ("ONE", "TWO"):
            client = EmailVerifiedClient()
            client.force_login(owner)
            order = TradeOrder.objects.create(owner=owner, number=number, customer="模拟", currency="CNY", due=day)
            TradeStep.objects.create(order=order, actor=owner, kind="contract",
                                     details=dict(amount="100", deposit="0", balance_date=str(day)))
            entries.append((client, order))

        def post(entry):
            client, order = entry
            close_old_connections()
            try:
                url = reverse("enterprise-trade-shipping") + f"?order={order.pk}&tab=payment"
                starts.wait(timeout=10)
                response = client.post(url, dict(direction="客户到账", ref="共同凭据", amount=60, receipt_total=100,
                                                 day=str(day), note="模拟", revision=0))
                if response.status_code == 200:
                    self.assertContains(response, "超过整笔")
                return response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(post, entries)), [200, 302])
        self.assertEqual(TradeStep.objects.get(kind="payment").details["amount"], "60")
