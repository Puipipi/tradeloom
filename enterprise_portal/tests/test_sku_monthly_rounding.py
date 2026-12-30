from datetime import date

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase

from enterprise_portal.owner_sku_period import period_context, save_period_estimate
from enterprise_portal.owner_sku_rates import market_dashboard
from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuMarketRate


class SkuMonthlyRoundingTests(TestCase):
    def test_same_units_snapshot_and_rates_show_same_monthly_gross(self):
        owner = get_user_model().objects.create(username="sku-rounding")
        for code, rate in (("", "7"), ("123456", "0")):
            OwnerSkuMarketRate.objects.create(owner=owner, market="US", hs_code=code,
                                              rate=rate, observed=date(2024, 6, 3), source="测试")
        # Each row adds to the same month's total. Only round the final sum.
        for i, (cost, expected) in enumerate((("8.005", "-1.01"), ("4.990", "1.01"),
                                               ("8.006", "0.00"), ("6.999", "0.00"))):
            sku = OwnerSku.objects.create(owner=owner, sku=f"SIM-{i}")
            entry = OwnerSkuCostEntry.objects.create(
                sku=sku, request_key=sku.pk, payload_digest="e"*64, price_currency="USD",
                price=1, hs_code="123456", cost_cny=cost, freight_cny=0, commission=0)
            save_period_estimate(owner, dict(period_market="US", period_month="2024-06",
                                 period_sku_id=sku.pk, period_cost_entry_id=entry.pk,
                                 period_units="1", period_fx_rate="7", period_duty_rate="0"))
            with self.subTest(cost=cost):
                period = period_context(owner, "US", "2024-06")
                dashboard = market_dashboard(owner, "US", "2024-06")
                detail = render_to_string("workbench/owner_sku_expenses.html", {"owner_sku_period": period})
                header = render_to_string("workbench/owner_sku_dashboard.html", {"dashboard": dashboard})
                self.assertIn(f"商品毛利预测：{expected} CNY", detail)
                shown = header.split('id="sku-k-gross">', 1)[1].split("</strong>", 1)[0]
                self.assertEqual(shown, f"{expected} 元")
