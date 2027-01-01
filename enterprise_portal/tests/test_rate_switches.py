from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPResponse
from io import BytesIO
from types import SimpleNamespace
from urllib.error import URLError
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.owner_sku_rates import market_dashboard
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_owner_sku_catalog as catalog
from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuMarketRate
from workbench.sku.fx_reference import FxReferenceError


class RateSwitchTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(catalog.OwnerSkuCatalogRouteTests.setUpTestData.__func__)
    verified_client = catalog.OwnerSkuCatalogRouteTests.verified_client
    post_form = staticmethod(catalog.OwnerSkuCatalogRouteTests.post_form)

    def setUp(self):
        super().setUp()
        self.route = reverse("enterprise-workbench-products")
        self.jp = OwnerSku.objects.create(owner=self.owner, sku="TEST-JP")
        self.us = OwnerSku.objects.create(owner=self.owner, sku="TEST-US")
        for sku, price, currency in ((self.jp, 1000, "JPY"), (self.us, 10, "USD")):
            OwnerSkuCostEntry.objects.create(sku=sku, hs_code="5806.32", price=price, price_currency=currency,
                                             cost_cny=20, freight_cny=1, units=2, commission=0,
                                             request_key=uuid4().hex, payload_digest="a" * 64)
        self.client, self.csrf = self.verified_client(self.owner)
        self.base = dict(policy_revision=self.client.get(self.route).context["enterprise_policy_revision"],
                         period_month="2026-12", visible=f"{self.jp.pk},{self.us.pk}")

    def submit(self, market, action="ledger_market", **fields):
        return self.post_form(self.client, self.route, self.csrf,
                              dict(self.base, period_market=market, owner_sku_action=action, **fields))

    def change(self, market, kind, value, revision="new", code=""):
        return self.submit(market, "ledger_rate", kind=kind, hs_code=code, rate=value, rate_revision=revision)

    def revision(self, market):
        return market_dashboard(self.owner, market, "2026-12")["fx_revision"]

    def test_rate_switch_scale_missing_and_zero_duty_remain_market_specific(self):
        self.assertEqual(self.change("JP", "fx100", "4.1494").json()["results"], {})
        self.assertEqual(self.change("US", "duty", "0%", code="580632").json()["results"], {})
        us = self.change("US", "fx", "7.000003").json()
        self.assertEqual(set(us["results"]), {self.us.pk})
        self.assertIn('value="7.000003"', us["html"])
        self.assertEqual(self.submit("JP").json()["results"], {})
        jp = self.change("JP", "duty", "0%", code="5806.32").json()
        self.assertEqual(set(jp["results"]), {self.jp.pk})
        self.assertEqual(jp["results"][self.jp.pk]["profit"], "20.49")
        for key, ref in (("US", us), ("JP", jp), ("US", us), ("JP", jp)):
            self.assertEqual(self.submit(key).json()["results"], ref["results"])
        legacy = self.change("JP", "fx", "0.041494", revision=self.revision("JP")).json()
        self.assertIn('value="4.1494"', legacy["html"])
        self.assertEqual(legacy["results"], jp["results"])
        self.assertEqual(self.jp.cost_entries.get().price, 1000)
        self.assertEqual(self.jp.cost_entries.get().price_currency, "JPY")

    def test_small_positive_fx_never_displays_as_zero(self):
        self.assertEqual(self.change("US", "fx", "0").status_code, 400)
        for value, displayed in (("0.000001", "0.000001"), ("0.000050", "0.000050"), ("7.000003", "7.0000")):
            response = self.change("US", "fx", value, revision=self.revision("US")).json()
            tile = response["html"].split('data-testid="sku-market-US"', 1)[1].split("</button>", 1)[0]
            self.assertIn(f"<strong>{displayed}</strong>", tile)
            self.assertIn(f'value="{value}"', response["html"])
            self.assertEqual(self.owner.sku_market_rates.get(market="US", hs_code="").rate, Decimal(value))

    def test_rate_switch_stale_revision_and_wrong_market_are_rejected(self):
        self.assertEqual(self.change("JP", "fx100", "4.5").status_code, 200)
        old = self.revision("JP")
        self.assertEqual(self.change("JP", "fx100", "4.5678", old).status_code, 200)
        self.assertEqual(self.change("JP", "fx100", "4.1111", old).status_code, 400)
        self.assertEqual(self.change("US", "fx", "7", self.revision("JP")).status_code, 400)
        self.assertEqual(self.change("US", "fx100", "4.5").status_code, 400)
        stored = OwnerSkuMarketRate.objects.get(owner=self.owner, market="JP")
        self.assertEqual(stored.rate, Decimal("0.045678"))
        self.assertFalse(self.other_owner.sku_market_rates.exists())
        self.assertFalse(self.owner.sku_market_rates.filter(market="US").exists())

    def test_rate_switch_refresh_respects_manual_and_newer_observations(self):
        today = timezone.localdate()
        self.change("JP", "fx100", "4.1111")
        self.owner.sku_market_rates.create(market="US", observed=today, rate="7.2", source="synthetic")
        self.owner.sku_market_rates.create(market="EU", observed=today-timedelta(days=4), rate="8", source="synthetic")
        seen = set()

        def fetch(base, quote):
            self.assertEqual(quote, "CNY")
            self.assertNotIn(base, ("JPY", "CNY"))
            seen.add(base)
            if base not in ("EUR", "USD"):
                raise FxReferenceError("fixture unavailable")
            return {"date": str(today-timedelta(days=1)), "source": "fixture", "rate": Decimal("6.5")}

        with patch("enterprise_portal.owner_sku_rates.fetch_reference_rate", side_effect=fetch):
            response = self.submit("JP", "ledger_fx").json()
        self.assertEqual(seen, {"USD", "EUR", "GBP", "HKD", "AUD"})
        self.assertIn("保留手工汇率 JPY", response["note"])
        self.assertEqual(dict(self.owner.sku_market_rates.values_list("market", "rate")),
                         {"JP": Decimal("0.041111"), "US": Decimal("7.2"), "EU": Decimal("6.5")})

    def test_interrupted_pair_keeps_last_observation_and_refreshes_other_markets(self):
        old = date(2024, 3, 1)
        self.owner.sku_market_rates.create(market="US", observed=old, rate="7.2", source="fixture")
        for market in ("US", "JP"):
            self.change(market, "duty", "0%", code="580632")

        def open_pair(request, timeout):
            if request.full_url.endswith("/usd/cny"):
                wire = b'Transfer-Encoding: chunked\r\n\r\n20\r\n{"date":'
            elif request.full_url.endswith("/jpy/cny"):
                wire = b'\r\n{"date":"2024-03-04","base":"JPY","quote":"CNY","rate":0.0414936}'
            else:
                raise URLError("offline")
            response = HTTPResponse(SimpleNamespace(makefile=lambda *_: BytesIO(b"HTTP/1.1 200 OK\r\n" + wire)))
            response.begin()
            response.url = request.full_url
            return response

        with patch("workbench.sku.fx_reference.build_opener", return_value=SimpleNamespace(open=open_pair)):
            response = self.submit("JP", "ledger_fx")
        self.assertEqual(response.status_code, 200)
        jp = response.json()
        self.assertIn("未取得 USD", jp["note"])
        self.assertIn('value="4.1494"', jp["html"])
        self.assertIn("2024-03-04", jp["html"])
        self.assertEqual(jp["results"][self.jp.pk]["profit"], "20.49")
        saved = self.owner.sku_market_rates.filter(hs_code="").values_list("market", "rate", "observed")
        self.assertCountEqual(saved, [("US", Decimal("7.2"), old), ("JP", Decimal("0.041494"), date(2024, 3, 4))])
        us = self.submit("US").json()["results"]
        self.assertEqual(set(us), {self.us.pk})
        self.assertEqual(us[self.us.pk]["profit"], "51.00")
        self.assertEqual(self.submit("JP").json()["results"], jp["results"])

    def test_rate_switch_manual_edit_between_fetch_and_save_wins(self):
        today = timezone.localdate()
        self.owner.sku_market_rates.create(market="JP", observed=today, rate="0.04", source="fixture")
        manual = {"rate": Decimal("0.043210"), "source": "手工录入", "observed": today}

        def fetch_all(read, markets):
            self.owner.sku_market_rates.update_or_create(market="JP", hs_code="", defaults=manual)
            return [dict(date=str(today), source="fixture", rate=Decimal("0.0412")) if key == "JP" else None
                    for key in markets]

        with patch("enterprise_portal.owner_sku_rates.ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map.side_effect = fetch_all
            result = self.submit("JP", "ledger_fx").json()
        self.assertIn("已有更新，保留 JPY", result["note"])
        self.assertIn('value="4.3210"', result["html"])
        self.assertEqual(self.owner.sku_market_rates.get(market="JP").source, "手工录入")
