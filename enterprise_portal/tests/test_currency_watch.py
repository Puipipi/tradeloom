from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.deadlines import today
from enterprise_portal.models import CurrencyWatch
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import OwnerSkuMarketRate


class WatchTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("rates-owner", email="rates@example.test")
        self.client.force_login(self.owner)
        self.home = reverse("enterprise-workbench-overview")
        self.url = reverse("enterprise-deadlines") + "?watch=1"
        self.data = {"market": "JP", "revision": "0", "target": "4.15", "direction": "above"}
        self.quote = OwnerSkuMarketRate.objects.create(owner=self.owner, market="JP", observed=today(),
                                                      source="模拟参考", rate=Decimal("0.041500"))

    def test_jpy_basis_matches_tile_and_saves_only_a_threshold(self):
        self.assertContains(self.client.get(reverse("enterprise-deadlines")), "汇率提醒")
        self.assertContains(self.client.get(self.url), "100 JPY")
        self.assertNotContains(self.client.get(self.home), "参考汇率已到提示线")
        self.assertEqual(self.client.post(self.url, self.data).status_code, 302)
        result = self.client.get(self.home)
        self.assertContains(result, "参考汇率已到提示线")
        self.assertContains(result, "100 JPY 兑 4.15 元")
        self.assertNotContains(result, "1 USD 兑")
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.rate, Decimal("0.041500"))
        self.assertEqual(self.client.post(self.url, self.data).status_code, 409)
        off = dict(self.data, direction="off", target="", revision="1")
        self.assertEqual(self.client.post(self.url, off).status_code, 302)
        self.assertNotContains(self.client.get(self.home), "参考汇率已到提示线")
        self.assertEqual(self.client.post(self.url, self.data).status_code, 409)

    def test_missing_older_manual_or_duty_rates_do_not_trigger(self):
        self.client.post(self.url, self.data)
        for change in [dict(observed=today()-timedelta(days=1)), dict(observed=today()+timedelta(days=1)),
                       dict(observed=today(), source="手工录入"), dict(source="模拟", hs_code="580632")]:
            OwnerSkuMarketRate.objects.filter(pk=self.quote.pk).update(**change)
            self.assertNotContains(self.client.get(self.home), "参考汇率已到提示线")

    def test_updates_and_other_accounts(self):
        self.client.post(self.url, dict(self.data, market="US", target="7", direction="below"))
        quote = OwnerSkuMarketRate.objects.create(owner=self.owner, market="US", observed=today(),
                                                 source="模拟", rate=Decimal("7.1"))
        self.assertNotContains(self.client.get(self.home), "参考汇率已到提示线")
        quote.rate = Decimal("6.9")
        quote.save()
        self.assertContains(self.client.get(self.home), "1 USD 兑 6.9 元")
        peer = User.objects.create_superuser("peer-watch", email="other@example.test")
        self.client.force_login(peer)
        self.assertNotContains(self.client.get(self.home), "参考汇率已到提示线")
        self.assertNotContains(self.client.get(self.url), "模拟")
        self.client.force_login(User.objects.create_user("operator", email="operator@example.test"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(CurrencyWatch.objects.count(), 1)

    def test_malformed_settings_never_create_watches(self):
        for edits in [dict(target=""), dict(target="-1"), dict(direction="unknown"), dict(target="1.0000001")]:
            self.assertEqual(self.client.post(self.url, dict(self.data, **edits)).status_code, 200)
        for edits in [dict(market="CN"), dict(market=["EU","JP"]), dict(action="save")]:
            self.assertEqual(self.client.post(self.url, dict(self.data, **edits)).status_code, 400)
        self.assertFalse(CurrencyWatch.objects.exists())
