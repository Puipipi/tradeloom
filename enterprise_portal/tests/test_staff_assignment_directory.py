"""Live order assignments and staff contact cards have independent pages."""
import re
from html import unescape
from urllib.parse import parse_qs, urljoin, urlsplit

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal.models import TradeAssignment, TradeContact, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class StaffAssignmentDirectoryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.directory = self.ops + "?directory=staff"
        self.member = get_user_model().objects.create_user("older-worker")
        other = get_user_model().objects.create_user("newer-worker")
        self.order = TradeOrder.objects.create(owner=self.owner, number="OLD-001", customer="Private-X",
                                               currency="CNY", due=flow.day(4))
        for duty in ("report", "stock"):
            self.step("assign", member=self.member.username, duty=duty, method="分配")
        newer = TradeOrder.objects.bulk_create([
            TradeOrder(owner=self.owner, number=f"NEW-{n:03}", customer="Private-Y", currency="CNY", due=flow.day(4))
            for n in range(100)
        ])
        TradeAssignment.objects.bulk_create([
            TradeAssignment(order=row, member=other, duty="design") for row in newer
        ])

    def link(self, response, label):
        match = re.search(r'href="([^"]+)">' + re.escape(label) + '</a>', response.content.decode())
        self.assertIsNotNone(match, label)
        return urljoin(self.ops, unescape(match[1]))

    def test_pages_preserve_staff_search_selection_and_trial_independently(self):
        cards = TradeContact.objects.bulk_create([
            TradeContact(owner=self.owner, kind="staff", label=f"A&B + {n:02}", specialty="cutting",
                         source="fixture", status="在岗") for n in range(25)
        ])
        params = dict(directory="staff", page="2", q="A&B +", edit=str(cards[0].pk), staffing="1",
                      skill="cutting", needed="2", since="2027-03-01", until="2027-03-02")
        first = self.client.get(self.ops, dict(params, saved="1", save_receipt="expired"))
        self.assertEqual(len(first.context["jobs"]), 100)
        self.assertNotContains(first, "OLD-001")
        next_url = self.link(first, "下一页分工")
        self.assertEqual(urlsplit(next_url).fragment, "assigned-work")
        self.assertEqual(parse_qs(urlsplit(next_url).query), {k: [v] for k, v in dict(params, jobs_page="2").items()})
        second = self.client.get(next_url)
        self.assertContains(second, 'aria-label="人员名录分页"')
        self.assertContains(second, 'aria-label="订单分工分页"')
        self.assertContains(second, 'aria-current="page"')
        self.assertContains(second, "共 102 项")
        self.assertEqual(second.context["selected"], cards[0])
        self.assertEqual(second.context["page"].number, 2)
        self.assertEqual(len(second.context["page"]), 1)
        self.assertTrue(second.context["estimate"])
        self.assertEqual(len(second.context["jobs"]), 2)
        self.assertNotContains(second, "NEW-")
        previous = self.client.get(self.link(second, "上一页分工"))
        self.assertEqual((previous.context["page"].number, len(previous.context["jobs"])), (2, 100))
        roster = self.client.get(self.link(second, "上一页"))
        self.assertEqual((roster.context["page"].number, len(roster.context["jobs"])), (1, 2))
        self.assertEqual(roster.context["q"], params["q"])
        self.assertTrue(roster.context["estimate"])

    def test_old_link_reaches_current_assignment_and_revocation_preserves_history(self):
        history = list(self.order.steps.values_list("pk", "details"))
        self.member.username = "current-worker"
        self.member.save(update_fields=["username"])
        old_page = self.directory + "&jobs_page=2"
        result = self.client.get(old_page)
        self.assertContains(result, self.member.username, count=2)
        self.assertNotContains(result, "older-worker")
        self.assertContains(result, "生产日报")
        self.assertContains(result, "仓库收发")
        self.assertEqual(unescape(result.content.decode()).count(f'href="{self.step_url("assign")}"'), 2)
        self.assertContains(self.client.get(self.step_url("assign")), self.member.username + " · 生产日报")
        worker = EmailVerifiedClient()
        worker.force_login(self.member)
        task = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab="
        self.assertEqual(worker.get(task + "report").status_code, 200)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertEqual(worker.get(task + "report").status_code, 403)
        self.assertEqual(worker.get(task + "stock").status_code, 200)
        self.assertEqual(self.client.get(old_page).context["jobs"], [(self.order, self.member.username, "仓库收发")])
        self.step("assign", member=self.member.username, duty="stock", method="撤回")
        remaining = self.client.get(old_page)
        self.assertEqual(len(remaining.context["jobs"]), 100)
        self.assertNotContains(remaining, "订单分工分页")
        self.assertNotContains(remaining, self.member.username)
        self.assertEqual(list(self.order.steps.values_list("pk", "details"))[:2], history)

    def test_duties_stay_owner_scoped_and_bounded_even_with_invalid_page(self):
        peer, _ = self.verified_client(self.other_owner)
        outside = TradeOrder.objects.create(owner=self.other_owner, number="OUTSIDE-998", customer="Private-Z",
                                             currency="CNY", due=flow.day(4))
        TradeAssignment.objects.create(order=outside, member=self.member, duty="stock")
        worker = EmailVerifiedClient()
        worker.force_login(self.member)
        self.assertEqual(worker.get(self.directory + "&jobs_page=2").status_code, 403)
        theirs = peer.get(self.directory + "&jobs_page=2")
        self.assertContains(theirs, outside.number)
        self.assertNotContains(theirs, "OLD-001")
        self.assertNotContains(theirs, "NEW-")
        self.assertNotContains(theirs, "订单分工分页")
        with CaptureQueriesContext(connection) as queries:
            first = self.client.get(self.directory + "&jobs_page=bad")
        self.assertNotContains(first, outside.number)
        self.assertEqual(len(first.context["jobs"]), 100)
        self.assertNotContains(first, "Private-Y")
        reads = [q["sql"] for q in queries if TradeAssignment._meta.db_table in q["sql"] and "LIMIT 100" in q["sql"]]
        self.assertEqual(len(reads), 1)
        last = self.client.get(self.directory + "&q=unmatched&jobs_page=9999")
        self.assertNotContains(last, outside.number)
        self.assertEqual(len(last.context["jobs"]), 2)
        self.assertNotContains(last, "Private-X")
