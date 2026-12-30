from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal.models import PortableCanvas
from enterprise_portal.testing import EmailVerifiedTestCase


class WorkbenchCanvasBootstrapTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.pane = reverse("enterprise-workbench-workflow-canvas")
        self.role = Group.objects.create(name="企业老板")
        self.role.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner = User.objects.create_user(username="bootstrap-owner")
        self.peer = User.objects.create_user(username="bootstrap-peer")
        self.role.user_set.add(self.owner, self.peer)
        self.client.force_login(self.owner)

    def test_empty_owner_needs_only_the_latest_lookup_even_with_other_owners(self):
        graph = {"nodes": [{"kind": "input", "title": "Input", "x": 40, "y": 60}], "edges": []}
        foreign = PortableCanvas.objects.create(owner=self.peer, title="Peer only", graph=graph)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.pane)
        self.assertContains(response, 'class="tl-wf-tabs" aria-label="工作流画布"')
        self.assertNotContains(response, "已保存的工作流")
        self.assertContains(response, 'class="wf-unsaved">未保存</span>', count=1)
        self.assertNotContains(response, foreign.title)
        self.assertIsNone(response.context["canvas"])
        self.assertEqual(response.context["tabs"], [])
        self.assertIsNone(response.context["newer"])
        self.assertIsNone(response.context["older"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(PortableCanvas.objects.filter(owner=self.owner).exists())
        # Count only reads of the canvas table, independently of session and policy queries.
        reads = [q for q in queries if PortableCanvas._meta.db_table in q["sql"]
                 and q["sql"].lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(reads), 1)

    def test_next_request_observes_first_save_account_switch_and_grant_removal(self):
        initial = self.client.get(self.pane)
        self.assertIsNone(initial.context["canvas"])
        saved = PortableCanvas.objects.create(owner=self.owner, title="First save", graph=initial.context["graph"])
        reopened = self.client.get(self.pane)
        self.assertEqual(reopened.context["canvas"], saved)
        self.assertEqual(reopened.context["tabs"], [saved])
        self.client.force_login(self.peer)
        self.assertIsNone(self.client.get(self.pane).context["canvas"])
        self.assertEqual(self.client.get(self.pane, {"canvas": saved.pk}).status_code, 404)
        self.client.force_login(self.owner)
        self.role.user_set.remove(self.owner)
        self.assertEqual(self.client.get(self.pane).status_code, 403)
        self.role.user_set.add(self.owner)
        self.assertEqual(self.client.get(self.pane).context["canvas"], saved)
