from datetime import date
from io import BytesIO

from django.contrib.auth.models import User
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import CompanyProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase


class OrderWorksheetTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("demoform", email="demoform@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines") + "?prepare="
        self.order = TradeOrder.objects.create(owner=self.owner, number="OLD-001", customer="非收货人",
                                               currency="USD", due=date(2026, 10, 3), revision=6)
        self.profile = CompanyProfile.objects.create(owner=self.owner, name_en="TEST", name_cn="企业",
                                                     client_refs="内部信息", usd_tail="8710")
        for name in ("旧名", "新版缎带"):
            TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
                                     details={"item": "003", "name": name, "qty": 500})
        self.chosen = {"source_order": str(self.order.pk), "source_revision": 6,
                       "revision": self.profile.revision, "reviewed": "on"}

    def test_purposes_limit_fields_and_preserve_sources(self):
        for kind in ("booking", "origin", "declaration", "release", "forex"):
            url = self.url + kind
            self.assertNotContains(self.client.get(url), self.order.number)
            page = self.client.post(url, {"bring_order": self.order.number})
            self.assertContains(page, "已选订单")
            initial = page.context["worksheet"].initial
            self.assertEqual(initial["order_number"], self.order.number)
            data = dict(initial, **self.chosen, entry_0="=9+8")
            sheet = load_workbook(BytesIO(self.client.post(url, data).content)).active
            text = str(list(sheet.values))
            for excluded in ("非收货人", "旧名", "8710", "内部信息", "500"):
                self.assertNotIn(excluded, text)
            self.assertIn("所选订单", text)
            self.assertIn("企业资料", text)
            self.assertIn("本次填写", text)
            self.assertIn("待核对", text)
            self.assertEqual("新版缎带" in text, kind not in ("forex", "release"))
            self.assertEqual("USD" in text, kind == "forex")
            self.assertFalse(any(c.data_type == "f" for row in sheet for c in row))

    def test_unknown_and_other_owner_input_do_not_disclose_records(self):
        other = User.objects.create_superuser("otherform", email="otherform@example.test")
        self.client.force_login(other)
        url = self.url + "booking"
        result = self.client.post(url, {"bring_order": self.order.number})
        self.assertContains(result, "没找到此订单")
        self.assertNotContains(result, "新版缎带")
        self.assertEqual(self.client.post(url, self.chosen).status_code, 404)
        self.client.force_login(User.objects.create_user("employeeform", email="employeeform@example.test"))
        self.assertEqual(self.client.post(url, {"bring_order": self.order.number}).status_code, 403)

    def test_review_and_current_revision_required(self):
        url = self.url + "origin"
        post = dict(self.chosen, order_number="替换", entry_1="待核国家")
        self.assertContains(self.client.post(url, dict(post, reviewed="")), "已选订单")
        self.assertEqual(self.client.post(url, dict(post, revision=0)).status_code, 409)
        self.assertEqual(self.client.post(url, dict(post, source_revision=2)).status_code, 409)
        sheet = load_workbook(BytesIO(self.client.post(url, post).content)).active
        self.assertIn(("内部订单号", "替换", "本次填写"), list(sheet.values))
        self.order.refresh_from_db()
        self.assertEqual(self.order.number, "OLD-001")
        self.assertEqual(self.order.steps.count(), 2)

    def test_manual_entry_still_available(self):
        result = self.client.post(self.url + "release", {"entry_0": "手填", "reviewed": "on",
                                                         "revision": self.profile.revision})
        sheet = load_workbook(BytesIO(result.content)).active
        self.assertIn("手填", str(list(sheet.values)))
        self.assertNotIn("OLD-001", str(list(sheet.values)))
