from decimal import Decimal
import re
from urllib.parse import urlencode
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry
from workbench.sku.fx_reference import FxReferenceError, fetch_reference_rate


class _Response:
    def __init__(self, body, url):
        self.body, self.url = body, url

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def geturl(self):
        return self.url

    def read(self, length):
        return self.body[:length]


class FxReferenceServiceTests(SimpleTestCase):
    def test_fixed_https_endpoint_and_bounded_validated_quote(self):
        expected_url = "https://api.frankfurter.dev/v2/rate/usd/cny"
        response = _Response(b'{"date":"2026-12-10","base":"USD","quote":"CNY","rate":7.123456789}', expected_url)
        opener = type("Opener", (), {"open": lambda _self, request, timeout: self._opened(request, timeout, response)})()
        with patch("workbench.sku.fx_reference.build_opener", return_value=opener):
            quote = fetch_reference_rate("USD", "CNY")
        self.assertEqual(quote["rate"], Decimal("7.123457"))
        self.assertEqual(quote["date"], "2026-12-10")
        self.assertEqual(quote["source"], "Frankfurter（参考汇率）")

    def _opened(self, request, timeout, response):
        self.assertEqual(request.full_url, "https://api.frankfurter.dev/v2/rate/usd/cny")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(timeout, 5)
        self.assertEqual(request.header_items(), [("Accept", "application/json")])
        return response

    def test_future_quote_retries_once_for_local_day_with_same_pair_and_checks(self):
        from datetime import date, timedelta
        from unittest.mock import Mock
        today = date.today()
        tomorrow = today + timedelta(days=1)
        base = "https://api.frankfurter.dev/v2/rate/jpy/cny"
        dated = base + "?date=" + today.isoformat()

        def response(day, url, currency="JPY"):
            return _Response(
                ('{"date":"%s","base":"%s","quote":"CNY","rate":0.041494}' % (day, currency)).encode(), url)

        for second in (response(today, dated), response(tomorrow, dated), response(today, dated, "USD"),
                       response(today, base)):
            opener = Mock()
            opener.open.side_effect = [response(tomorrow, base), second]
            with patch("workbench.sku.fx_reference.build_opener", return_value=opener):
                if second.body == response(today, dated).body and second.url == dated:
                    result = fetch_reference_rate("JPY", "CNY")
                    self.assertEqual(result["date"], today.isoformat())
                else:
                    with self.assertRaises(FxReferenceError):
                        fetch_reference_rate("JPY", "CNY")
            self.assertEqual([call.args[0].full_url for call in opener.open.call_args_list], [base, dated])

    def test_rejects_redirect_mismatch_invalid_dates_rates_and_extreme_exponents(self):
        cases = [
            (b'{"date":"2026-12-10","base":"EUR","quote":"CNY","rate":7}',
             "https://api.frankfurter.dev/v2/rate/usd/cny"),
            (b'{"date":"9999-12-31","base":"USD","quote":"CNY","rate":7}',
             "https://api.frankfurter.dev/v2/rate/usd/cny"),
            (b'{"date":"2026-12-10","base":"USD","quote":"CNY","rate":1e100000}',
             "https://api.frankfurter.dev/v2/rate/usd/cny"),
            (b'{"date":"2026-12-10","base":"USD","quote":"CNY","rate":0}',
             "https://api.frankfurter.dev/v2/rate/usd/cny"),
            (b'{"date":"2026-12-10","base":"USD","quote":"CNY","rate":7}',
             "https://elsewhere.invalid/rate"),
        ]
        for body, final_url in cases:
            with self.subTest(body=body):
                response = _Response(body, final_url)
                opener = type("Opener", (), {"open": lambda _self, *_args, **_kwargs: response})()
                with patch("workbench.sku.fx_reference.build_opener", return_value=opener):
                    with self.assertRaises(FxReferenceError):
                        fetch_reference_rate("USD", "CNY")

    def test_rejects_unfiltered_currency_codes_before_open(self):
        with patch("workbench.sku.fx_reference.build_opener") as build:
            for currency in ("usd", "US1", "USD/CNY", "USD\n"):
                with self.subTest(currency=currency), self.assertRaises(FxReferenceError):
                    fetch_reference_rate(currency, "CNY")
            build.assert_not_called()


class OwnerSkuFxReferenceRouteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        permission = Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*permission)
        registrar_group.permissions.add(*permission)
        cls.owner = User.objects.create_user(username="fx-owner", email="fx-owner@example.test")
        cls.other = User.objects.create_user(username="fx-other", email="fx-other@example.test")
        cls.registrar = User.objects.create_user(username="fx-registrar", email="fx-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="FX-OWNER-ONLY")
        cls.snapshot = OwnerSkuCostEntry.objects.create(sku=cls.sku, request_key="a" * 32,
            payload_digest="b" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))
        cls.foreign_sku = OwnerSku.objects.create(owner=cls.other, sku="FX-PRIVATE-OTHER")
        OwnerSkuCostEntry.objects.create(sku=cls.foreign_sku, request_key="c" * 32,
            payload_digest="d" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))

    def verified_client(self, user=None):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user or self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200)
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        return client, token

    @staticmethod
    def submit(client, url, token, fields):
        return client.post(url, urlencode({"csrfmiddlewaretoken": token, **fields}),
                           content_type="application/x-www-form-urlencoded")

    @staticmethod
    def quote(base, quote):
        return {"base": base, "quote": quote, "rate": Decimal("7.123457"),
                "date": "2026-12-10", "source": "Frankfurter（参考汇率）"}

    def fetch(self, client, token, sku, *, duty="", fx="", period_market=None, period_month=None):
        fields = {
            "owner_sku_action": "unit_cost_preview", "owner_sku_fx_action": "fetch_reference",
            "sku_id": sku, "duty_rate": duty, "fx_rate": fx,
            "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
        }
        if period_market is not None and period_month is not None:
            fields.update({"period_market": period_market, "period_month": period_month})
        return self.submit(client, reverse("enterprise-workbench-products-fx-reference"), token, fields)

    def test_click_fetch_is_verified_owner_scoped_csrf_protected_and_does_not_write_history(self):
        client, token = self.verified_client()
        route = reverse("enterprise-workbench-products-fx-reference")
        before = OwnerSkuCostEntry.objects.filter(sku=self.sku).count()
        with patch("enterprise_portal.business.fetch_reference_rate", side_effect=self.quote) as fetch:
            response = self.fetch(client, token, self.sku.pk, duty="12.5%", fx="7.01",
                                  period_market="US", period_month="2026-11")
        self.assertEqual(response.status_code, 200, response.content[:400])
        fetch.assert_called_once_with("USD", "CNY")
        self.assertEqual(response.context["owner_sku_cost_duty"], "12.5%")
        self.assertEqual(response.context["owner_sku_cost_fx"], "7.01")
        self.assertEqual(response.context["owner_sku_period"]["market"], "US")
        self.assertEqual(response.context["owner_sku_period"]["month"], "2026-11")
        self.assertContains(response, '<details aria-label="单件成本测算" class="unit-cost-preview" open>')
        self.assertContains(response, "7.123457")
        self.assertContains(response, "Frankfurter")
        self.assertContains(response, "明确使用此参考汇率测算")
        self.assertEqual(OwnerSkuCostEntry.objects.filter(sku=self.sku).count(), before)

        denied = self.fetch(client, token, self.foreign_sku.pk)
        self.assertIn(denied.status_code, {403, 404})
        self.assertEqual(fetch.call_count, 1)
        bad_csrf = client.post(route, {"sku_id": self.sku.pk}, content_type="application/x-www-form-urlencoded")
        self.assertEqual(bad_csrf.status_code, 403)
        self.assertEqual(fetch.call_count, 1)

    def test_manual_rate_stays_unchanged_and_reference_requires_a_second_explicit_click(self):
        client, token = self.verified_client()
        with patch("enterprise_portal.business.fetch_reference_rate", side_effect=self.quote):
            fetched = self.fetch(client, token, self.sku.pk, duty="8.5", fx="6.99")
        self.assertEqual(fetched.status_code, 200)
        form = fetched.context["owner_sku_fx_reference"]
        self.assertEqual(form["rate"], Decimal("7.123457"))
        self.assertContains(fetched, 'name="fx_rate" value="6.99"')
        self.assertEqual(fetched.context["owner_sku_cost_duty"], "8.5")
        with patch("enterprise_portal.business.fetch_reference_rate", side_effect=FxReferenceError("服务不可用")):
            failed_fetch = self.fetch(client, token, self.sku.pk, duty="8.5", fx="6.99")
        self.assertEqual(failed_fetch.status_code, 400)
        self.assertEqual(failed_fetch.context["owner_sku_cost_duty"], "8.5")
        self.assertEqual(failed_fetch.context["owner_sku_cost_fx"], "6.99")

        product_route = reverse("enterprise-workbench-products")
        manual = self.submit(client, product_route, token, {
            "owner_sku_action": "unit_cost_preview", "sku_id": self.sku.pk,
            "duty_rate": "10", "fx_rate": "7", "owner_sku_q": "FX-OWNER-ONLY",
            "owner_sku_active": "all", "owner_sku_page": "1",
        })
        self.assertEqual(manual.status_code, 200, manual.content[:400])
        self.assertEqual(manual.context["owner_sku_cost_result"]["values"]["price_cny"], Decimal("70"))
        self.assertNotIn("fx_reference_date", manual.context["owner_sku_cost_result"])

        use = self.submit(client, product_route, token, {
            "owner_sku_action": "unit_cost_preview_reference", "sku_id": self.sku.pk,
            "duty_rate": "10", "fx_reference_token": form["token"],
            "fx_rate": "6.99",
            "owner_sku_q": "FX-OWNER-ONLY", "owner_sku_active": "all", "owner_sku_page": "1",
        })
        self.assertEqual(use.status_code, 200, use.content[:400])
        result = use.context["owner_sku_cost_result"]
        self.assertEqual(result["values"]["price_cny"], Decimal("71.234570"))
        self.assertEqual(result["fx_reference_rate"], Decimal("7.123457"))
        self.assertEqual(result["fx_reference_date"], "2026-12-10")
        self.assertEqual(result["fx_reference_source"], "Frankfurter（参考汇率）")
        self.assertEqual(use.context["owner_sku_cost_fx"], "6.99")
        self.assertContains(use, "本次测算明确使用参考汇率 7.123457")
        self.assertContains(use, "本次测算明确使用参考汇率")
        self.assertEqual(OwnerSkuCostEntry.objects.filter(sku=self.sku).count(), 1)

    def test_stale_reference_cannot_be_applied_after_latest_cost_snapshot_changes(self):
        client, token = self.verified_client()
        with patch("enterprise_portal.business.fetch_reference_rate", side_effect=self.quote):
            fetched = self.fetch(client, token, self.sku.pk)
        token_value = fetched.context["owner_sku_fx_reference"]["token"]
        OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="e" * 32, payload_digest="f" * 64,
            price=11, price_currency="USD", cost_cny=40, freight_cny=5, commission=Decimal("0.1"))
        response = self.submit(client, reverse("enterprise-workbench-products"), token, {
            "owner_sku_action": "unit_cost_preview_reference", "sku_id": self.sku.pk,
            "duty_rate": "10", "fx_reference_token": token_value, "fx_rate": "",
            "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
        })
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "不匹配", status_code=400)

    def test_unverified_role_and_extra_fields_are_rejected_without_provider_call(self):
        route = reverse("enterprise-workbench-products-fx-reference")
        client = EmailVerifiedClient()
        client.force_login(self.registrar)
        with patch("enterprise_portal.business.fetch_reference_rate") as fetch:
            denied = self.fetch(client, "", self.sku.pk)
            self.assertEqual(denied.status_code, 403)
            owner, owner_token = self.verified_client()
            malformed = self.submit(owner, route, owner_token, {
                "owner_sku_action": "unit_cost_preview", "owner_sku_fx_action": "fetch_reference",
                "sku_id": self.sku.pk, "duty_rate": "", "fx_rate": "", "currency": "EUR",
            })
            self.assertEqual(malformed.status_code, 403)
            fetch.assert_not_called()
