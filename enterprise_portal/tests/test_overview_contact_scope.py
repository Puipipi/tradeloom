"""Scope and SQL budget for the desktop owner overview."""
from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from enterprise_portal.models import StaffPeriod, TradeContact
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_home_overview as home


class OverviewContactScopeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(home.HomeOverviewTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.client.force_login(self.owner)

    def contact(self, kind, label, status, *, day=None, owner=None):
        return TradeContact.objects.create(owner=owner or self.owner, kind=kind, label=label,
                                           status=status, next_day=day)

    def test_contact_counts_include_only_current_owner_and_covering_staff(self):
        self.contact("suppliers", "S1", "暂停合作", day=self.today)
        self.contact("suppliers", "S2", "待核实", day=self.today)
        self.contact("buyers", "B1", "拒绝联系", day=self.today)
        self.contact("buyers", "B2", "洽谈中", day=self.today + timedelta(days=1))
        self.contact("staff", "No period", "在岗")
        self.contact("staff", "Leave", "休假", day=self.today)
        for label, first, last in (("Inclusive", 0, 0), ("Future", 1, None), ("Past", None, -1)):
            staff = self.contact("staff", label, "在岗")
            StaffPeriod.objects.create(
                contact=staff, first_day=self.today + timedelta(days=first) if first is not None else None,
                last_day=self.today + timedelta(days=last) if last is not None else None,
            )
        for book in ("suppliers", "buyers", "staff"):
            self.contact(book, "FOREIGN", "在岗", day=self.today, owner=self.peer)
        response = self.client.get(self.home)
        journey = response.context["journey"]
        self.assertEqual((journey["suppliers"], journey["buyers"], journey["staff"], journey["due_count"]),
                         (2, 2, 2, 1))
        self.assertEqual([card.label for card in journey["due"]], ["S2"])
        for book, size in (("suppliers", 2), ("buyers", 2), ("staff", 5)):
            url = self.ops + "?directory=" + book
            self.assertContains(response, f'href="{url}"')
            page = self.client.get(url)
            self.assertEqual(page.context["page"].paginator.count, size)
            self.assertNotContains(page, "FOREIGN")
        filtered = self.client.get(self.ops, {"directory": "buyers", "q": "B2"})
        self.assertEqual([card.label for card in filtered.context["page"]], ["B2"])
        self.client.force_login(self.peer)
        other = self.client.get(self.home).context["journey"]
        self.assertEqual((other["suppliers"], other["buyers"], other["staff"]), (1, 1, 1))

    def test_owner_contact_query_budget_is_constant_on_full_and_snapshot_reads(self):
        revision = ui_policy_snapshot(self.owner)["ui_revision"]
        for volume in (0, 5, 120):
            with self.subTest(contacts=volume):
                TradeContact.objects.bulk_create([
                    TradeContact(owner=self.owner, kind="buyers", label=f"Buyer-{n:03}", status="已联系",
                                 next_day=self.today - timedelta(days=n))
                    for n in range(TradeContact.objects.count(), volume)
                ])
                warm = self.client.get(self.home)
                headers = {"HTTP_X_TRADELOOM_PANEL": revision,
                           "HTTP_X_TRADELOOM_VERSION": warm.context["snapshot_version"]}
                reads = []
                for options in ({}, headers):
                    with CaptureQueriesContext(connection) as queries:
                        page = self.client.get(self.home, **options)
                    self.assertEqual(page.status_code, 204 if options else 200)
                    if not options:
                        data = page.context["journey"]
                        self.assertEqual((data["buyers"], data["due_count"]), (volume, volume))
                        self.assertEqual((data["staff"], data["suppliers"]), (0, 0))
                        self.assertEqual(len(data["due"]), min(volume, 5))
                    table = connection.ops.quote_name(TradeContact._meta.db_table).lower()
                    reads.append(sum(table in q["sql"].lower() for q in queries))
                # At most one directory aggregate, a due count and a bounded preview.
                self.assertLessEqual(max(reads), 3, reads)
