import re
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.owner_sku_period import cross_market_sku_advice
from workbench.models import (
    OwnerSku, OwnerSkuCostEntry, OwnerSkuPeriod, OwnerSkuPeriodEstimate, OwnerTradeRun, OwnerTradeSnapshot, Product,
)


class OwnerSkuPeriodTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        cls.owner = User.objects.create_user(username="period-owner", email="period@example.test")
        cls.other = User.objects.create_user(username="period-other", email="period-other@example.test")
        cls.owner.groups.add(group)
        cls.other.groups.add(group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="PERIOD-USD-1")
        cls.cost = OwnerSkuCostEntry.objects.create(sku=cls.sku, request_key="a" * 32,
            payload_digest="b" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))
        cls.other_sku = OwnerSku.objects.create(owner=cls.other, sku="OTHER-PERIOD-1")
        cls.other_cost = OwnerSkuCostEntry.objects.create(sku=cls.other_sku, request_key="c" * 32,
            payload_digest="d" * 64, price=10, price_currency="USD", cost_cny=1,
            freight_cny=0, commission=0)

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200)
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        return client, token

    def post(self, client, csrf, values):
        payload = {"csrfmiddlewaretoken": csrf, "owner_sku_q": "", "owner_sku_active": "all",
                   "owner_sku_page": "1", **values}
        return client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                           content_type="application/x-www-form-urlencoded")

    def expense_fields(self, market, month, *, ad="", returns="", shop="", other=""):
        return {"owner_sku_action": "period_expenses_save", "period_market": market,
                "period_month": month, "ad_spend_cny": ad, "returns_cny": returns,
                "shop_fee_cny": shop, "other_cny": other}

    def test_expense_autosave_optimistic_revision_keeps_period_and_owner_isolated(self):
        client, csrf = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        policy = client.get(route).context["enterprise_policy_revision"]
        read = {"policy_revision": policy, "owner_sku_action": "ledger_period",
                "period_market": "US", "period_month": "2026-03"}
        initial = self.post(client, csrf, read).json()
        self.assertEqual(initial["revision"], "new")
        self.assertIn('data-p="ad_spend_cny"', initial["html"])
        change = {**self.expense_fields("US", "2026-03", ad="0", shop="20"), "policy_revision": policy,
                  "owner_sku_action": "ledger_expenses", "expense_revision": initial["revision"]}
        saved = self.post(client, csrf, change).json()
        self.assertNotEqual(saved["revision"], "new")
        self.assertEqual(self.post(client, csrf, {**change, "shop_fee_cny": "40"}).status_code, 400)
        self.assertEqual(self.post(client, csrf, {**read, "period_month": "2026-04"}).json()["revision"], "new")
        self.assertEqual(self.post(client, csrf, {**read, "period_market": "EU"}).json()["revision"], "new")
        self.assertEqual(self.post(client, csrf, read).json()["revision"], saved["revision"])
        expense = OwnerSkuPeriod.objects.get(owner=self.owner)
        self.assertEqual(expense.ad_spend_cny, Decimal(0))
        self.assertIsNone(expense.returns_cny)
        self.assertEqual(expense.shop_fee_cny, Decimal("20"))
        self.assertFalse(OwnerSkuPeriod.objects.filter(owner=self.other).exists())

    def test_actual_expenses_are_owner_market_month_scoped_and_blank_differs_from_zero(self):
        owner_client, owner_csrf = self.verified_client(self.owner)
        other_client, other_csrf = self.verified_client(self.other)
        before_products = Product.objects.count()
        cases = [
            (owner_client, owner_csrf, self.expense_fields("US", "2026-01", ad="0", returns="", shop="0")),
            (owner_client, owner_csrf, self.expense_fields("US", "2026-02", ad="10", returns="2", shop="3")),
            (owner_client, owner_csrf, self.expense_fields("EU", "2026-01", ad="20", returns="0", shop="4")),
            (other_client, other_csrf, self.expense_fields("US", "2026-01", ad="99", returns="8", shop="7")),
        ]
        for client, csrf, fields in cases:
            response = self.post(client, csrf, fields)
            self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(OwnerSkuPeriod.objects.count(), 4)
        jan = OwnerSkuPeriod.objects.get(owner=self.owner, market="US", month="2026-01")
        self.assertEqual(jan.ad_spend_cny, Decimal("0"))
        self.assertIsNone(jan.returns_cny)
        self.assertEqual(jan.shop_fee_cny, Decimal("0"))
        owner_read = owner_client.get(reverse("enterprise-workbench-products"), {
            "period_market": "US", "period_month": "2026-01"})
        self.assertContains(owner_read, "广告花费：0.00 CNY")
        self.assertContains(owner_read, "退货损失：未填写")
        self.assertContains(owner_read, 'name="ad_spend_cny" inputmode="decimal" value="0.000000"')
        self.assertContains(owner_read, 'name="returns_cny" inputmode="decimal" value=""')
        february = owner_client.get(reverse("enterprise-workbench-products"), {
            "period_market": "US", "period_month": "2026-02"})
        self.assertContains(february, "广告花费：10.00 CNY")
        other_read = other_client.get(reverse("enterprise-workbench-products"), {
            "period_market": "US", "period_month": "2026-01"})
        self.assertContains(other_read, "广告花费：99.00 CNY")
        self.assertEqual(Product.objects.count(), before_products)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 2)

    def test_saved_monthly_forecast_pins_cost_and_reports_pending_expense_upper_bound(self):
        client, csrf = self.verified_client(self.owner)
        foreign = self.post(client, csrf, {
            "owner_sku_action": "period_estimate_save", "period_market": "US", "period_month": "2026-03",
            "period_sku_id": self.other_sku.pk, "period_cost_entry_id": self.other_cost.pk,
            "period_units": "3", "period_duty_rate": "20%", "period_fx_rate": "7",
        })
        self.assertEqual(foreign.status_code, 400)
        self.assertContains(foreign, "不属于当前账号", status_code=400)
        self.assertFalse(OwnerSkuPeriodEstimate.objects.exists())
        filters = {"owner_sku_q": "PERIOD-USD-1", "owner_sku_active": "all", "owner_sku_page": "1"}
        expense = self.post(client, csrf, {**self.expense_fields("US", "2026-03", ad="0", shop="0"), **filters})
        self.assertEqual(expense.status_code, 200, expense.content[:300])
        estimate = self.post(client, csrf, {
            "owner_sku_action": "period_estimate_save", "period_market": "US", "period_month": "2026-03",
            "period_sku_id": self.sku.pk, "period_cost_entry_id": self.cost.pk,
            "period_units": "3", "period_duty_rate": "20%", "period_fx_rate": "7",
            **filters,
        })
        self.assertEqual(estimate.status_code, 200, estimate.content[:300])
        self.assertEqual(estimate.context["owner_sku_filters"]["q"], "PERIOD-USD-1")
        saved = OwnerSkuPeriodEstimate.objects.get(period__owner=self.owner, period__market="US",
                                                   period__month="2026-03", sku=self.sku)
        self.assertEqual(saved.cost_entry_id, self.cost.pk)
        self.assertEqual(saved.units, Decimal("3"))
        ledger = estimate.context["owner_sku_rows"][0]
        check = {"owner_sku_action": "ledger_refresh", "period_market": "US", "period_month": "2026-03",
                 "policy_revision": estimate.context["enterprise_policy_revision"], **filters,
                 "revisions": f'{self.sku.pk}:{ledger["revision"]}:{ledger["estimate_stamp"]}'}
        self.assertEqual(self.post(client, csrf, check).json()["changes"], [])
        # Rate-only changes must update the displayed margin without invalidating a cost edit.
        OwnerSkuPeriodEstimate.objects.filter(pk=saved.pk).update(fx_rate=8, duty_rate=0)
        refreshed = self.post(client, csrf, check).json()["changes"][0]["row"]
        self.assertIn(ledger["revision"], refreshed)
        self.assertNotIn(ledger["estimate_stamp"], refreshed)
        self.assertIn('data-status="ok"', refreshed)
        OwnerSkuPeriodEstimate.objects.filter(pk=saved.pk).update(fx_rate=saved.fx_rate, duty_rate=saved.duty_rate)
        summary = estimate.context["owner_sku_period"]
        self.assertEqual(summary["revenue_cny"], Decimal("210"))
        self.assertEqual(summary["gross_profit_cny"], Decimal("27.0"))
        self.assertEqual(summary["expenses"]["ad_spend_cny"], Decimal("0"))
        self.assertIsNone(summary["expenses"]["returns_cny"])
        self.assertEqual(summary["net_upper_bound_cny"], Decimal("27.0"))
        self.assertIsNone(summary["net_estimate_cny"])
        self.assertIn("退货损失", summary["missing_expenses"])

        complete = self.post(client, csrf, {
            **self.expense_fields("US", "2026-03", ad="0", returns="0", shop="0"), **filters,
        })
        self.assertEqual(complete.status_code, 200, complete.content[:300])
        complete_summary = complete.context["owner_sku_period"]
        self.assertEqual(complete_summary["missing_expenses"], [])
        self.assertEqual(complete_summary["net_estimate_cny"], Decimal("27.0"))
        self.assertIsNone(complete_summary["expenses"]["other_cny"])

        stale_cost = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key=uuid4().hex,
            payload_digest="e" * 64, price=20, price_currency="EUR", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))
        refreshed = client.get(reverse("enterprise-workbench-products"), {
            "period_market": "US", "period_month": "2026-03"})
        self.assertEqual(refreshed.status_code, 200)
        self.assertFalse(refreshed.context["owner_sku_rows"][0]["period_estimate_matches_current"])
        self.assertContains(refreshed, "当前 SKU 成本快照已变化")
        stale = self.post(client, csrf, {
            "owner_sku_action": "period_estimate_save", "period_market": "US", "period_month": "2026-03",
            "period_sku_id": self.sku.pk, "period_cost_entry_id": self.cost.pk,
            "period_units": "3", "period_duty_rate": "20%", "period_fx_rate": "7",
            **filters,
        })
        self.assertEqual(stale.status_code, 400)
        self.assertContains(stale, "成本资料已更新", status_code=400)
        saved.refresh_from_db()
        self.assertEqual(saved.cost_entry_id, self.cost.pk)
        self.assertNotEqual(self.cost.pk, stale_cost.pk)

    def test_monthly_forecast_uses_and_displays_pinned_rebate_snapshot(self):
        rebate_cost = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="9" * 32,
            payload_digest="8" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"), export_rebate_basis_cny=Decimal("100"),
            export_rebate_rate=Decimal("0.15"))
        client, csrf = self.verified_client(self.owner)
        response = self.post(client, csrf, {
            "owner_sku_action": "period_estimate_save", "period_market": "US", "period_month": "2026-04",
            "period_sku_id": self.sku.pk, "period_cost_entry_id": rebate_cost.pk,
            "period_units": "3", "period_duty_rate": "20%", "period_fx_rate": "7",
        })
        self.assertEqual(response.status_code, 200, response.content[:500])
        estimate = response.context["owner_sku_period"]["estimates"][0]
        self.assertEqual(estimate["cost_entry_id"], rebate_cost.pk)
        self.assertEqual(estimate["unit_export_rebate_cny"], Decimal("15.00"))
        self.assertEqual(estimate["export_rebate_cny"], Decimal("45.00"))
        self.assertEqual(estimate["gross_profit_cny"], Decimal("72.00"))
        self.assertEqual(response.context["owner_sku_period"]["export_rebate_cny"], Decimal("45.00"))
        self.assertContains(response, "成本快照中登记的出口退税估算抵减")

    def test_period_selection_accepts_keyboard_yyyy_mm_and_returns_to_summary(self):
        client, _csrf = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        response = client.get(route, {"period_market": "US", "period_month": "2026-10"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<a class="customer-context-link" href="#owner-sku-period">月度估算与选品</a>')
        self.assertEqual(response.context["owner_sku_period"]["month"], "2026-10")
        self.assertContains(response, 'type="text" name="period_month" required maxlength="7"')
        self.assertContains(response, 'pattern="[0-9]{4}-(0[1-9]|1[0-2])"')
        self.assertContains(response, "格式 YYYY-MM，例如 2026-10。")
        self.assertContains(response, f'action="{route}#owner-sku-period"')
        self.assertContains(response, f'action="{route}#owner-sku-period-summary"')
        self.assertContains(response, 'id="owner-sku-period-summary"')

    def test_cross_market_advice_is_opt_in_and_uses_saved_monthly_volume_and_owner_scope(self):
        other_sku = OwnerSku.objects.create(owner=self.owner, sku="PERIOD-NO-BASELINE")
        other_cost = OwnerSkuCostEntry.objects.create(sku=other_sku, request_key="f" * 32,
            payload_digest="0" * 64, price=10, price_currency="USD", cost_cny=40,
            freight_cny=5, commission=Decimal("0.1"))
        periods = {market: OwnerSkuPeriod.objects.create(owner=self.owner, market=market, month="2026-11")
                   for market in ("US", "EU", "JP")}
        OwnerSkuPeriodEstimate.objects.create(period=periods["US"], sku=self.sku,
            cost_entry=self.cost, units=1, duty_rate=Decimal("0.2"), fx_rate=7)
        OwnerSkuPeriodEstimate.objects.create(period=periods["EU"], sku=self.sku,
            cost_entry=self.cost, units=5, duty_rate=Decimal("0.2"), fx_rate=7)
        OwnerSkuPeriodEstimate.objects.create(period=periods["JP"], sku=self.sku,
            cost_entry=self.cost, units=2, duty_rate=Decimal("1"), fx_rate=7)
        OwnerSkuPeriodEstimate.objects.create(period=periods["EU"], sku=other_sku,
            cost_entry=other_cost, units=50, duty_rate=Decimal("0.2"), fx_rate=7)

        foreign_period = OwnerSkuPeriod.objects.create(owner=self.other, market="EU", month="2026-11")
        OwnerSkuPeriodEstimate.objects.create(period=foreign_period, sku=self.other_sku,
            cost_entry=self.other_cost, units=500, duty_rate=0, fx_rate=7)

        client, _csrf = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        normal = client.get(route, {"period_market": "US", "period_month": "2026-11",
                                    "owner_sku_q": "PERIOD", "owner_sku_active": "all"})
        self.assertEqual(normal.status_code, 200)
        self.assertContains(normal, "跨市场选品建议")
        self.assertContains(normal, "owner_sku_market_advice=1")
        self.assertIsNone(normal.context["owner_sku_advice"])
        self.assertNotContains(normal, "预测月毛利至少提高")

        advice = client.get(route, {"period_market": "US", "period_month": "2026-11",
                                    "owner_sku_q": "PERIOD", "owner_sku_active": "all",
                                    "owner_sku_market_advice": "1"})
        self.assertEqual(advice.status_code, 200)
        self.assertEqual(advice.context["owner_sku_filters"]["q"], "PERIOD")
        cards = {row["sku"].sku: row for row in advice.context["owner_sku_advice"]["comparisons"]}
        self.assertEqual(set(cards), {"PERIOD-USD-1", "PERIOD-NO-BASELINE"})

        current = cards["PERIOD-USD-1"]
        self.assertEqual(current["baseline"]["units"], Decimal("1"))
        self.assertEqual(current["baseline"]["gross_profit_cny"], Decimal("9"))
        self.assertEqual(current["best"]["market"], "EU")
        self.assertEqual(current["best"]["units"], Decimal("5"))
        self.assertEqual(current["delta_cny"], Decimal("36"))
        self.assertTrue(current["recommend_switch"])
        self.assertTrue(current["thin_current_margin"])
        self.assertEqual(current["loss_scenarios"][0]["market"], "JP")
        self.assertEqual(current["loss_scenarios"][0]["gross_profit_cny"], Decimal("-54"))
        self.assertIn("GB", current["missing_markets"])

        no_baseline = cards["PERIOD-NO-BASELINE"]
        self.assertIsNone(no_baseline["baseline"])
        self.assertEqual(no_baseline["baseline_unavailable_reason"], "当前选定市场没有已保存估算")
        self.assertIsNotNone(no_baseline["best"])
        self.assertFalse(no_baseline["recommend_switch"])
        self.assertIsNone(no_baseline["delta_cny"])
        self.assertContains(advice, "没有已保存估算")
        self.assertContains(advice, "缺少可比估算的市场")
        self.assertContains(advice, "不是实际净利润")

        self.assertFalse(OwnerSkuPeriod.objects.filter(owner=self.other, market="US", month="2026-11").exists())
        other_client, _other_csrf = self.verified_client(self.other)
        other_advice = other_client.get(route, {"period_market": "US", "period_month": "2026-11",
                                                 "owner_sku_market_advice": "1"})
        self.assertEqual(other_advice.status_code, 200)
        other_comparison = other_advice.context["owner_sku_advice"]["comparisons"][0]
        self.assertEqual(other_comparison["sku"], self.other_sku)
        self.assertIsNone(other_comparison["baseline"])
        self.assertEqual(other_comparison["baseline_unavailable_reason"], "当前选定市场没有已保存估算")
        self.assertFalse(other_comparison["recommend_switch"])
        self.assertContains(other_advice, "不提供切换建议")

        zero_period = OwnerSkuPeriod.objects.create(owner=self.owner, market="AU", month="2026-12")
        OwnerSkuPeriodEstimate.objects.create(period=zero_period, sku=self.sku,
            cost_entry=self.cost, units=0, duty_rate=Decimal("0.2"), fx_rate=7)
        zero = cross_market_sku_advice(self.owner, "AU", "2026-12")["comparisons"][0]
        self.assertEqual(zero["baseline"]["gross_profit_cny"], Decimal("0"))
        self.assertIsNone(zero["current_margin_percent"])
        self.assertFalse(zero["thin_current_margin"])

    def _market_demand_scenario(self, target):
        cost = OwnerSkuCostEntry.objects.create(
            sku=self.sku, request_key="pinned-test-hs6", payload_digest="b" * 64, hs_code="5806.32",
            price=10, price_currency="USD", cost_cny=40, freight_cny=5, commission=Decimal("0.1"),
        )
        for market, units in (("US", 1), (target, 5)):
            period = OwnerSkuPeriod.objects.create(owner=self.owner, market=market, month="2026-11")
            OwnerSkuPeriodEstimate.objects.create(
                period=period, sku=self.sku, cost_entry=cost, units=units, duty_rate=Decimal("0.2"), fx_rate=7,
            )

    def _import_observation(self, owner, hs6, reporter, amount, *, flow="M"):
        run = OwnerTradeRun.objects.create(owner=owner, hs6_list=[hs6], years=[2025], status="complete")
        OwnerTradeSnapshot.objects.create(
            owner=owner, run=run, hs6=hs6, reporter_code=reporter, flow=flow, period=2025, primary_value=amount,
        )

    def test_saved_import_demand_uses_owner_and_pinned_hs6_before_recommending_a_switch(self):
        self._market_demand_scenario("GB")
        OwnerSkuCostEntry.objects.create(
            sku=self.sku, request_key="subsequent-test-hs6", payload_digest="c" * 64, hs_code="5806.31",
        )
        self._import_observation(self.other, "580632", 826, 0)
        self._import_observation(self.owner, "580631", 826, 20_000_000)
        self._import_observation(self.owner, "580632", 826, 0, flow="X")
        client, _csrf = self.verified_client(self.owner)
        request = {"period_market": "US", "period_month": "2026-11", "owner_sku_market_advice": "1"}
        route = reverse("enterprise-workbench-products")

        with patch("enterprise_portal.trade.client.fetch") as fetch:
            before = client.get(route, request)
            item = before.context["owner_sku_advice"]["comparisons"][0]
            self.assertTrue(item["recommend_switch"])
            self.assertIsNone(item["best_demand"])
            self.assertContains(before, "HS6 580632 暂无可用的已保存进口额")

            self._import_observation(self.owner, "580632", 826, 1_000_000)
            low = client.get(route, request)
            item = low.context["owner_sku_advice"]["comparisons"][0]
            self.assertEqual(item["delta_cny"], Decimal("36"))
            self.assertEqual(item["best_demand"]["source_year"], 2025)
            self.assertEqual(item["best_demand"]["import_value"], 1_000_000)
            self.assertTrue(item["demand_below_floor"])
            self.assertFalse(item["recommend_switch"])
            self.assertNotContains(low, "可考虑切换")
            self.assertContains(low, "已保存的完整进口额低于需求阈值")

            self._import_observation(self.owner, "580632", 826, 5_000_000)
            enough = client.get(route, request).context["owner_sku_advice"]["comparisons"][0]
            self.assertTrue(enough["recommend_switch"])
            self.assertFalse(enough["demand_below_floor"])
            fetch.assert_not_called()

    def test_partial_market_zero_is_not_evidence_of_demand_below_floor(self):
        self._market_demand_scenario("EU")
        self._import_observation(self.owner, "580632", 251, 0)
        client, _csrf = self.verified_client(self.owner)
        result = client.get(reverse("enterprise-workbench-products"), {
            "period_market": "US", "period_month": "2026-11", "owner_sku_market_advice": "1",
        })
        item = result.context["owner_sku_advice"]["comparisons"][0]
        self.assertEqual(item["best_demand"]["import_value"], 0)
        self.assertFalse(item["best_demand"]["coverage_complete"])
        self.assertFalse(item["demand_below_floor"])
        self.assertTrue(item["recommend_switch"])
        self.assertContains(result, "仅含部分报告国，需求待核验")
