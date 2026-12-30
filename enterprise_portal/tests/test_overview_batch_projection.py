"""The overview counts every batch but formats only the rows it can display."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from workbench import views
from workbench.models import Product, Task
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase


class OverviewBatchProjectionTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = get_user_model().objects.create_user("overview-batch-owner")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.home = reverse("enterprise-workbench-overview")

    def test_late_actionable_rows_complete_totals_and_resume(self):
        now = timezone.now()
        tasks = []
        products = []
        for i in range(34):
            stamp = now - timedelta(minutes=i)
            task = Task(title=f"Batch-{i:02}", mode="qa", created_at=stamp, updated_at=stamp,
                        status="confirmed" if i == 0 else "awaiting_confirmation")
            tasks.append(task)
            if i == 1:
                continue  # Empty batch is pending but cannot be confirmed.
            products.append(Product(task=task, position=1, name="Example", created_at=stamp, updated_at=stamp,
                                    missing_fields=["材质"] if i < 12 else []))
        Task.objects.bulk_create(tasks)
        Product.objects.bulk_create(products)
        self.client.force_login(self.owner)

        with patch.object(views, "_short_local_time", wraps=views._short_local_time) as formatted:
            page = self.client.get(self.home)
        self.assertEqual(page.status_code, 200)
        context = page.context
        self.assertEqual((context["batch_count"], context["product_count"]), (34, 33))
        self.assertEqual((context["pending_count"], context["pending_more"], context["actionable_count"]),
                         (33, 25, 22))
        self.assertEqual([row["id"] for row in context["pending_batches"]], [t.pk for t in tasks[1:9]])
        self.assertEqual([row["id"] for row in context["actionable_batches"]], [t.pk for t in tasks[12:17]])
        self.assertContains(page, "尚未导入产品")
        self.assertContains(page, "待核对 1 个产品", count=7)
        self.assertContains(page, "去确认", count=5)
        self.assertLessEqual(formatted.call_count, 13)
        url = reverse("enterprise-batch-detail", args=[tasks[12].pk])
        self.assertContains(page, f'href="{url}"')
        self.assertContains(self.client.get(url), f'href="{self.home}"')

        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": context["snapshot_version"]}
        with patch.object(views, "_short_local_time", wraps=views._short_local_time) as formatted:
            self.assertEqual(self.client.get(self.home, **headers).status_code, 204)
        self.assertLessEqual(formatted.call_count, 13)
        # A change beyond either displayed list must update the totals.
        Product.objects.filter(task=tasks[-1]).update(missing_fields=["尺寸"])
        refresh = self.client.get(self.home, **headers)
        self.assertEqual(refresh.status_code, 200)
        self.assertIn('data-testid="stat-actionable">21</span>', refresh.json()["html"])
        self.assertNotIn(tasks[-1].title, refresh.json()["html"])

    def test_ready_count_and_snapshot_match_the_detail_confirmation_gate(self):
        self.client.force_login(self.owner)
        now = timezone.now()
        batches = []
        for i, missing in enumerate(([], ["颜色", "尺寸", "材质"], {"旧字段": "待补"}, "尺寸", {})):
            task = Task.objects.create(title=f"资料核对-{i}", mode="qa", status="awaiting_confirmation",
                                       created_at=now, updated_at=now)
            batches.append(task)
            for pos, fields in enumerate(([], missing), 1):
                Product.objects.create(task=task, position=pos, name="示例", missing_fields=fields,
                                       created_at=now, updated_at=now)
        page = self.client.get(self.home)
        ready = {row["id"] for row in page.context["actionable_batches"]}
        counts = {row["id"]: row["missing_count"] for row in page.context["pending_batches"]}
        for task in batches:
            detail = self.client.get(reverse("enterprise-batch-detail", args=[task.pk]))
            self.assertEqual(task.pk in ready, bool(detail.context["batch_confirmation_marker"]), task.title)
            self.assertEqual(counts[task.pk], detail.context["missing_count"], task.title)
            self.assertContains(detail, "资料待补</span>", count=counts[task.pk])
        self.assertEqual(ready, {batches[0].pk})
        self.assertEqual(page.context["actionable_count"], 1)
        self.assertContains(page, "待核对 1 个产品", count=4)
        self.assertContains(page, "去确认", count=1)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": page.context["snapshot_version"]}
        Product.objects.filter(task=batches[-1], position=2).update(missing_fields=[])
        refresh = self.client.get(self.home, **headers)
        self.assertEqual(refresh.status_code, 200)
        self.assertIn('data-testid="stat-actionable">2</span>', refresh.json()["html"])
        self.assertEqual(refresh.json()["html"].count("去确认"), 2)

    def test_revoked_confirmation_shows_readiness_without_offering_confirmation(self):
        now = timezone.now()
        task = Task.objects.create(title="待确认批次", mode="qa", status="awaiting_confirmation",
                                   created_at=now, updated_at=now)
        Product.objects.create(task=task, position=1, name="示例", created_at=now, updated_at=now)
        self.client.force_login(self.owner)
        initial = self.client.get(self.home)
        self.assertContains(initial, "去确认")
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": initial.context["snapshot_version"]}
        Group.objects.get(name="企业老板").permissions.remove(Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="confirm_product_batch"))
        self.assertEqual(self.client.get(self.home, **headers).status_code, 403)
        page = self.client.get(self.home)
        self.assertEqual(page.context["actionable_count"], 1)
        self.assertContains(page, "查看批次")
        self.assertContains(page, '<span class="status-pill confirmed">资料齐全</span>')
        self.assertNotContains(page, "可确认")
        self.assertNotContains(page, "去确认")
        detail = self.client.get(reverse("enterprise-batch-detail", args=[task.pk]))
        self.assertNotContains(detail, "确认全部资料")

    def test_single_pass_avoids_formatting_the_same_row_twice(self):
        rows = (dict(id=i, title=str(i), updated_at=timezone.now(), status="awaiting_confirmation",
                     product_count=1, missing_count=0) for i in range(40))
        with patch.object(views, "_short_local_time", wraps=views._short_local_time) as formatted:
            result = views.overview_context(rows, batch_count=40, product_count=40, workflow_count=0)
        self.assertEqual((result["pending_count"], result["actionable_count"]), (40, 40))
        self.assertEqual([r["id"] for r in result["pending_batches"]], list(range(8)))
        self.assertEqual(result["pending_batches"][:5], result["actionable_batches"])
        self.assertEqual(formatted.call_count, 8)
