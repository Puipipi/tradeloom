from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.business import product_revision_history
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, ProductRevision, Task


class ProductRevisionLiteralTests(EmailVerifiedTestCase):
    def setUp(self):
        owner = User.objects.create_user("history-owner", email="history@example.test")
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner.groups.add(group)
        self.client.force_login(owner)
        now = timezone.now()
        batch = Task.objects.create(title="review history", mode="demo", status="confirmed", created_at=now, updated_at=now)
        self.product = Product.objects.create(task=batch, position=0, sku="CURRENT", name="Updated", created_at=now, updated_at=now)

    def test_applied_review_text_survives_a_later_save_on_both_history_views(self):
        old = dict(sku="250", name='"Ribbon"', category="true", material="100", size="2.50", color="null")
        ProductRevision.objects.create(product=self.product, version=1, status="confirmed", snapshot=old,
                                       source_refs={"source": "human_review"})
        ProductRevision.objects.create(product=self.product, version=2, status="needs_review",
                                       snapshot={"sku": "CURRENT", "name": "Updated"})
        for url in (reverse("enterprise-workbench-products"),
                    reverse("enterprise-workbench-product-detail", args=[self.product.pk])):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                rows = (response.context["revisions"] if "revisions" in response.context
                        else response.context["products"][0]["revisions"])
                self.assertEqual([row["version"] for row in rows], [2, 1])
                self.assertEqual([value for _, value in rows[1]["facts"]], list(old.values()))
                if "revisions" in response.context:
                    self.assertContains(response, "<span>SKU</span><strong>250</strong>")
                    self.assertContains(response, "<span>尺寸</span><strong>2.50</strong>")
                else:
                    self.assertContains(response, 'class="revision-snapshot">SKU 250 ·')
                    self.assertContains(response, " · 尺寸 2.50 ·")

    def test_non_text_values_stay_out_of_version_history(self):
        ProductRevision.objects.create(
            product=self.product, version=1, status="draft",
            snapshot={"sku": 250, "name": {"private": "hidden"}, "category": True,
                      "material": ["private"], "size": 2.5, "color": None},
        )
        with self.assertNumQueries(1):
            rows = product_revision_history([self.product.pk])[self.product.pk]
        self.assertEqual([value for _, value in rows[0]["facts"]], [""] * 6)
