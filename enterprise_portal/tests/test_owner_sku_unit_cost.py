import re
from decimal import Decimal
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry


class OwnerSkuUnitCostTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        cls.owner = User.objects.create_user(username="unit-cost-owner", email="unit-cost@example.test")
        cls.other = User.objects.create_user(username="unit-cost-other", email="other-unit-cost@example.test")
        cls.owner.groups.add(group)
        cls.other.groups.add(group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="COST-USD-1")
        cls.foreign = OwnerSkuCostEntry.objects.create(sku=cls.sku, request_key="a" * 32,
            payload_digest="b" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))
        cls.zero_sku = OwnerSku.objects.create(owner=cls.owner, sku="COST-ZERO-1")
        cls.zero = OwnerSkuCostEntry.objects.create(sku=cls.zero_sku, request_key="c" * 32,
            payload_digest="d" * 64, price=0, price_currency="CNY", cost_cny=0,
            freight_cny=0, commission=0)
        cls.missing_sku = OwnerSku.objects.create(owner=cls.owner, sku="COST-MISSING-1")
        cls.missing = OwnerSkuCostEntry.objects.create(sku=cls.missing_sku, request_key="e" * 32,
            payload_digest="f" * 64, price=10, price_currency="USD", cost_cny=None,
            freight_cny=0, commission=Decimal("0.1"))
        cls.foreign_owner_sku = OwnerSku.objects.create(owner=cls.other, sku="PRIVATE-COST-1")
        OwnerSkuCostEntry.objects.create(sku=cls.foreign_owner_sku, request_key="1" * 32,
            payload_digest="2" * 64, price=10, price_currency="USD", cost_cny=1,
            freight_cny=0, commission=0)

    def verified_client(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200)
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        return client, token

    def post(self, client, csrf, sku, duty="10", fx="7", filters=None):
        payload = {
            "csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview", "sku_id": sku,
            "duty_rate": duty, "fx_rate": fx,
        }
        payload.update(filters or {"owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1"})
        return client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                           content_type="application/x-www-form-urlencoded")

    def test_non_cny_preview_uses_latest_owner_snapshot_and_explicit_inputs(self):
        client, csrf = self.verified_client()
        response = self.post(client, csrf, self.sku.pk, duty="20%", fx="7", filters={
            "owner_sku_q": "COST-USD-1", "owner_sku_active": "all", "owner_sku_page": "1",
        })
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertEqual(response.context["owner_sku_filters"]["q"], "COST-USD-1")
        self.assertContains(response, "成本快照时间")
        cost_anchor = f"#owner-sku-cost-result-{self.sku.pk}"
        self.assertContains(response, f'action="{reverse("enterprise-workbench-products")}{cost_anchor}"')
        self.assertContains(response, f'<summary id="owner-sku-cost-result-{self.sku.pk}" autofocus>单件成本测算</summary>')
        self.assertContains(response, f'formaction="{reverse("enterprise-workbench-products-fx-reference")}{cost_anchor}"')
        result = response.context["owner_sku_cost_result"]
        self.assertEqual(result["snapshot_created_at"], self.foreign.created_at)
        values = result["values"]
        self.assertEqual(values["price_cny"], Decimal("70"))
        self.assertEqual(values["landed_cost"], Decimal("54.0"))
        self.assertEqual(values["profit"], Decimal("9.0"))
        self.assertEqual(values["bep_price"], Decimal("8.571428571428571428571428571"))
        self.assertEqual(result["display"]["profit"], "9.00")
        self.assertEqual(result["display"]["margin_pct"], "12.86")
        self.assertEqual(result["display"]["bep_price"], "8.57")

    def test_foreign_owner_denied_and_zero_or_missing_values_stay_explicit(self):
        client, csrf = self.verified_client()
        foreign_response = self.post(client, csrf, self.foreign_owner_sku.pk)
        self.assertIn(foreign_response.status_code, {403, 404}, foreign_response.content[:500])

        zero = self.post(client, csrf, self.zero_sku.pk)
        self.assertEqual(zero.status_code, 200)
        values = zero.context["owner_sku_cost_result"]["values"]
        self.assertEqual(values["price_cny"], Decimal("0"))
        self.assertIsNone(values["margin"])
        self.assertEqual(values["landed_cost"], Decimal("0"))
        self.assertIsNone(values["roi"])

        missing = self.post(client, csrf, self.missing_sku.pk)
        self.assertEqual(missing.status_code, 400)
        self.assertContains(missing, "采购价 CNY", status_code=400)
        self.assertIsNone(missing.context["owner_sku_cost_result"])

    def test_preview_applies_owner_entered_rebate_without_changing_duty_and_bounds_break_even(self):
        snapshot = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="9" * 32,
            payload_digest="8" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"),
            export_rebate_basis_cny=Decimal("100"), export_rebate_rate=Decimal("0.15"))
        client, csrf = self.verified_client()
        response = self.post(client, csrf, self.sku.pk, duty="20%", fx="7")
        self.assertEqual(response.status_code, 200, response.content[:400])
        result = response.context["owner_sku_cost_result"]
        self.assertEqual(result["snapshot_created_at"], snapshot.created_at)
        values = result["values"]
        self.assertEqual(values["duty_base"], Decimal("45"))
        self.assertEqual(values["duty_cny"], Decimal("9.00"))
        self.assertEqual(values["landed_cost"], Decimal("54.00"))
        self.assertEqual(values["estimated_export_rebate_cny"], Decimal("15.00"))
        self.assertEqual(values["net_operating_cost"], Decimal("39.00"))
        self.assertEqual(values["profit"], Decimal("24.00"))
        self.assertEqual(values["roi"], Decimal("24") / Decimal("54"))
        self.assertEqual(values["bep_price_cny"], Decimal("39") / Decimal("0.9"))

        OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="7" * 32,
            payload_digest="6" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"),
            export_rebate_basis_cny=Decimal("100"), export_rebate_rate=Decimal("1"))
        full_credit = self.post(client, csrf, self.sku.pk, duty="20%", fx="7")
        self.assertEqual(full_credit.status_code, 200)
        self.assertEqual(full_credit.context["owner_sku_cost_result"]["values"]["bep_price_cny"], Decimal("0"))

    def test_actual_cny_preview_form_accepts_snapshot_and_period_controls_independently(self):
        snapshot = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="5" * 32,
            payload_digest="4" * 64, price=200, price_currency="CNY", cost_cny=100,
            freight_cny=20, commission=Decimal("0.1"), export_rebate_basis_cny=Decimal("40"),
            export_rebate_rate=Decimal("0.15"))
        client, csrf = self.verified_client()
        payload = {
            "csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview", "sku_id": self.sku.pk,
            "cost_entry_id": snapshot.pk, "period_market": "US", "period_month": "2026-04",
            "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
            "duty_rate": "10", "fx_rate": "1",
        }
        response = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                               content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 200, response.content[:500])
        values = response.context["owner_sku_cost_result"]["values"]
        self.assertEqual(values["duty_base"], Decimal("120"))
        self.assertEqual(values["duty_cny"], Decimal("12.0"))
        self.assertEqual(values["landed_cost"], Decimal("132.0"))
        self.assertEqual(values["estimated_export_rebate_cny"], Decimal("6.00"))
        self.assertEqual(values["profit"], Decimal("54.00"))
        self.assertEqual(values["bep_price_cny"], Decimal("140"))
        result_fragment = f"#owner-sku-cost-result-{self.sku.pk}"
        self.assertContains(response, f'action="{reverse("enterprise-workbench-products")}{result_fragment}"')
        self.assertContains(response, f'<summary id="owner-sku-cost-result-{self.sku.pk}" autofocus>单件成本测算</summary>')

        OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="3" * 32,
            payload_digest="2" * 64, price=220, price_currency="CNY", cost_cny=100,
            freight_cny=20, commission=Decimal("0.1"))
        stale = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                            content_type="application/x-www-form-urlencoded")
        self.assertEqual(stale.status_code, 400)
        self.assertContains(stale, "成本快照已更新", status_code=400)
        self.assertContains(stale, 'role="alert" tabindex="-1" autofocus', status_code=400)
        self.assertEqual(stale.content.count(b"autofocus"), 1)

        unexpected = client.post(reverse("enterprise-workbench-products"),
            urlencode({**payload, "unexpected": "value"}),
            content_type="application/x-www-form-urlencoded")
        self.assertEqual(unexpected.status_code, 403)
        duplicate_payload = list(payload.items()) + [("duty_rate", "20")]
        duplicate = client.post(reverse("enterprise-workbench-products"), urlencode(duplicate_payload),
                                content_type="application/x-www-form-urlencoded")
        self.assertEqual(duplicate.status_code, 403)
