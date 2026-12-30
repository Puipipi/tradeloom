"""Follow the existing product order picker across pages with synthetic, tied updates."""
from datetime import timedelta
from html import unescape
import re
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import UUID

from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Product, Task
from . import test_trade_handoff as workflow


class ProductOrderPaginationTests(EmailVerifiedTestCase):
    verified_client = workflow.TradeHandoffTests.verified_client

    @classmethod
    def setUpTestData(cls):
        workflow.TradeHandoffTests.setUpTestData.__func__(cls)
        now = timezone.now()
        task = Task.objects.create(title="Batch", mode="test", status="completed", created_at=now, updated_at=now)
        cls.product = Product.objects.create(task=task, position=1, sku="SKU-131", name="R&D +",
                                             created_at=now, updated_at=now)
        cls.url = reverse("enterprise-workbench-product-detail", args=[cls.product.pk])
        cls.filters = {"q": "R&D +", "state": "confirmed", "batch": str(task.pk), "page": "3"}
        cls.keys = []
        # The newest group has larger UUIDs. Within each group the timestamps are tied.
        for n in range(1, 42):
            order = TradeOrder.objects.create(
                id=UUID(int=n + 100 if n <= 20 else n), owner=cls.owner, number=f"Match-{n:02}",
                customer=f"PrivateBuyer-{n:02}", currency="USD", due=timezone.localdate(),
            )
            cls.keys.append(str(order.pk))
            TradeStep.objects.create(order=order, actor=cls.owner, kind="design",
                                     details={"item": cls.product.sku, "customer_part": f"PrivatePart-{n:02}"})
        TradeOrder.objects.filter(pk__in=cls.keys[:20]).update(updated=now)
        TradeOrder.objects.filter(pk__in=cls.keys[20:]).update(updated=now - timedelta(days=1))
        TradeStep.objects.create(order_id=cls.keys[20], actor=cls.owner, kind="design",
                                 details={"item": cls.product.sku, "customer_part": "LatestPart"})
        cls.excluded = []
        for label, owner, sku in (("Peer", cls.other_owner, cls.product.sku), ("Prefix", cls.owner, "SKU-1310"),
                                  ("Case", cls.owner, "sku-131")):
            other = TradeOrder.objects.create(owner=owner, number="Other-" + label, customer="PrivateBuyer-X",
                                              currency="USD", due=timezone.localdate())
            cls.excluded.append(str(other.pk))
            TradeStep.objects.create(order=other, actor=owner, kind="design",
                                     details={"item": sku, "customer_part": cls.product.sku})

    def setUp(self):
        super().setUp()
        self.client, _ = self.verified_client()

    def follow_order_link(self, page, label):
        link = re.search(r'href="([^"]*#sku-orders)">' + label + '</a>', page.content.decode())
        self.assertIsNotNone(link, label)
        return self.client.get(urljoin(self.url, unescape(link[1])))

    def options(self, page):
        self.assertEqual(page.status_code, 200)
        for secret in ("PrivateBuyer", "PrivatePart", "LatestPart", "Other-Peer", *self.excluded):
            self.assertNotContains(page, secret)
        return re.findall(r'<option value="([^"]+)">Match-\d+</option>', page.content.decode())

    def test_stable_unique_pages_and_no_implicit_order_selection(self):
        first = self.client.get(self.url)
        self.assertEqual(self.options(first), self.keys[:20])
        self.assertContains(first, "共 41 单")
        second = self.follow_order_link(first, "下一页")
        self.assertEqual(self.options(second), self.keys[20:40])
        last = self.follow_order_link(second, "下一页")
        self.assertEqual(self.options(last), self.keys[40:])
        self.assertNotContains(last, ">下一页</a>")
        self.assertEqual(self.options(self.follow_order_link(last, "上一页")), self.keys[20:40])
        self.assertEqual(self.options(self.follow_order_link(second, "上一页")), self.keys[:20])

    def test_submit_order_21_then_reselect_and_return_with_independent_product_filters(self):
        before = list(TradeOrder.objects.values_list("pk", "updated", "revision"))
        count = TradeStep.objects.count()
        first = self.client.get(self.url, self.filters)
        second = self.follow_order_link(first, "下一页")
        self.assertEqual(self.options(second), self.keys[20:40])
        form = second.content.decode().split('action="#sku-orders">', 1)[1].split('</form>', 1)[0]
        fields = {k: unescape(v) for k, v in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form)}
        self.assertEqual(fields, {**self.filters, "sku_order_page": "2"})
        fields["sku_order"] = re.search(r'<option value="([^"]+)">Match-21</option>', form)[1]
        selected = self.client.get(self.url, fields)
        self.assertContains(selected, "PrivateBuyer-21")
        self.assertContains(selected, "LatestPart")
        for hidden in ("PrivatePart-21", "PrivateBuyer-22", "Match-22"):
            self.assertNotContains(selected, hidden)
        self.assertIn("no-store", selected["Cache-Control"])
        back = self.follow_order_link(selected, "重选订单")
        self.assertEqual(self.options(back), self.keys[20:40])
        for response in (first, second, selected, back):
            query = urlsplit(response.context["product_list_url"]).query
            self.assertEqual(parse_qs(query), {k: [v] for k, v in self.filters.items()})
        self.assertEqual(list(TradeOrder.objects.values_list("pk", "updated", "revision")), before)
        self.assertEqual(TradeStep.objects.count(), count)

    def test_stale_page_uses_last_page_and_never_substitutes_an_order(self):
        stale = self.client.get(self.url, {"sku_order_page": "999999999"})
        self.assertEqual(self.options(stale), self.keys[40:])
        self.assertContains(stale, "已显示最后一页")
        self.assertContains(stale, 'name="sku_order_page" value="3"')
        self.assertEqual(self.options(self.follow_order_link(stale, "上一页")), self.keys[20:40])
        self.product.sku = "REPLACED"
        self.product.save(update_fields=["sku"])
        empty = self.client.get(self.url, {"sku_order_page": "2"})
        self.assertContains(empty, "暂无同款号订单")
        self.assertNotContains(empty, 'name="sku_order"')
        stale_order = self.client.get(self.url, {"sku_order_page": "2", "sku_order": self.keys[20]})
        self.assertEqual(stale_order.status_code, 404)

    def test_twenty_matches_fit_one_page_even_with_repeated_design_steps(self):
        self.product.sku = "ONE-PAGE"
        self.product.save(update_fields=["sku"])
        for key in self.keys[:20] + self.keys[:1]:
            TradeStep.objects.create(order_id=key, actor=self.owner, kind="design",
                                     details={"item": self.product.sku, "customer_part": "LatestPart"})
        page = self.client.get(self.url)
        self.assertEqual(self.options(page), self.keys[:20])
        self.assertNotContains(page, 'aria-label="同款号订单分页"')
        self.assertNotContains(page, 'name="sku_order_page"')
        stale = self.client.get(self.url, {"sku_order_page": "2"})
        self.assertEqual(self.options(stale), self.keys[:20])
        self.assertContains(stale, 'name="sku_order_page" value="1"')
        self.assertNotContains(stale, 'aria-label="同款号订单分页"')

    def test_bad_filters_and_unauthorized_pages_are_rejected(self):
        for bad in ("", "-1", "0", "01", "1.5", "+2", " 2", "２", "1000000000", ["1", "2"]):
            with self.subTest(bad=bad):
                invalid = self.client.get(self.url, {"sku_order_page": bad, "sku_order": self.keys[20]})
                self.assertNotContains(invalid, "PrivateBuyer", status_code=400)
        for extra in ({"sku_order": self.keys[20:22]}, {"page": ["1", "2"]}, {"owner": self.other_owner.pk},
                      {"batch": "../x"}, {"state": "invalid"}):
            self.assertEqual(self.client.get(self.url, {"sku_order_page": "2", **extra}).status_code, 400)
        for wrong in self.excluded:
            self.assertEqual(self.client.get(self.url, {"sku_order_page": "2", "sku_order": wrong}).status_code, 404)
        raw = Client()
        raw.force_login(self.owner)
        self.assertEqual(raw.get(self.url, {"sku_order_page": "2"}).status_code, 302)
        for site in ("same-site", "cross-site"):
            denied = self.client.get(self.url, {"sku_order_page": "2"}, HTTP_SEC_FETCH_SITE=site)
            self.assertNotContains(denied, "Match-21", status_code=403)
        self.owner.user_permissions.add(Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="view_business_data"))
        self.owner.groups.clear()
        self.assertNotContains(self.client.get(self.url), "sku-orders")
        for selector in ({}, {"sku_order": self.keys[20]}):
            denied = self.client.get(self.url, {"sku_order_page": "2", **selector})
            self.assertNotContains(denied, "PrivateBuyer", status_code=403)
