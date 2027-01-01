"""The overflow link must reach older pending batches with products."""
from datetime import timedelta

from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, Task
from . import test_overview_batch_projection as batches


class PendingTargetTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(batches.OverviewBatchProjectionTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.catalog = reverse("enterprise-workbench-products") + "#existing-product-catalog"
        now = timezone.now()
        self.tasks = []
        for i in range(110):
            stamp = now - timedelta(minutes=i)
            self.tasks.append(Task(title=f"批次-{i}", mode="qa", created_at=stamp, updated_at=stamp,
                                   status="confirmed" if i < 100 else "awaiting_confirmation"))
        Task.objects.bulk_create(self.tasks)

    def test_pending_beyond_the_latest_hundred_opens_for_review(self):
        Product.objects.bulk_create([
            Product(task=t, position=1, name="示例", created_at=t.created_at, updated_at=t.updated_at)
            for t in self.tasks[100:]
        ])
        last = self.tasks[-1]
        page = self.client.get(self.home)
        self.assertEqual((page.context["pending_count"], page.context["pending_more"]), (10, 2))
        self.assertNotContains(page, last.title)
        self.assertContains(page, "还有 2 个待确认批次")
        notice = page.content.decode().split("还有 2 个待确认批次")[1].split("</p>")[0]
        self.assertIn(f'href="{self.catalog}"', notice)
        catalog = self.client.get(self.catalog)
        self.assertContains(catalog, 'id="existing-product-catalog"')
        self.assertContains(catalog, f'value="{last.pk}"')
        selected = self.client.get(reverse("enterprise-workbench-products"), {"batch": last.pk})
        detail = reverse("enterprise-batch-detail", args=[last.pk])
        self.assertContains(selected, f'href="{detail}">{last.title}</a>')
        self.assertTrue(self.client.get(detail).context["batch_confirmation_marker"])
        group = Group.objects.get(name="企业老板")
        group.permissions.remove(Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="confirm_product_batch"))
        readonly = self.client.get(self.home)
        self.assertContains(readonly, self.catalog)
        self.assertNotContains(readonly, "去确认")
        self.assertNotContains(self.client.get(detail), "确认全部资料")
        self.owner.groups.remove(group)
        self.assertNotContains(self.client.get(self.home), self.catalog)

    def test_no_product_means_no_catalog_filter(self):
        page = self.client.get(self.home)
        self.assertContains(page, "还有 2 个待确认批次")
        self.assertNotContains(page, self.catalog)
