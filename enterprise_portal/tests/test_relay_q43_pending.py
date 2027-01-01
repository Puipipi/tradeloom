"""A due-only view must preserve the same owner and order boundaries as its counters."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.deadlines import summary, today
from enterprise_portal.models import CompanyMilestone, PurchaseReceipt, PurchaseReturn, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class RelayPending(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("relay-43", email="relay43@example.test")
        self.other = User.objects.create_superuser("relay-43b", email="relay43b@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")
        self.order = self.new_order(self.owner, "First")
        self.peer = self.new_order(self.other, "First")

    def new_order(self, owner, number):
        return TradeOrder.objects.create(owner=owner, number=number, customer="模拟", due=today(), currency="USD")

    def obligation(self, order, code, days):
        return PurchaseReturn.objects.create(order=order, vendor="模拟", purchase=code, contact="跟进",
                                             sent=today() - timedelta(days=5), confirmed=today() if days is not None else None,
                                             due=today() + timedelta(days=days) if days is not None else None)

    def test_relay_order_filter_honours_pending_before_pagination_and_after_edit(self):
        waiting = self.obligation(self.order, "await", None)
        self.obligation(self.order, "future", 2)
        signed = self.obligation(self.order, "signed", 0)
        PurchaseReceipt.objects.create(record=signed, received=timezone.now(), filename="mock", content=b"mock")
        self.obligation(self.peer, "private", None)
        self.obligation(self.new_order(self.owner, "Second"), "other-order", None)
        for index in range(20):
            self.obligation(self.order, f"next-{index}", 1)
        self.assertEqual(summary(self.owner)["follow"], 22)
        self.assertEqual(summary(self.other)["follow"], 1)
        url = f"{self.url}?order={self.order.pk}&pending=1"
        page = self.client.get(url)
        self.assertEqual(page.context["contracts"].paginator.count, 21)
        self.assertContains(page, f"pending=1&amp;order={self.order.pk}&amp;p=2")
        second = self.client.get(url + "&p=2")
        self.assertEqual([r.pk for r in second.context["contracts"]], [waiting.pk])
        self.assertEqual(self.client.get(f"{self.url}?order={self.peer.pk}&pending=1").status_code, 404)
        updated = self.client.post(f"{self.url}?contract={waiting.pk}", dict(
            revision=1, action="save", contact="跟进", sent=waiting.sent, confirmed=today(),
            workdays=3, override=today() + timedelta(days=3)))
        self.assertEqual(updated.status_code, 302)
        self.assertEqual(summary(self.owner)["follow"], 21)
        self.assertEqual(self.client.get(url).context["contracts"].paginator.count, 20)
        self.assertEqual(self.client.get(f"{self.url}?order={self.order.pk}").context["contracts"].paginator.count, 23)

    def test_relay_closed_milestone_stays_out_until_reopened_in_window(self):
        data = dict(action="save", title="样品审核", category="展会", contact="跟进", due=today(), lead_days=0)
        self.assertEqual(self.client.post(self.url + "?new=1", data).status_code, 302)
        entry = CompanyMilestone.objects.get(owner=self.owner)
        edit = f"{self.url}?edit={entry.pk}"
        CompanyMilestone.objects.create(owner=self.other, title="其他账户", category="展会", contact="经办",
                                        due=today(), remind_on=today(), lead_days=0)
        for revision, action, expected in ((1, "done", 0), (2, "save", 0), (3, "reopen", 0), (4, "save", 1)):
            body = dict(data, action=action, revision=revision, due=today() + timedelta(days=5),
                        lead_days=5 if revision == 4 else 0)
            self.assertEqual(self.client.post(edit, body).status_code, 302)
            self.assertEqual(self.client.post(edit, body).status_code, 409)
            page = self.client.get(self.url + "?pending=1")
            self.assertEqual(page.context["matters"].paginator.count, expected)
            self.assertEqual(summary(self.owner)["due"], expected)
            self.assertNotContains(page, "其他账户")
        self.assertEqual(summary(self.other)["due"], 1)
