from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry


class LedgerTransferTests(EmailVerifiedTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="transfer", email="transfer@example.test")
        self.other = User.objects.create_user(username="other", email="other@example.test")
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
                              codename__in=("view_business_data", "view_all_enterpriseentry")))
        self.owner.groups.add(group)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-workbench-products")
        self.client.get(self.url)

    def send(self, action, text, *, upload=False):
        data = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
                "owner_sku_action": action, "sku_import_key": uuid4().hex}
        if upload:
            data["sku_csv"] = SimpleUploadedFile("items.csv", text.encode())
        else:
            data["csv_text"] = text
        return self.client.post(self.url, data)

    def test_catalog_and_costs_are_separate_and_export_scoped(self):
        OwnerSku.objects.create(owner=self.other, sku="AB-OTHER")
        self.assertEqual(self.send("ledger_catalog", "SKU,名称,采购价CNY\nAB-1,=1+1,34\nCD-2,Ribbon,33").status_code, 200)
        self.assertFalse(OwnerSkuCostEntry.objects.exists())
        self.assertEqual(self.send("ledger_costs", "SKU,名称,采购价CNY\nAB-1,Changed,0", upload=True).status_code, 200)
        self.assertEqual(OwnerSkuCostEntry.objects.get().cost_cny, 0)
        self.assertEqual(self.send("ledger_costs", "SKU,采购价CNY\nAB-1,1\nAB-OTHER,2").status_code, 400)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 1)
        response = self.client.get(self.url, {"ledger_export": "csv", "owner_sku_q": "AB-"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        body = response.content.decode("utf-8-sig")
        self.assertIn("AB-1,'=1+1", body)
        self.assertNotIn("CD-2", body)
        self.assertNotIn("AB-OTHER", body)
        selected = self.client.get(self.url, {"ledger_export": "csv", "ledger_q": "ribbon",
                                              "ledger_state": "pend", "period_market": "JP", "period_month": "2026-12"})
        self.assertIn("CD-2", selected.content.decode())
        self.assertNotIn("AB-1", selected.content.decode())
        self.assertEqual(self.send("ledger_costs", "SKU,售价JPY\nCD-2,123").status_code, 200)
        self.assertEqual(OwnerSkuCostEntry.objects.get(sku__sku="CD-2").price_currency, "JPY")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url, {"ledger_export": "csv"}).status_code, 403)
        self.assertEqual(self.send("ledger_catalog", "SKU\nNEW").status_code, 403)
