"""One fresh dashboard projection per authorized page or conditional read."""
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeContact, WebsiteNotice
from enterprise_portal.policy import can_view_business_workflows, capability_policy, ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase


class OverviewRequestReadsTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = User.objects.create_user("panel-owner")
        cls.peer = User.objects.create_user("panel-peer")
        cls.role = Group.objects.get(name="企业老板")
        cls.role.user_set.add(cls.owner, cls.peer)
        cls.url = reverse("enterprise-workbench-overview")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def request_cost(self, **headers):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url, **headers)
        sql = [q["sql"].lower() for q in queries]
        table = connection.ops.quote_name
        # Count the filtered fixed-role group lookup separately from the
        # full membership read that establishes the live policy revision.
        roles = sum(table(Group._meta.db_table) in q and table("name") + " in (" in q for q in sql)
        notices = sum(table(WebsiteNotice._meta.db_table) in q for q in sql)
        return response, roles, notices

    def headers(self, page):
        return {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                "HTTP_X_TRADELOOM_VERSION": page.context["snapshot_version"]}

    def test_full_open_and_reopen_keep_fresh_registration_and_notice(self):
        for text in ("first-notice", "changed-notice"):
            WebsiteNotice.objects.filter(pk=1).update(text=text)
            page, roles, notices = self.request_cost()
            self.assertContains(page, text)
            self.assertContains(page, 'id="record-new"')
            self.assertEqual(notices, 1)
            # One dashboard decision plus the registration list's own check.
            self.assertLessEqual(roles, 2)

    def test_conditional_return_reads_only_the_snapshot_context(self):
        headers = self.headers(self.client.get(self.url))
        for _ in range(2):
            same, roles, notices = self.request_cost(**headers)
            self.assertEqual(same.status_code, 204)
            self.assertEqual((roles, notices), (1, 0))
        TradeContact.objects.create(owner=self.owner, kind="buyers", label="current-buyer",
                                    status="已联系", next_day=timezone.localdate())
        updated, roles, notices = self.request_cost(**headers)
        self.assertEqual((roles, notices), (1, 0))
        self.assertIn("current-buyer", updated.json()["html"])
        self.assertNotIn("<form", updated.json()["html"])
        headers["HTTP_X_TRADELOOM_VERSION"] = updated.json()["version"]
        self.assertEqual(self.client.get(self.url, **headers).status_code, 204)

    def test_previous_owner_headers_and_role_loss_cannot_reveal_the_snapshot(self):
        TradeContact.objects.create(owner=self.owner, kind="buyers", label="only-for-first-owner",
                                    status="已联系", next_day=timezone.localdate())
        page = self.client.get(self.url)
        self.assertContains(page, "only-for-first-owner")
        headers = self.headers(page)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(self.url, **headers).status_code, 403)
        self.assertNotContains(self.client.get(self.url), "only-for-first-owner")
        self.client.force_login(self.owner)
        self.owner.groups.remove(self.role)
        self.assertNotContains(self.client.get(self.url, **headers), "only-for-first-owner")
        self.owner.groups.add(self.role)
        self.assertContains(self.client.get(self.url), "only-for-first-owner")

    def test_batch_access_matches_the_overview_decision_across_role_changes(self):
        for extra in (None, "服务运维员", "工厂登记员"):
            with self.subTest(extra=extra):
                groups = [self.role]
                if extra:
                    groups.append(Group.objects.get(name=extra))
                self.owner.groups.set(groups)
                current = User.objects.get(pk=self.owner.pk)
                caps = capability_policy(current)
                previous = caps["business_data"] and can_view_business_workflows(current)
                self.assertEqual(caps["batch_detail"], previous)
                self.assertEqual(previous, extra is None)
                self.assertEqual(b"data-panel-version" in self.client.get(self.url).content, previous)
