"""Synthetic, owner-only receipt comparisons through the existing payment page."""
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import QuoteWorkingCopy, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures
from .test_trade_handoff import day


class ReceiptRateTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="FX", customer="模拟",
                                               currency="USD", due=day(10))
        self.url = reverse("enterprise-trade-shipping") + f"?order={self.order.pk}&tab=payment"
        self.fields = dict(action="compare_net", csrfmiddlewaretoken=self.csrf, principal="10000", target="69600",
                           rate_a="7.000001", pct_a="0", fixed_a="400", rate_b="6.98", pct_b="0.5", fixed_b="0")
        self.a = dict(fx_source_a="模拟甲<手填>", fx_quoted_a=day(-1), fx_from_a=day(), fx_until_a=day())
        self.b = dict(fx_source_b="模拟乙", fx_quoted_b=day(-2), fx_from_b=day(-2), fx_until_b=day(2))

    def compare(self, **changes):
        return self.client.post(self.url, {**self.fields, **changes})

    def test_minimum_rate_agrees_with_the_net_credited_to_cents(self):
        for target, rate, previous in (("700", "6.999950", "6.999949"),
                                       ("700.001", "7.000050", "7.000049")):
            with self.subTest(target=target):
                response = self.compare(principal="100", target=target, fixed_a="0", pct_b="0",
                                        rate_a=rate, rate_b=previous)
                self.assertContains(response, "达标汇率至少 " + rate, count=2)
                a, b = response.context["bank_form"].rows
                self.assertFalse(a["below"])
                self.assertTrue(b["below"])
                self.assertEqual(a["net"] - b["net"], Decimal("0.01"))
        response = self.compare(principal="1", target="0", fixed_a="0", fixed_b="1", pct_b="50")
        self.assertContains(response, "达标汇率至少 0.000001")
        self.assertContains(response, "达标汇率至少 2.000000")
        response = self.compare(principal="0.000001", target="1001", fixed_a="0", pct_b="0")
        self.assertContains(response, "所需汇率超出可填写范围", count=2)
        self.assertNotContains(response, "达标汇率至少")
        self.assertFalse(self.order.steps.exists())

    def test_today_inclusive_and_manual_dates_do_not_change_saved_rates_or_drafts(self):
        self.owner.sku_market_rates.create(market="US", rate="6.88", source="旧参考", observed=day(-7))
        QuoteWorkingCopy.objects.create(owner=self.owner, key=uuid4().hex, fields={"item_label": "未提交"})

        def snapshot():
            return (list(self.owner.sku_market_rates.values()), list(QuoteWorkingCopy.objects.values()),
                    list(TradeOrder.objects.values()), list(self.order.steps.values()))

        before = snapshot()
        with patch("enterprise_portal.owner_sku_rates.fetch_reference_rate", side_effect=AssertionError):
            page = self.client.get(self.url)
            self.assertContains(page, "早于今天")
            self.assertContains(page, 'name="fx_from_a"', count=1)
            self.assertContains(page, 'name="fx_source_b"', count=1)
            response = self.compare(**self.a, **self.b)
        self.assertContains(response, "按所填日期，今天在有效期内", count=2)
        self.assertContains(response, f"模拟甲&lt;手填&gt; · 报价日 {day(-1)} · {day()} 至 {day()}")
        self.assertContains(response, f"模拟乙 · 报价日 {day(-2)} · {day(-2)} 至 {day(2)}")
        self.assertContains(response, "甲多到账 149.01 元")
        self.assertContains(response, "达标汇率至少 6.994975")
        self.assertEqual(snapshot(), before)
        self.assertNotContains(self.client.get(self.url), "模拟乙")

    def test_expired_future_and_reversed_windows_suppress_the_result_and_keep_input(self):
        for changes, message in [
            (dict(fx_quoted_a=day(-3), fx_from_a=day(-2), fx_until_a=day(-1)), "甲的汇率已过期"),
            (dict(fx_from_b=day(1)), "乙的汇率尚未生效"),
            (dict(fx_from_b=day(3)), "截止日不能早于生效日"),
            (dict(fx_quoted_a=day(1)), "报价日不能晚于今天"),
            (dict(fx_from_a=""), "请同时填写生效日和截止日"),
            (dict(fx_source_b=" "), "请填写渠道来源和报价日"),
            (dict(fx_quoted_b=""), "请填写渠道来源和报价日"),
        ]:
            with self.subTest(message=message):
                page = self.compare(**{**self.a, **self.b, **changes})
                self.assertIsNone(page.context.get("bank_result"))
                self.assertContains(page, message)
                self.assertContains(page, 'name="rate_a" value="7.000001"')
                self.assertTrue(page.context["bank_form"].extra_open)
        self.assertFalse(self.order.steps.exists())

    def test_resubmission_after_midnight_and_malformed_terms(self):
        self.assertContains(self.compare(**self.a), "甲多到账 149.01 元")
        with patch("django.utils.timezone.localdate", return_value=day(1)):
            late = self.compare(**self.a)
        self.assertIsNone(late.context.get("bank_result"))
        self.assertContains(late, "甲的汇率已过期")
        for field, value in (("fx_until_a", "2025-02-29"), ("fx_quoted_a", "bad"), ("fx_source_a", "甲"*81)):
            bad = self.compare(**{**self.a, field: value})
            self.assertIsNone(bad.context.get("bank_result"))
            self.assertIn(field, bad.context["bank_form"].errors)
            self.assertTrue(bad.context["bank_form"].extra_open)

    def test_missing_reference_and_legacy_trial_do_not_invent_expiry(self):
        self.other_owner.sku_market_rates.create(market="US", rate="8", source="他人牌价", observed=day())
        self.owner.sku_market_rates.create(market="US", rate="9", source="未来牌价", observed=day(1))
        self.owner.sku_market_rates.create(market="US", hs_code="123456", rate="0.12", source="税率", observed=day())
        page = self.client.get(self.url)
        self.assertIsNone(page.context["bank_form"]["rate_a"].value())
        self.assertContains(page, "暂无可用的 USD 参考汇率")
        self.assertNotContains(page, "他人牌价")
        self.assertNotContains(page, "未来牌价")
        for key in ("rate_a", "rate_b", "fx_quoted_a", "fx_until_b"):
            self.assertIsNone(page.context["bank_form"][key].value())
        absent = self.compare(rate_a="")
        self.assertContains(absent, "请手工填写甲的汇率")
        self.assertNotIn("bank_result", absent.context)
        legacy = self.compare()
        self.assertContains(legacy, "甲多到账 149.01 元")
        self.assertContains(legacy, "未提供有效期，仅供试算", count=2)
        dated = self.compare(fx_source_a="仅供参考", fx_quoted_a=day(), **self.b)
        self.assertContains(dated, f"仅供参考 · 报价日 {day()}")
        self.assertContains(dated, "未提供有效期，仅供试算", count=1)
        self.assertContains(dated, "按所填日期，今天在有效期内", count=1)

    def test_currency_scale_precision_and_cny_identity(self):
        for currency, market, rate in (("EUR", "EU", "7.876543"), ("GBP", "GB", "8.123456"), ("JPY", "JP", "0.046123")):
            self.order.currency = currency
            self.order.save(update_fields=["currency"])
            self.owner.sku_market_rates.create(market=market, rate=rate, observed=day(), source="手工录入")
            page = self.client.get(self.url)
            self.assertEqual(page.context["bank_form"]["rate_a"].value(), Decimal(rate))
            self.assertContains(page, 'name="fx_until_a"')
            self.assertIsNone(page.context["bank_form"]["fx_until_a"].value())
            self.assertContains(self.compare(rate_a=rate, rate_b=rate, fixed_a=0, **self.a), "按所填日期，今天在有效期内")
            self.assertNotIn("bank_result", self.compare(rate_a=rate+"1").context)
        self.order.currency = "CNY"
        self.order.save(update_fields=["currency"])
        self.assertNotContains(self.client.get(self.url), 'name="fx_source_a"')
        self.assertContains(self.compare(), "人民币收款汇率请填 1")
        self.assertContains(self.compare(rate_a=1, rate_b=1, **self.a), "乙多到账 350.00 元")
        self.assertNotContains(self.compare(rate_a=1, rate_b=1, **self.a), "模拟甲")

    def test_owner_only_even_for_an_assigned_payment_worker(self):
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(self.fields, csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(self.fields, csrfmiddlewaretoken="")).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.fields, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        worker = get_user_model().objects.create_user(username="fx-payment-worker")
        assign = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=assign"
        assigned = self.client.post(assign, dict(csrfmiddlewaretoken=self.csrf, revision=self.order.revision,
                                                 member=worker.username, duty="payment", method="分配"))
        self.assertEqual(assigned.status_code, 302)
        staff = EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=payment"
        page = staff.get(tasks)
        self.assertNotContains(page, "compare_net")
        self.assertNotContains(page, 'name="fx_source_a"')
        fields = dict(self.fields, **self.a, csrfmiddlewaretoken=staff.cookies["csrftoken"].value)
        self.assertEqual(staff.post(tasks, fields).status_code, 403)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
