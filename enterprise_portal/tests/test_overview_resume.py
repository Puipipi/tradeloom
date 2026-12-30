"""Exercise the populated overview's disclosure and actual panel refresh contract."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, Task


class OverviewResumeTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = get_user_model().objects.create_user("overview-refresh")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.home = reverse("enterprise-workbench-overview")

    def test_only_the_default_open_batch_group_can_refresh_while_expanded(self):
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self.home), "data-overview-batches")
        now = timezone.now()
        task = Task.objects.create(title="样品", mode="manual", status="awaiting_confirmation",
                                   created_at=now, updated_at=now)
        page = self.client.get(self.home)
        self.assertContains(page, "data-overview-batches open", count=1)
        self.assertContains(page, "尚未导入产品")
        self.assertContains(page, "panel-snapshot.js?v=overview1")
        headers = {
            "HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
            "HTTP_X_TRADELOOM_VERSION": page.context["snapshot_version"],
        }
        self.assertEqual(self.client.get(self.home, **headers).status_code, 204)
        Product.objects.create(task=task, position=1, name="样品", created_at=now, updated_at=now)
        refresh = self.client.get(self.home, **headers).json()
        self.assertEqual(refresh["html"].count("data-overview-batches open"), 1)
        self.assertIn("去确认", refresh["html"])
        self.assertNotIn("<form", refresh["html"])
        self.assertNotIn("尚未导入产品", refresh["html"])
