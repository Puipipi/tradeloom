from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_cash import CashPlan, forecast, supplier_schedule
from . import test_owner_supplier_quotes as fixtures


class CashBoundaryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.client, self.csrf = self.verified_client()

    def day(self, offset):
        return self.today + timedelta(days=offset)

    def order(self, ref, owner=None, currency="CNY"):
        return TradeOrder.objects.create(owner=owner or self.owner, number=ref, customer="模拟",
                                         due=self.day(30), currency=currency)

    def trial(self, expenses="", currency="CNY", opening="0"):
        return self.client.post(reverse("enterprise-trade-shipping"), dict(
            action="forecast", csrfmiddlewaretoken=self.csrf, currency=currency,
            opening=opening, expenses=expenses))

    def test_boundaries_owner_overdue_and_missing_agreements(self):
        for days in (-1, 0, 30, 31, 60, 61, 90, 91):
            order = self.order(str(days))
            TradeStep.objects.create(order=order, actor=self.owner, kind="contract",
                                     details=dict(amount="12", deposit="0", balance_date=str(self.day(days))))
        self.order("未签")
        for order in (self.order("其他", owner=self.other_owner), self.order("其他币种", currency="USD")):
            TradeStep.objects.create(order=order, actor=order.owner, kind="contract",
                                     details=dict(amount="500", deposit="0", balance_date=str(self.today)))
        count = TradeStep.objects.count()
        expenses = "\n".join(f"{self.day(i)} 10 支出" for i in (0, 30, 31, 60, 61, 90))
        preview = self.trial(expenses, opening="-5")
        self.assertEqual(preview.status_code, 200)
        cash = preview.context["cash"]
        self.assertEqual(cash["overdue"], 12)
        self.assertEqual([(p["income"], p["outgo"], p["balance"], p["gap"]) for p in cash["periods"]],
                         [(24, 20, -1, 5), (48, 40, 3, 5), (72, 60, 7, 5)])
        self.assertEqual(len(cash["details"]), 13)
        for i in (-1, 91):
            self.assertNotIn("cash", self.trial(f"{self.day(i)} 10 成本").context)
        self.assertEqual(TradeStep.objects.count(), count)

    def test_synthetic_refunds_and_partial_receipts_are_net_and_deposit_first(self):
        # Supply ephemeral iterator rows only. Never post payment records.
        contract = dict(amount="100", deposit="40", deposit_date=str(self.day(-1)), balance_date=str(self.day(60)))
        for amount, expected in (("20", (30, 60)), ("60", (0, 50)), ("110", (0, 0))):
            day = str(self.day(-1))
            rows = [(1, "A", "contract", contract), (1, "A", "payment", dict(direction="客户到账", amount=amount, day=day)),
                    (1, "A", "payment", dict(direction="客户退款", amount="10", day=day)),
                    (1, "A", "payment", dict(direction="实际支出", amount="15", day=day))]
            with patch("enterprise_portal.trade_cash.TradeStep") as steps:
                query = steps.objects.filter.return_value.order_by.return_value.values_list.return_value
                query.iterator.return_value = iter(rows)
                plan = forecast(self.owner, self.today, "USD", Decimal(25), [])
            self.assertEqual((plan["overdue"], plan["periods"][1]["income"]), expected)
            self.assertEqual(plan["periods"][0]["balance"], 25)
            self.assertEqual(plan["periods"][2]["outgo"], 0)

    def test_supplier_deposit_late_balance_undated_and_accepted_in_foreign_order(self):
        order = self.order("外币销售", currency="USD")
        terms = dict(vendor="模拟厂", purchase="P", total_cny="200", advance="50", credit_days=60,
                     advance_due=str(self.day(-2)), purchase_group="1", lines={"A": "10"})
        TradeStep.objects.create(order=order, actor=self.owner, kind="payable", details=terms)
        cash = self.trial().context["cash"]
        self.assertEqual((cash["late_payable"], cash["pending"], cash["periods"][0]["gap"]), (50, 150, 50))
        self.assertFalse(self.trial(currency="USD").context["cash"]["details"])
        TradeStep.objects.create(order=order, actor=self.owner, kind="stock",
                                 details=dict(material="A", movement="到货验收", amount="10", bad="0",
                                              accepted_vendor="模拟厂", accepted_purchase="P", day=str(self.today)))
        cash = self.trial().context["cash"]
        self.assertEqual(cash["pending"], 0)
        self.assertEqual([p["outgo"] for p in cash["periods"]], [50, 200, 200])
        self.assertFalse(TradeStep.objects.filter(kind="payment").exists())

    def test_partial_supplier_settlement_and_unlink_use_the_latest_match(self):
        bill = dict(vendor="模拟厂", purchase="A", purchase_group="1", total_cny="200", advance="50",
                    advance_due=str(self.today), lines={"A": "10"}, credit_days=30)
        linked = dict(transaction_ref="R", target_bill="1", amount_cny="25", vendor="模拟厂", purchase="A")
        for last, expected in ((linked, (25, 150)), (dict(linked, target_bill="undo"), (50, 150)),
                               (dict(linked, amount_cny="75"), (125,))):
            rows = [(1, "A", "payable", bill), (1, "A", "settle", linked), (1, "A", "settle", last)]
            with patch("enterprise_portal.trade_cash.TradeStep") as steps:
                query = steps.objects.filter.return_value.order_by.return_value.values_list.return_value
                query.iterator.return_value = iter(rows)
                result = list(supplier_schedule(self.owner))
            self.assertEqual(tuple(row[1] for row in result), expected)
            self.assertIsNone(result[-1][0])

    def test_cash_expenses_cannot_be_counted_as_another_currency(self):
        day = self.day(30)
        for currency, note in (("CNY", "USD 运费"), ("USD", "人民币房租"), ("EUR", "租金 HKD"),
                               ("CNY", "美元运费"), ("JPY", "ＲＭＢ 运费"), ("USD", "EUR 运费 USD"),
                               ("USD", "仓租（CNY）"), ("CAD", "[USD] inspection")):
            with self.subTest(currency=currency, note=note):
                page = self.trial(f"{day} 1 房租\n{day} 200 {note}  \n{day} 2 保险", currency=currency)
                self.assertFalse("cash" in page.context)
                self.assertContains(page, "第 2 行")
                self.assertContains(page, "币种")
        for currency, note in (("CNY", "RMB 房租"), ("USD", "运费 USD"), ("EUR", "欧元运费"),
                               ("USD", "元器件"), ("HKD", "USDA 检验"), ("CNY", "货号 USD01")):
            plan = CashPlan(dict(currency=currency, opening=10, expenses=f"{day} 2.000001 {note}"))
            self.assertTrue(plan.is_valid(), plan.errors)
            self.assertEqual(plan.cleaned_data["expenses"], [(day, Decimal("2.000001"), note)])

    def test_forecast_rejects_interior_foreign_markers_on_both_pages(self):
        day = self.day(1)
        before = TradeStep.objects.count()
        for url in (reverse("enterprise-trade-shipping"), reverse("enterprise-trade-operations") + "?report=risks"):
            for note in ("Freight (USD) advance", "Freight [USD] advance", "Freight USD advance",
                         "运费（ｕｓｄ）预付", "预付【美元】运费", "仓租 CNY 手续费 EUR 预付",
                         "运费USD预付", "仓租按ｕｓｄ结算", "预付 USD。运费",
                         "仓租按美元结算", "包装以港币计价", "材料费按 欧元支付", "佣金用新加坡元付款"):
                with self.subTest(url=url, note=note):
                    page = self.client.post(url, dict(action="forecast", csrfmiddlewaretoken=self.csrf,
                        currency="CNY", opening=20, expenses=f"{day} 1 保险\n{day} 100 {note}"))
                    self.assertEqual(page.status_code, 200)
                    self.assertFalse("cash" in page.context)
                    self.assertContains(page, "第 2 行币种与试算币种 CNY 不一致")
        self.assertEqual(TradeStep.objects.count(), before)

    def test_forecast_preserves_matching_markers_and_item_codes(self):
        day = self.day(1)
        for note in ("Freight (USD) advance", "订金【美元】预付", "货号 EUR01 预付", "货号 A-EUR-02 运费",
                     "货号 A/EUR/02 运费", "货号 A.EUR.02 运费", "货号 _EUR_ 运费", "检查 CADENCE 文件",
                     "维修 增加元件 运费", "节日元旦 运费", "仓租按美元结算", "运费以 美元计价",
                     "货号 A-USD-01", "按增加元件计价", "节日元旦支付"):
            with self.subTest(note=note):
                plan = CashPlan(dict(currency="USD", opening=20, expenses=f"{day} 2.000001 {note}"))
                self.assertTrue(plan.is_valid(), plan.errors)
                self.assertEqual(plan.cleaned_data["expenses"], [(day, Decimal("2.000001"), note)])
