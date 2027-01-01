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

    def test_observations_do_not_coerce_boolean_measures_or_fractional_dimensions(self):
        base = dict(cmdCode="580632", reporterCode=842, partnerCode=0, period="2025",
                    flowCode="M", primaryValue=0)
        with patch.object(trade_client, "_throttle"), patch.object(trade_client, "_get") as get:
            for count, changes in (
                (1, {"primaryValue": False}), (1, {"primaryValue": True}),
                (1, {"qty": False}), (1, {"netWgt": True}),
                (1, {"reporterCode": 842.5}), (1, {"partnerCode": 0.5}),
                (1, {"reporterCode": float("inf")}), (True, {}), (1.5, {}),
            ):
                with self.subTest(count=count, changes=changes):
                    get.return_value = {"count": count, "data": [base | changes]}
                    with self.assertRaises(trade_client.TradeError) as invalid:
                        trade_client.fetch("580632", 2025, (842,))
                    self.assertEqual(invalid.exception.code, "trade_invalid_response")
            get.return_value = {"count": "1", "data": [base | {"reporterCode": 842.0, "partnerCode": "0"}]}
            self.assertEqual(trade_client.fetch("580632", 2025, (842,))[0]["primary_value"], 0)

    def test_growth_needs_consecutive_years_and_shares_need_compatible_totals(self):
        def row(year, amount, reporter=842, partner=0):
            return dict(period=year, reporter_code=reporter, partner_code=partner, primary_value=amount)

        for previous in ([], [row(2023, 10)], [row(2024, 0)], [row(2024, None), row(2023, 10)]):
            result = metrics.market_metrics(previous + [row(2025, 12)], "US")
            self.assertIsNone(result["growth"])
        good = metrics.market_metrics([row(2024, 10), row(2025, 12), row(2025, 3, partner=156)], "US")
        self.assertEqual((good["growth"], good["cn_share"]), (.2, .25))
        bad = metrics.market_metrics([row(2025, 12), row(2025, 13, partner=156)], "US")
        self.assertIsNone(bad["cn_share"])
        eu = trade_client.MARKET_REPORTERS["EU"]
        world = [row(2025, 0 if n == 0 else None, code) for n, code in enumerate(eu)]
        china = [row(2025, 1, code, 156) for code in eu]
        for value in (0, 10):
            world[0]["primary_value"] = value
            item = metrics.market_metrics(world + china, "EU")
            self.assertEqual((item["reporter_count"], item["valued_count"], item["china_valued_count"]), (5, 1, 5))
            self.assertIsNone(item["cn_share"])
            self.assertEqual(item["level"], "unknown")

    def test_demand_advice_only_ranks_comparable_markets_in_the_same_year(self):
        sku = dict(id="abc", sku="A", hs6="580632")
        def result(*values):
            rows = [dict(hs6="580632", reporter_code=country, partner_code=0,
                         period=year, primary_value=value) for country, year, value in values]
            return advice.build_advice([sku], metrics.matrix(rows, ["580632"]))[0]

        us = (842, 2025, 20)
        gb = (826, 2024, 500)
        partial = (251, 2025, 900)
        for sample in ([us], [us, gb, partial], [(842, 2025, 0), (392, 2025, 0)]):
            record = result(*sample)
            self.assertNotIn("top_market", record)
            self.assertNotIn("最高", record["text"])
        tie = result(us, (392, 2025, 20))
        self.assertNotIn("top_market", tie)
        self.assertIn("并列最高", tie["text"])
        ranked = result(us, (392, 2025, 10), gb, partial)
        self.assertEqual(ranked["top_market"], "US")
        self.assertEqual(ranked["older_markets"], ["GB"])
        self.assertEqual(ranked["partial_markets"], ["EU"])
        self.assertIn("英国 2024 年", ranked["text"])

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

    def test_hs6_single_code_formats_and_ambiguous_groups(self):
        for raw in ("580632", "5806321234567", "580632" + "0" * 34, "HS: 5806.32", "HS580632", "HS-580632", "HS6: 580632",
                    "hs code 58063210", "HS 编码：５８０６．３２", "５８０６－３２－１０",
                    "58 06 32 10 00 00", "5806 32 10", "5806  32", "5806 32", "5806.32.0000", "580632 10 00"):
            with self.subTest(raw=raw):
                self.assertEqual(trade_client.normalize_hs6(raw), "580632")
        self.assertEqual(trade_client.normalize_hs6("0101.21"), "010121")
        for raw in ("580632 / 123456", "ITEM-99-580632", "5806X32", "5806.32 1234.56",
                    "580632 123456", "580632 58 06 31", "5806.32 58.06.31", "580632-123456", "580632.123456", "580632\n123456",
                    "580632\t123456", "HS 580632;HS 123456", "580632 2027年", "58.06.32 / 58.06.31",
                    "2026 580632", "99 580632", "5806..32", "5806.32-1234-56", "5806", ""):
            with self.subTest(raw=raw):
                self.assertIsNone(trade_client.normalize_hs6(raw))

    def test_ambiguous_hs_selection_cannot_send_synthetic_code_or_change_history(self):
        client, csrf = self.verified(self.owner)
        ids = []
        for i, raw in enumerate(("580632 123456", "ITEM-99-580632", "5806", "")):
            sku = OwnerSku.objects.create(owner=self.owner, sku=f"SYN-{i}")
            OwnerSkuCostEntry.objects.create(sku=sku, request_key=str(i) * 32,
                                             payload_digest="4" * 64, hs_code=raw)
            ids.append(sku.pk)
        url = reverse("enterprise-workbench-products-trade-sync")
        body = {"sku_ids": ids, "markets": ["US"], "lookback_years": 1}
        with patch.object(trade_client, "fetch", return_value=[]) as fetch:
            response = client.post(url, data=json.dumps(body), content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error_code"], "no_valid_hs6")
            fetch.assert_not_called()
            self.assertFalse(OwnerTradeRun.objects.exists())
            body["sku_ids"] = ids + [self.sku.pk]
            response = client.post(url, data=json.dumps(body), content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[0], "580632")
            invalid = response.json()["state"]["invalid"]
            self.assertEqual({row["id"]: row["reason"] for row in invalid},
                             dict(zip(ids, ("hs6_invalid", "hs6_invalid", "hs6_too_short", "hs6_missing"))))
            state = client.get(reverse("enterprise-workbench-products-trade-state")).json()
            self.assertEqual(state["invalid"], invalid)
            self.assertEqual(OwnerTradeRun.objects.get().hs6_list, ["580632"])
            self.assertEqual(OwnerSkuCostEntry.objects.get(sku_id=ids[0]).hs_code, "580632 123456")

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

    def test_continuation_requires_the_current_hs6_set(self):
        client, csrf = self.verified(self.owner)
        url = reverse("enterprise-workbench-products-trade-sync")
        body = {"sku_ids": [self.sku.pk], "markets": ["US"], "lookback_years": 3}

        def submit():
            return client.post(url, data=json.dumps(body), content_type="application/json", HTTP_X_CSRFTOKEN=csrf)

        with patch.object(trade_client, "fetch", return_value=[]) as fetch:
            first = submit().json()
            body.update(run_id=first["run_id"], cursor=first["cursor"])
            OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="e" * 32, payload_digest="f" * 64,
                                             hs_code="58063210")
            second = submit().json()
            self.assertEqual(second["cursor"], 2)
            body.update(cursor=second["cursor"])
            OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="1" * 32, payload_digest="2" * 64,
                                             hs_code="123456")
            stale = submit()
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(stale.json()["error_code"], "stale_run")
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(OwnerTradeRun.objects.get(pk=first["run_id"]).cursor, 2)
            self.assertFalse(OwnerTradeSnapshot.objects.exists())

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
