"""Marketplace preparation stays inside the permission-checked catalog page."""
import re

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase


class SellerPreparationTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = User.objects.create_user("seller-fixture", email="seller@example.invalid")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.catalog = reverse("enterprise-catalog-images")

    def test_preparation_and_copy_use_existing_owner_pages(self):
        page = self.client.get(self.catalog)
        self.assertContains(page, 'id="seller-preparation"', count=1)
        html = page.content.decode()
        guide = html.split('id="seller-preparation"', 1)[1].split("</section>", 1)[0]
        self.assertLess(html.index('id="seller-preparation"'), html.index('id="photo-form"'))
        self.assertNotRegex(guide, r"<(?:form|input|button|script|iframe|img|link)\b")
        products = reverse("enterprise-workbench-products")
        worksheet = reverse("enterprise-deadlines") + "?prepare=platform"
        for url in (products + "#owner-sku-period", worksheet, "#promo-title"):
            self.assertIn(f'href="{url}"', guide)
        self.assertContains(self.client.get(products), 'id="owner-sku-period"')
        self.assertContains(self.client.get(worksheet), "拟售产品")
        self.assertContains(page, 'id="promo-title"')
        for label in ("起订量", "数量档", "同款", "模拟图", "不会自动发布"):
            self.assertIn(label, guide)

    def test_references_are_fixed_readable_and_only_open_on_request(self):
        page = self.client.get(self.catalog, {"next": "private-test-marker"})
        self.assertContains(page, 'id="seller-preparation"')
        guide = page.content.decode().split('id="seller-preparation"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("private-test-marker", guide)
        references = (
            "https://seller.alibaba.com/us/how-to-start",
            "https://service.made-in-china.com/help/guide/trade-others/7059.htm",
            "https://sell.amazon.com/blog/amazon-product-listings",
        )
        self.assertCountEqual(re.findall(r'href="(https?://[^"]+)"', guide), references)
        for url in references:
            self.assertIn(f'href="{url}" target="_blank" rel="noopener noreferrer"', guide)
            self.assertIn(f'>{url}</a>', guide.replace("<wbr>", ""))

    def test_loss_of_business_access_removes_guide_and_local_destinations(self):
        self.assertContains(self.client.get(self.catalog), "平台入驻与商品上架")
        self.owner.groups.add(Group.objects.get(name="工厂登记员"))
        for url in (self.catalog, reverse("enterprise-deadlines") + "?prepare=platform",
                    reverse("enterprise-workbench-products")):
            page = self.client.get(url)
            self.assertIn(page.status_code, (302, 403))
            self.assertNotIn(b"seller-preparation", page.content)
