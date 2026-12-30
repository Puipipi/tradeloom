from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from .testing import EmailVerifiedTestCase
from .policy import ui_policy_snapshot, live_policy_context


class LivePolicyTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        from django.core.management import call_command
        call_command("configure_enterprise_groups", verbosity=0)
        self.user = get_user_model().objects.create_user("live-owner", password="synthetic-password", email="live@example.invalid")
        self.user.groups.add(Group.objects.get(name="企业老板"))
        self.client.force_login(self.user)

    def test_minimal_same_origin_policy_has_no_business_or_credentials_and_stable_revision(self):
        first = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertEqual(len(first["ui_revision"]), 64)
        self.assertEqual(first, self.client.get("/enterprise/capabilities/?ui=1").json())
        self.assertNotIn("permission_rows", first)
        self.assertNotIn("credentials", first)
        self.assertTrue(first["authentication"]["email_verified"])
        self.assertIn("permission_rows", self.client.get("/enterprise/capabilities/").json())
        self.assertEqual(self.client.get("/enterprise/capabilities/?ui=2").status_code, 400)
        with CaptureQueriesContext(connection) as queries:
            self.client.get("/enterprise/capabilities/?ui=1")
        for query in queries:
            self.assertNotIn('"workbench_product"', query["sql"])
            self.assertNotIn('"workbench_customer"', query["sql"])

    def test_desktop_role_lookups_are_bounded_and_not_shared_across_requests(self):
        policy_url = "/enterprise/capabilities/?ui=1"
        scope_url = "/enterprise/workbench/assistant-scope/"
        group_table = connection.ops.quote_name(Group._meta.db_table)
        for url, limit in ((policy_url, 1), (scope_url, 2)):
            with self.subTest(url=url):
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                # Django also uses a nested group lookup when fetching permissions.
                # Count direct membership reads separately from that permission query.
                reads = sum(q["sql"].partition(" FROM ")[2].startswith(group_table + " ") for q in queries)
                self.assertGreaterEqual(reads, 1)
                self.assertLessEqual(reads, limit)

        registrar = Group.objects.get(name="工厂登记员")
        self.user.groups.add(registrar)
        self.assertEqual(self.client.get(scope_url).status_code, 403)
        restricted = self.client.get(policy_url).json()
        self.assertTrue(restricted["configuration_conflict"])
        self.assertFalse(restricted["capabilities"]["owner_tools"])
        self.user.groups.remove(registrar)
        self.assertEqual(self.client.get(scope_url).status_code, 200)
        self.assertTrue(self.client.get(policy_url).json()["capabilities"]["owner_tools"])

    def test_role_and_factory_scope_changes_are_detected_without_changing_credentials(self):
        original = ui_policy_snapshot(get_user_model().objects.get(pk=self.user.pk))
        self.user.groups.add(Group.objects.get(name="工厂登记员"))
        revoked = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertNotEqual(original["ui_revision"], revoked["ui_revision"])
        self.assertFalse(revoked["capabilities"]["local_workbench"])
        self.assertFalse(revoked["console_access"])
        group = Group.objects.create(name="工厂:Live-A")
        self.user.groups.add(group)
        scoped = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertNotEqual(revoked["ui_revision"], scoped["ui_revision"])
        self.assertEqual(revoked["capabilities"], scoped["capabilities"])
        self.user.groups.remove(group, Group.objects.get(name="工厂登记员"))
        restored = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertEqual(original["ui_revision"], restored["ui_revision"])

    def test_reused_numeric_id_does_not_restore_the_previous_account(self):
        from datetime import timedelta

        before = ui_policy_snapshot(self.user)
        number, joined = self.user.pk, self.user.date_joined
        self.user.delete()
        replacement = get_user_model().objects.create_user(
            pk=number, username="live-owner", email="live@example.invalid",
            date_joined=joined + timedelta(days=1),
        )
        replacement.groups.add(Group.objects.get(name="企业老板"))
        after = ui_policy_snapshot(replacement)
        self.assertEqual(before["workbench"], after["workbench"])
        self.assertEqual(before["capabilities"], after["capabilities"])
        self.assertNotEqual(before["ui_revision"], after["ui_revision"])
        self.assertNotIn("date_joined", after)

    def test_assistant_scope_is_separate_and_requires_verified_owner(self):
        from .email_login import VERIFIED

        url = "/enterprise/workbench/assistant-scope/"
        initial = self.client.get(url)
        self.assertEqual(initial.status_code, 200)
        self.assertIn("no-store", initial["Cache-Control"])
        scope = initial.json()["scope"]
        self.assertRegex(scope, r"^[a-f0-9]{64}$")
        policy = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertNotIn("scope", policy)
        self.assertEqual(initial.json()["revision"], policy["ui_revision"])
        self.user.groups.add(Group.objects.create(name="工厂:Assistant-Scope"))
        updated = self.client.get(url).json()
        self.assertEqual(updated["scope"], scope)
        self.assertNotEqual(updated["revision"], initial.json()["revision"])

        other = get_user_model().objects.create_user("other-owner", email="other@example.invalid")
        other.groups.add(Group.objects.get(name="企业老板"))
        self.client.force_login(other)
        self.assertNotEqual(self.client.get(url).json()["scope"], scope)
        other.groups.add(Group.objects.get(name="工厂登记员"))
        self.assertEqual(self.client.get(url).status_code, 403)
        other.groups.remove(Group.objects.get(name="工厂登记员"))
        session = self.client.session
        del session[VERIFIED]
        session.save()
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_workbench_surfaces_follow_role_and_route_authorization(self):
        url = "/enterprise/capabilities/?ui=1"
        owner = self.client.get(url).json()["workbench"]
        self.assertEqual(owner, {
            "personal": ["records", "products", "customers", "quotations", "orders", "workflows", "deliveries", "trade-operations"],
            "server": ["console", "accounts", "groups", "permissions", "database", "connections", "operations", "credentials"],
            "agents": ["server-operations"],
        })
        registrar_group = Group.objects.get(name="工厂登记员")
        self.user.groups.add(registrar_group)
        self.assertEqual(self.client.get(url).json()["workbench"], {
            "personal": [], "server": [], "agents": [],
        })
        self.user.groups.remove(Group.objects.get(name="企业老板"))
        self.assertEqual(self.client.get(url).json()["workbench"], {
            "personal": ["records"], "server": [], "agents": [],
        })
        for blocked in ("/enterprise/business/products/", "/enterprise/business/customers/",
                        "/enterprise/console/", "/api/enterprise/operations/assistant/"):
            response = (
                self.client.post(blocked, {"command": "health"}, content_type="application/json")
                if blocked.endswith("/assistant/") else self.client.get(blocked)
            )
            self.assertEqual(response.status_code, 403, blocked)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_owner_subpages_and_diagnostic_role(self):
        for path in ("business/quotation-sourcing/", "business/quotation-drafts/",
                     "workbench/panes/trade-operations/", "workbench/panes/trade-shipping/",
                     "workbench/panes/trade-operations/?directory=suppliers",
                     "workbench/panes/trade-operations/?directory=buyers",
                     "workbench/panes/trade-operations/?directory=staff"):
            response = self.client.get("/enterprise/" + path)
            self.assertContains(response, 'href="/enterprise/workbench/panes/overview/"', msg_prefix=path)
            self.assertContains(response, "返回工作总览", msg_prefix=path)
        self.user.groups.add(Group.objects.get(name="服务运维员"))
        snapshot = self.client.get("/enterprise/capabilities/?ui=1").json()
        self.assertNotIn("orders", snapshot["workbench"]["personal"])
        self.assertFalse(snapshot["capabilities"]["order_followup"])
        for path in ("business/orders/", "workbench/panes/orders/", "business/api/orders"):
            self.assertEqual(self.client.get("/enterprise/" + path).status_code, 403, path)

    def test_assigned_order_visibility_and_revocation(self):
        from .models import TradeOrder, TradeAssignment
        member = get_user_model().objects.create_user("assigned", email="assigned@example.invalid")
        def make_order(number):
            return TradeOrder.objects.create(owner=self.user, number=number, customer="Demo",
                                             due="2026-12-30", currency="USD")
        order, other = make_order("QA-57"), make_order("QA-58")
        self.client.force_login(member)
        url = "/enterprise/capabilities/?ui=1"
        tasks = "/enterprise/workbench/panes/trade-tasks/"
        self.assertNotIn("trade-tasks", self.client.get(url).json()["workbench"]["personal"])
        assignment = TradeAssignment.objects.create(member=member, order=order, duty="material")
        snapshot = self.client.get(url).json()
        self.assertIn("trade-tasks", snapshot["workbench"]["personal"])
        self.assertEqual(snapshot["workbench"]["server"], [])
        page = f"{tasks}?order={order.pk}&tab=material"
        self.assertEqual(self.client.get(page).status_code, 200)
        self.assertEqual(self.client.get(f"{tasks}?order={other.pk}").status_code, 404)
        self.assertEqual(self.client.get(f"{tasks}?order={order.pk}&tab=payment").status_code, 403)
        self.assertEqual(self.client.get("/enterprise/business/quotation-sourcing/").status_code, 403)
        assignment.duty = "report"
        assignment.save()
        self.assertNotEqual(snapshot["ui_revision"], self.client.get(url).json()["ui_revision"])
        self.assertEqual(self.client.get(page).status_code, 403)
        assignment.delete()
        self.assertNotIn("trade-tasks", self.client.get(url).json()["workbench"]["personal"])
        self.assertEqual(self.client.get(tasks).status_code, 403)
        self.assertEqual(self.client.post(page, {}).status_code, 403)

    def test_server_pages_embed_current_snapshot_and_local_scope_is_not_expanded(self):
        revision = self.client.get("/enterprise/capabilities/?ui=1").json()["ui_revision"]
        for url in ["/enterprise/", "/enterprise/console/", "/enterprise/business/products/"]:
            response = self.client.get(url)
            self.assertContains(response, revision)
            self.assertContains(response, "live-permissions.js")
        request = RequestFactory().get("/enterprise/console/")
        request.user = self.user
        request.session = {"_tradeloom_local_console": 1}
        self.assertEqual(live_policy_context(request), {})

    def test_html_revision_is_captured_before_view_data_decisions(self):
        from .middleware import LivePolicySnapshotMiddleware
        request = RequestFactory().get("/enterprise/")
        request.user = get_user_model().objects.get(pk=self.user.pk)
        request.session = {}
        original = ui_policy_snapshot(request.user)["ui_revision"]
        def view(req):
            self.user.groups.add(Group.objects.get(name="工厂登记员"))
            return live_policy_context(req)
        context = LivePolicySnapshotMiddleware(view)(request)
        self.assertEqual(context["enterprise_policy_revision"], original)
        self.assertNotEqual(original, ui_policy_snapshot(get_user_model().objects.get(pk=self.user.pk))["ui_revision"])
