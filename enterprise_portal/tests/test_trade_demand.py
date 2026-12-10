import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.middleware.csrf import get_token
from django.test import RequestFactory
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade import advice, client as trade_client, metrics
from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerTradeRun, OwnerTradeSnapshot


class TradePreviewClientTests(EmailVerifiedTestCase):
    def test_fixed_preview_query_and_null_zero_dimensions(self):
        payload = {"count": 2, "data": [
            {"cmdCode": "580632", "reporterCode": 251, "partnerCode": 0, "period": "2025",
             "flowCode": "M", "primaryValue": None, "netWgt": None},
            {"cmdCode": "580632", "reporterCode": 251, "partnerCode": 156, "period": "2025",
             "flowCode": "M", "primaryValue": 0, "netWgt": 0},
        ]}
        with patch.object(trade_client, "_throttle"), patch.object(trade_client, "_get", return_value=payload) as get:
            rows = trade_client.fetch("580632", 2025, (251,))
        self.assertIsNone(rows[0]["primary_value"])
        self.assertEqual(rows[1]["primary_value"], 0)
        url = get.call_args.args[0]
        self.assertTrue(url.startswith("https://comtradeapi.un.org/public/v1/preview/C/A/HS?"))
        self.assertIn("reporterCode=251", url)
        self.assertIn("partnerCode=0,156", url)
        self.assertIn("period=2025", url)
        self.assertIn("cmdCode=580632", url)
        self.assertNotIn("sku", url.lower())
        self.assertNotIn("cost", url.lower())

    def test_partial_coverage_is_not_market_total_or_ranked_advice(self):
        rows = [{"hs6": "580632", "reporter_code": 251, "partner_code": 0, "period": 2025,
                 "primary_value": 900000000, "net_wgt": 10}]
        matrix_rows = metrics.matrix(rows, ["580632"], ["EU"])
        cell = matrix_rows[0]["markets"]["EU"]
        self.assertEqual(cell["reporter_count"], 1)
        self.assertEqual(cell["reporter_expected"], 5)
        self.assertFalse(cell["coverage_complete"])
        sku = {"id": "a" * 32, "sku": "PRIVATE-1", "name": "Private sample", "hs6": "580632"}
        result = advice.build_advice([sku], matrix_rows)[0]
        self.assertEqual(result["kind"], "partial_demand")
        self.assertNotIn("top_market", result)


class TradeDemandOwnerRouteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="trade-owner-a", email="a@example.test")
        cls.other = User.objects.create_user(username="trade-owner-b", email="b@example.test")
        cls.registrar = User.objects.create_user(username="trade-registrar", email="r@example.test")
        cls.owner.groups.add(owner_group)
        cls.other.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="OWNER-ONLY-580632", name="Synthetic ribbon")
        cls.other_sku = OwnerSku.objects.create(owner=cls.other, sku="OTHER-580632", name="Other owner's item")
        OwnerSkuCostEntry.objects.create(sku=cls.sku, request_key="a" * 32, payload_digest="b" * 64,
            hs_code="5806.32", price=Decimal("18.5"), price_currency="USD", cost_cny=Decimal("12"))
        OwnerSkuCostEntry.objects.create(sku=cls.other_sku, request_key="c" * 32, payload_digest="d" * 64,
            hs_code="5806.32", price=Decimal("99"), price_currency="USD", cost_cny=Decimal("88"))

    def verified(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        response = client.get(reverse("enterprise-workbench-products"))
        if response.status_code == 200:
            token = client.cookies["csrftoken"].value
        else:
            request = RequestFactory().get("/")
            token = get_token(request)
            client.cookies["csrftoken"] = token
        return client, token

    def test_fake_refresh_is_owner_scoped_persistent_and_partial(self):
        client, csrf = self.verified(self.owner)
        state_url = reverse("enterprise-workbench-products-trade-state")
        before = client.get(state_url)
        self.assertEqual(before.status_code, 200, before.content[:500])
        self.assertEqual(before.json()["snapshot_count"], 0)
        sync_url = reverse("enterprise-workbench-products-trade-sync")
        body = {"sku_ids": [self.sku.pk], "markets": ["EU"], "lookback_years": 1}
        fixture = [{"hs6": "580632", "reporter_code": 251, "reporter_name": "法国", "partner_code": 0,
                    "partner_name": "世界", "flow": "M", "period": 2025, "primary_value": 1234567.0,
                    "net_wgt": 1000.0, "qty": None, "qty_unit": "", "source": "UN Comtrade"}]
        with patch("enterprise_portal.trade.client.fetch", return_value=fixture) as fetch:
            response = client.post(sync_url, data=json.dumps(body), content_type="application/json",
                                   HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200, response.content[:500])
        fetch.assert_called_once_with("580632", 2025, (251, 276, 380, 528, 724))
        result = response.json()
        self.assertTrue(result["done"])
        self.assertEqual(result["observations"], 1)
        snapshot = OwnerTradeSnapshot.objects.get(owner=self.owner)
        self.assertEqual(snapshot.primary_value, Decimal("1234567.00"))
        self.assertEqual(OwnerTradeSnapshot.objects.filter(owner=self.other).count(), 0)
        cell = result["state"]["hs6"][0]["markets"]["EU"]
        self.assertFalse(cell["coverage_complete"])
        self.assertEqual(cell["reporter_count"], 1)
        self.assertEqual(result["state"]["advice"][0]["kind"], "partial_demand")

        reopened, _ = self.verified(self.owner)
        persisted = reopened.get(state_url).json()
        self.assertEqual(persisted["snapshot_count"], 1)
        self.assertEqual(persisted["hs6"][0]["markets"]["EU"]["import_value"], 1234567.0)
        self.assertEqual(persisted["skus"][0]["sku"], "OWNER-ONLY-580632")
        other_client, _ = self.verified(self.other)
        other_state = other_client.get(state_url).json()
        self.assertEqual(other_state["snapshot_count"], 0)
        self.assertEqual(len(other_state["hs6"]), 1)
        self.assertFalse(other_state["hs6"][0]["has_data"])
        self.assertEqual(other_state["skus"][0]["sku"], "OTHER-580632")

        denied, denied_csrf = self.verified(self.other)
        cross_owner = denied.post(sync_url, data=json.dumps({**body, "sku_ids": [self.sku.pk]}),
                                  content_type="application/json", HTTP_X_CSRFTOKEN=denied_csrf)
        self.assertEqual(cross_owner.status_code, 400)
        registrar, registrar_csrf = self.verified(self.registrar)
        denied_read = registrar.get(state_url)
        denied_write = registrar.post(sync_url, data=json.dumps(body), content_type="application/json",
                                     HTTP_X_CSRFTOKEN=registrar_csrf)
        self.assertEqual(denied_read.status_code, 403)
        self.assertEqual(denied_write.status_code, 403)

    def test_provider_missing_value_and_explicit_zero_survive_route_storage(self):
        client, csrf = self.verified(self.owner)
        body = {"sku_ids": [self.sku.pk], "markets": ["EU"], "lookback_years": 1}
        fixture = [
            {"hs6": "580632", "reporter_code": 251, "reporter_name": "法国", "partner_code": 0,
             "partner_name": "世界", "flow": "M", "period": 2025, "primary_value": None,
             "net_wgt": None, "qty": None, "qty_unit": "", "source": "UN Comtrade"},
            {"hs6": "580632", "reporter_code": 251, "reporter_name": "法国", "partner_code": 156,
             "partner_name": "中国", "flow": "M", "period": 2025, "primary_value": 0,
             "net_wgt": 0, "qty": None, "qty_unit": "", "source": "UN Comtrade"},
        ]
        with patch("enterprise_portal.trade.client.fetch", return_value=fixture):
            response = client.post(reverse("enterprise-workbench-products-trade-sync"), data=json.dumps(body),
                content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200, response.content[:500])
        saved = list(OwnerTradeSnapshot.objects.filter(owner=self.owner).order_by("partner_code"))
        self.assertEqual([row.primary_value for row in saved], [None, Decimal("0.00")])
        cell = response.json()["state"]["hs6"][0]["markets"]["EU"]
        self.assertIsNone(cell["import_value"])
        self.assertEqual(cell["reporter_count"], 1)
        self.assertEqual(response.json()["state"]["advice"][0]["kind"], "demand_unknown")
