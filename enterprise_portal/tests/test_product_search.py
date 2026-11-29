
import datetime

from django.contrib.auth.models import Group, Permission, User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, Product, ProductRevision, Task


class ProductSearchTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        task = Task.objects.create(title="合成测试批次", mode="test", status="completed", created_at=now, updated_at=now)
        Product.objects.bulk_create([
            Product(task=task, position=index, sku=f"SKU-{index:03d}",
                    name=f"商品 {index}" if index else "唯一旧商品 <测试>",
                    image_stored_name="private.test.marker", created_at=now,
                    updated_at=now + datetime.timedelta(seconds=index))
            for index in range(110)
        ])
        owner_group = Group.objects.create(name="企业老板")
        factory_group = Group.objects.create(name="工厂登记员")
        cls.owner = User.objects.create_user(username="search-owner", email="search-owner@example.test")
        cls.factory = User.objects.create_user(username="search-factory", email="search-factory@example.test")
        grants = Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        )
        for user, group in ((cls.owner, owner_group), (cls.factory, factory_group)):
            group.permissions.add(*grants)
            user.groups.add(group)

    def test_fixed_projection_finds_old_products_and_preserves_order(self):
        self.client.force_login(self.owner)
        url = reverse("enterprise-products")
        first = self.client.get(url)
        self.assertContains(first, "SKU-109")
        self.assertNotContains(first, "SKU-000")
        self.assertContains(first, "合成测试批次")
        fifth = self.client.get(url, {"page": 5, "q": "SKU-"})
        self.assertContains(fifth, "SKU-000")
        self.assertNotContains(fifth, "SKU-109")
        self.assertNotContains(fifth, "private.test.marker")
        exact = self.client.get(url, {"q": "sku-000"})
        self.assertContains(exact, "唯一旧商品 &lt;测试&gt;")
        self.assertContains(self.client.get(url, {"q": "唯一旧商品"}), "SKU-000")
        self.assertContains(self.client.get(url, {"q": "零结果"}), "没有符合条件")
        for query in ("?q=" + "x" * 121, "?field=price", "?q=x&q=y", "?page=0"):
            self.assertEqual(self.client.get(url + query).status_code, 400)
        self.assertEqual(self.client.get(reverse("enterprise-customers"), {"q": "SKU"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("enterprise-quotations"), {"q": "SKU"}).status_code, 400)

    def test_search_keeps_factory_role_denied_with_direct_business_grant(self):
        self.client.force_login(self.factory)
        self.assertEqual(self.client.get(reverse("enterprise-products"), {"q": "SKU-000"}).status_code, 403)

    def test_overview_batch_links_show_only_exact_read_only_products(self):
        now = timezone.now()
        complete = Task.objects.create(title="合成资料齐全批次", mode="test", status="awaiting_confirmation",
                                       created_at=now, updated_at=now)
        pending = Task.objects.create(pk="legacy-batch_01", title="合成资料待补批次", mode="test",
                                      status="awaiting_confirmation", created_at=now, updated_at=now)
        Product.objects.create(task=complete, position=0, sku="BATCH-1", name="同批商品", material="合成材质",
                               image_filename="private-attachment.png", image_stored_name="private.test.marker",
                               created_at=now, updated_at=now)
        Product.objects.create(task=pending, position=0, sku="BATCH-2", name="另一批商品",
                               missing_fields=["材质", "private-evidence-marker"], created_at=now, updated_at=now)
        overview = reverse("enterprise-workbench-overview")
        complete_url = reverse("enterprise-batch-detail", args=[complete.pk])
        pending_url = reverse("enterprise-batch-detail", args=[pending.pk])
        self.assertRedirects(self.client.get(complete_url), f"/accounts/login/?next={complete_url}")
        upgrade_cookie = Client()
        upgrade_cookie.force_login(self.owner)
        self.assertRedirects(upgrade_cookie.get(complete_url), f"/accounts/login/?next={complete_url}")
        self.client.force_login(self.owner)
        home = self.client.get(overview)
        self.assertContains(home, f'href="{complete_url}"', count=3)
        self.assertContains(home, f'href="{pending_url}"', count=1)
        self.assertContains(home, "查看批次")
        detail = self.client.get(complete_url)
        self.assertContains(detail, f'data-batch-id="{complete.pk}"')
        self.assertContains(detail, f'href="{overview}"')
        self.assertContains(detail, "同批商品")
        self.assertContains(detail, "合成材质")
        self.assertIn("no-store", detail["Cache-Control"])
        for private in ("另一批商品", "private-attachment.png", "private.test.marker", "导出 CSV", "确认全部资料", "/api/tasks/"):
            self.assertNotContains(detail, private)
        other = self.client.get(pending_url)
        self.assertContains(other, f'data-batch-id="{pending.pk}"')
        self.assertContains(other, '<span class="missing-chip">材质</span>', html=True)
        self.assertNotContains(other, "private-evidence-marker")
        self.assertNotContains(other, "同批商品")
        self.assertEqual(self.client.get(reverse("enterprise-batch-detail", args=["missing-batch"])).status_code, 404)
        self.assertEqual(self.client.get(complete_url, {"batch": pending.pk}).status_code, 404)
        self.assertEqual(self.client.get(complete_url + "another/").status_code, 404)
        self.assertEqual(self.client.post(complete_url, {"confirm": "1"}).status_code, 405)
        complete.refresh_from_db()
        self.assertEqual(complete.status, "awaiting_confirmation")
        self.assertEqual(complete.updated_at, now)
        self.assertFalse(ProductRevision.objects.filter(product__task=complete).exists())
        self.client.force_login(self.factory)
        self.assertEqual(self.client.get(complete_url).status_code, 403)
        self.client.force_login(self.owner)
        self.owner.groups.clear()
        self.assertEqual(self.client.get(pending_url).status_code, 403)
        self.assertNotContains(self.client.get(overview), complete_url)

    def test_embedded_products_share_the_fixed_search_and_role_boundary(self):
        url = reverse("enterprise-workbench-products")
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertRedirects(unverified.get(url), f"/accounts/login/?next={url}")

        self.client.force_login(self.owner)
        first = self.client.get(url)
        self.assertTemplateUsed(first, "workbench/products.html")
        self.assertContains(first, 'data-business-embed="true"')
        self.assertContains(first, f'action="{url}"')
        self.assertContains(first, "SKU-109")
        self.assertContains(first, "合成测试批次")
        self.assertContains(first, 'href="?q=&amp;page=2"')
        self.assertEqual(first["X-Frame-Options"], "DENY")

        fifth = self.client.get(url, {"q": "SKU-", "page": 5})
        self.assertContains(fifth, "SKU-000")
        self.assertContains(fifth, "唯一旧商品 &lt;测试&gt;")
        for marker in ("private.test.marker", 'data-testid="main-nav"', "/tasks/"):
            self.assertNotContains(fifth, marker)

        for query in ("?q=" + "x" * 121, "?state=ready", "?q=x&q=y", "?page=0"):
            self.assertEqual(self.client.get(url + query).status_code, 400)
        self.assertEqual(self.client.put(url).status_code, 405)

        self.client.force_login(self.factory)
        self.assertEqual(self.client.get(url, {"q": "SKU-000"}).status_code, 403)

    def test_embedded_filters_use_the_latest_revision_and_preserve_pagination(self):
        task = Task.objects.get(title="合成测试批次")
        other = Task.objects.create(title="另一批次", mode="test", status="created",
                                    created_at=timezone.now(), updated_at=timezone.now())
        products = list(Product.objects.order_by("sku")[:27])
        ProductRevision.objects.bulk_create([
            ProductRevision(product=product, version=1, status="draft") for product in products
        ] + [
            ProductRevision(product=product, version=2, status="confirmed", source_refs={"source": "legacy_csv"})
            for product in products
        ])
        Product.objects.filter(pk=products[0].pk).update(task=other)
        url = reverse("enterprise-workbench-products")
        self.client.force_login(self.owner)
        filters = {"q": "SKU-", "state": "confirmed", "batch": task.pk}
        first = self.client.get(url, filters)
        self.assertContains(first, 'id="product-state"')
        self.assertContains(first, 'id="product-batch"')
        self.assertContains(first, f'href="?q=SKU-&amp;state=confirmed&amp;batch={task.pk}&amp;page=2"')
        self.assertEqual([product["source"] for product in first.context["products"]], ["CSV 导入"] * 25)
        self.assertEqual(first.context["result_count"], 26)
        self.assertEqual(len(first.context["products"]), 25)
        second = self.client.get(url, {**filters, "page": 2})
        self.assertEqual(len(second.context["products"]), 1)
        self.assertContains(second, "SKU-001")
        detail_url = second.context["products"][0]["detail_url"]
        detail = self.client.get(detail_url)
        self.assertContains(detail, f'href="{url}?q=SKU-&amp;state=confirmed&amp;batch={task.pk}&amp;page=2"', count=2)
        self.assertEqual(self.client.get(url, {**filters, "state": "draft"}).context["result_count"], 0)
        self.assertEqual(self.client.get(url, {**filters, "batch": other.pk}).context["result_count"], 1)
        for invalid in ("?state=unknown", "?batch=../x", "?state=draft&state=confirmed", "?batch=x&batch=y"):
            self.assertEqual(self.client.get(url + invalid).status_code, 400)

    def test_legacy_product_identifier_does_not_break_listing(self):
        now = timezone.now()
        Product.objects.create(
            pk="legacy/product", task=Task.objects.get(title="合成测试批次"), position=120,
            sku="LEGACY-PRODUCT", name="旧标识商品", created_at=now, updated_at=now,
        )
        self.client.force_login(self.owner)
        url = reverse("enterprise-workbench-products")
        response = self.client.get(url, {"q": "LEGACY-PRODUCT"})
        self.assertContains(response, '<strong class="mono">LEGACY-PRODUCT</strong>', html=True)
        self.assertNotContains(response, 'href="' + url + "legacy/")

    def test_embedded_detail_projects_only_whitelisted_revision_fields(self):
        product = Product.objects.get(sku="SKU-000")
        Product.objects.filter(pk=product.pk).update(
            category="当前分类", material="当前材质", size="当前尺寸", color="当前颜色",
            image_filename="private-image.png", missing_fields=["材质", "private-missing"],
        )
        for version, status, source in (
            (2, "confirmed", "intake"),
            (10, "draft", "product_facts_restore_backup"),
            (1, "private-status", "private-source"),
        ):
            ProductRevision.objects.create(
                product=product, version=version, status=status, reviewer="private-reviewer",
                snapshot={"sku": f"HIST-{version}", "name": "历史商品", "category": "历史分类",
                          "material": "历史材质", "size": "历史尺寸",
                          "color": {"nested": "private-non-string"} if version == 10 else "历史颜色",
                          "image_filename": "private-snapshot.png", "quote": "private-quote",
                          "customer": "private-customer"},
                source_refs={"source": source, "actor": "private-actor", "directory": "private-directory"},
                field_sources={"sku": "private-field-source"},
            )
        url = reverse("enterprise-workbench-product-detail", args=[product.pk])
        list_url = reverse("enterprise-workbench-products")
        self.assertEqual(self.client.get(url).status_code, 302)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(url).status_code, 302)
        self.client.force_login(self.owner)
        main = self.client.get(list_url, {"q": "SKU-000"})
        self.assertContains(main, "恢复前备份")
        self.assertContains(main, "草稿")
        self.assertContains(main, f'<details class="version-history" data-testid="version-history-{product.pk}">')
        self.assertContains(main, "<summary>版本历史（3）</summary>", html=True)
        for value in ("历史分类", "历史材质", "历史尺寸", "历史颜色", "来源资料导入", "来源未记录"):
            self.assertContains(main, value)
        self.assertEqual([row["version"] for row in main.context["products"][0]["revisions"]], [10, 2, 1])
        self.assertContains(main, '<span class="missing-chip">材质</span>', html=True)
        self.assertNotContains(main, "private-")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual([row["version"] for row in response.context["revisions"]], [10, 2, 1])
        for value in ("历史分类", "历史材质", "历史尺寸", "历史颜色", "当前分类", "当前材质", "当前尺寸", "当前颜色",
                      "来源资料导入", "恢复前备份", "来源未记录", "未知状态", "enterprise-policy-revision"):
            self.assertContains(response, value)
        self.assertNotContains(response, "private-")
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(self.client.get(url, {"next": "https://example.test"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("enterprise-workbench-product-detail", args=["missing"])).status_code, 404)
        old = Product.objects.get(sku="SKU-001")
        previous = self.client.get(reverse("enterprise-workbench-product-detail", args=[old.pk]))
        self.assertContains(previous, "尚无版本记录")
        self.assertFalse(ProductRevision.objects.filter(product=old).exists())
        self.client.force_login(self.factory)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_embedded_customer_and_product_permissions_are_independent(self):
        product = Product.objects.get(sku="SKU-000")
        products_url = reverse("enterprise-workbench-products")
        product_url = reverse("enterprise-workbench-product-detail", args=[product.pk])
        batch_url = reverse("enterprise-batch-detail", args=[product.task_id])
        customers_url = reverse("enterprise-workbench-customers")
        Customer.objects.create(display_name="合成只读客户")
        reader = User.objects.create_user(username="product-customer-reader", email="reader@example.test")
        business = Permission.objects.get(codename="view_business_data")
        customer = Permission.objects.get(content_type__app_label="workbench", codename="view_customer")
        self.client.force_login(reader)
        self.assertEqual(self.client.get(products_url).status_code, 403)
        self.assertEqual(self.client.get(customers_url).status_code, 403)
        reader.user_permissions.add(business)
        self.assertNotContains(self.client.get(products_url), customers_url)
        self.assertNotContains(self.client.get(product_url), batch_url)
        self.assertEqual(self.client.get(batch_url).status_code, 403)
        self.assertEqual(self.client.get(customers_url).status_code, 403)
        reader.user_permissions.add(customer)
        self.assertContains(self.client.get(products_url), customers_url)
        directory = self.client.get(customers_url)
        self.assertContains(directory, "合成只读客户")
        self.assertContains(directory, products_url)
        self.assertContains(directory, "enterprise-policy-revision")
        self.assertEqual(self.client.post(customers_url).status_code, 405)
        self.assertContains(self.client.get(customers_url, {"q": "合成"}), "合成")
        reader.user_permissions.remove(business)
        self.assertEqual(self.client.get(products_url).status_code, 403)
        self.assertEqual(self.client.get(product_url).status_code, 403)
        self.assertNotContains(self.client.get(customers_url), products_url)
