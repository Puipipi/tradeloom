from django.contrib.auth.models import User
from django.db import transaction
from django.urls import reverse

from enterprise_portal.deadlines import today
from enterprise_portal.models import PurchaseDraft, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class InternalDraftReviewTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("review-owner", email="owner@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")

    def assert_rejected(self, url, fields, form_key, name):
        for value in ("1", "true", "True", "0", "off", "no", "invalid", " on ", ["false", "on"], ["on", "false"], ["on", "on"]):
            with self.subTest(field=name, value=value), transaction.atomic():
                response = self.client.post(url, {**fields, name: value})
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Content-Disposition", response)
                form = response.context[form_key]
                self.assertIn(name, form.errors)
                self.assertContains(response, form.errors[name][0])
                self.assertFalse(form[name].value())
                self.assertFalse(PurchaseDraft.objects.exists())

    def test_worksheet_review(self):
        target = self.url + "?prepare=vendor"
        fields = {"revision": 0, "entry_0": "模拟资料"}
        self.assert_rejected(target, fields, "worksheet", "reviewed")
        response = self.client.post(target, dict(fields, reviewed="on"))
        self.assertIn("vendor-review.xlsx", response["Content-Disposition"])

    def purchase(self, action):
        order = TradeOrder.objects.create(owner=self.owner, number="QA-REVIEW", customer="模拟",
                                          due=today(), currency="USD")
        order.steps.create(actor=self.owner, kind="design",
                           details={"item": "A", "name": "样款", "qty": 5, "per_box": 5})
        line = order.steps.create(actor=self.owner, kind="material", details={
            "item": "A", "material": "R1", "name": "样品", "vendor": "甲厂", "purchase": "PO-1",
            "usage": 1, "spare": 0, "unit": "米", "unit_price": "1.20", "tax": "含税",
            "checks": "对样", "arrival": today().isoformat(),
        })
        url = self.url + f"?order={order.pk}&line={line.pk}&draft=1"
        fields = dict(action=action, revision=order.revision, buyer="采购方", supplier="甲厂", dated=today(),
                      edition="01", payment="按约付款", quality="检查接头", secret="本批专用", breach="按约处理", reason="首稿")
        self.assert_rejected(url, fields, "draft_form", "confirmed")
        return url, fields

    def test_purchase_download_review(self):
        url, fields = self.purchase("download")
        response = self.client.post(url, dict(fields, confirmed="on"))
        self.assertIn("purchase-review.xlsx", response["Content-Disposition"])
        self.assertFalse(PurchaseDraft.objects.exists())

    def test_purchase_archive_review(self):
        url, fields = self.purchase("archive")
        response = self.client.post(url, dict(fields, confirmed="on"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PurchaseDraft.objects.get().edition, "01")
