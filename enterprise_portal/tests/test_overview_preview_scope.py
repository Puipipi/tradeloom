"""The preview lengths and the scopes of the destination links must remain explicit."""
from datetime import timedelta

from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, Task
from . import test_home_overview as home


class OverviewPreviewScopeTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(home.HomeOverviewTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def populate(self):
        now = timezone.now()
        batches, products = [], []
        for i in range(112):
            stamp = now - timedelta(minutes=i)
            batch = Task(id=f"x217-{i:03}", title=f"SYN-{i:03}", mode="qa", created_at=stamp,
                         updated_at=stamp, status="confirmed" if i < 100 else "awaiting_confirmation")
            batches.append(batch)
            if i >= 100 and i not in (101, 111):
                products.append(Product(task=batch, position=1, name="SYN", created_at=stamp,
                                        updated_at=stamp, missing_fields=["尺寸"] if i in (102, 110) else []))
        Task.objects.bulk_create(batches)
        Product.objects.bulk_create(products)

    def test_ready_rows_overlap_pending_and_recent_list_is_not_the_pending_list(self):
        self.populate()
        page = self.client.get(self.home)
        self.assertEqual([page.context[k] for k in ("batch_count", "product_count", "pending_count",
                                                    "actionable_count", "pending_more")], [112, 10, 12, 8, 4])
        self.assertContains(page, 'data-testid="actionable-batch-', count=5)
        self.assertContains(page, 'data-testid="pending-batch-', count=8)
        self.assertContains(page, "显示 5 / 8 批")
        self.assertContains(page, "已计入待确认总数")
        self.assertContains(page, "共 12 批，先列最近创建的 8 批")
        url = reverse("enterprise-products")
        self.assertContains(page, f'href="{url}">近期批次与商品（不限状态）</a>')
        latest = self.client.get(url).context["batches"]
        self.assertEqual(len(latest), 100)
        self.assertTrue(all(batch["status"] == "confirmed" for batch in latest))
        self.assertContains(page, "未导入产品的批次无法筛选")
        self.assertContains(page, reverse("enterprise-workbench-products") + "#existing-product-catalog")
        catalog = self.client.get(reverse("enterprise-workbench-products"), {"batch": "x217-109"})
        self.assertContains(catalog, reverse("enterprise-batch-detail", args=["x217-109"]))
        self.assertNotContains(catalog, 'value="x217-111"')
        self.assertContains(self.client.get(reverse("enterprise-batch-detail", args=["x217-111"])), "SYN-111")

    def test_status_follows_the_name_for_empty_incomplete_and_read_only_rows(self):
        self.populate()
        group = Group.objects.get(name="企业老板")
        group.permissions.remove(Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="confirm_product_batch"))
        page = self.client.get(self.home)
        self.assertNotContains(page, "去确认")
        self.assertNotContains(page, "可确认")
        self.assertContains(page, "<th>批次</th><th>状态</th><th>产品</th>")
        for index, status in [(100, "资料齐全"), (101, "尚未导入产品"), (102, "待核对 1 个产品")]:
            row = page.content.decode().split(f'data-testid="pending-batch-x217-{index}"')[1].split("</tr>")[0]
            cells = row.split("</td>")
            self.assertIn(reverse("enterprise-batch-detail", args=[f"x217-{index}"]), cells[0])
            self.assertIn(status, cells[1])
        self.owner.groups.remove(group)
        denied = self.client.get(self.home)
        self.assertNotContains(denied, "SYN-")
        self.assertNotContains(denied, "已计入待确认总数")

    def test_refresh_replaces_preview_copy_when_every_batch_fits(self):
        self.populate()
        page = self.client.get(self.home)
        headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                   "HTTP_X_TRADELOOM_VERSION": page.context["snapshot_version"]}
        self.assertEqual(self.client.get(self.home, **headers).status_code, 204)
        Task.objects.filter(id__gte="x217-104").update(status="confirmed")
        update = self.client.get(self.home, **headers).json()["html"]
        self.assertNotIn("显示 5 / 8 批", update)
        self.assertNotIn("先列最近创建", update)
        self.assertNotIn("还有 4 个待确认批次", update)
        self.assertIn("2 个资料齐全", update)
        self.assertIn("尚未导入产品", update)
