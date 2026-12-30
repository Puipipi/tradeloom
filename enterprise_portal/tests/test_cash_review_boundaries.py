"""Internal M8-02/M8-06 boundaries. Synthetic ledger history, no payment actions."""
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import BusinessQuoteDraft, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_order_review_freight_basis as freight
from . import test_trade_handoff as flow
from . import test_trade_order_review as review
from .test_trade_handoff import day


class CashReviewTests(EmailVerifiedTestCase):
    base = review.OrderReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    create_sourcing = base.create_sourcing
    reply_fields = base.reply_fields
    add_reply = base.add_reply
    quote_fields = base.quote_fields
    post = staticmethod(base.post)
    snapshot = freight.FreightBasisTests.snapshot

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.risks = self.ops + "?report=risks"
        self.today = day()
        self.month = self.today.isoformat()[:7]

    def new(self, number, currency="CNY", owner=None):
        return TradeOrder.objects.create(owner=owner or self.owner, number=number, currency=currency,
                                         customer="Synthetic", due=day(10))

    def sign(self, order, amount, days):
        order.steps.create(kind="contract", actor=order.owner, details=dict(
            contract="Fixture", amount=str(amount), deposit="0", balance_date=str(day(days)), terms="Test"))

    def entry(self, order, direction, amount, ref, **fields):
        data = dict(day=str(self.today), ref=ref, direction=direction, amount=amount, note="Test")
        return order.steps.create(kind="payment", actor=order.owner, details={**data, **fields})

    def forecast(self, path, opening="0", expenses=""):
        page = self.client.post(path, dict(action="forecast", opening=opening, expenses=expenses,
                                           currency="CNY", csrfmiddlewaretoken=self.csrf))
        self.assertEqual(page.status_code, 200)
        return page, page.context["cash"]

    def turnover(self, currency="CNY"):
        page = self.client.get(self.ops + "?report=turnover&currency=" + currency)
        self.assertEqual(page.status_code, 200)
        return page, page.context["turnover"]

    def pending_purchase(self):
        self.order.steps.create(kind="payable", actor=self.owner, details=dict(
            vendor="Factory", purchase="PO-7", total_cny="75", advance="0",
            credit_days=30, purchase_group="1", lines={"Item":"1"}))

    def check_labels(self, old, new, **data):
        self.observed = dict(data, previous_claim=old, scoped_label=new)
        self.assertEqual((old, new), (False, True), "review claim exceeds evidence")

    def test_positive_original_spread_is_neither_collected_cash_nor_a_forecast_receipt_on_day_91(self):
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        _, response = flow.TradeHandoffTests.quote(self, sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        url = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertEqual(self.client.post(url, dict(number="Margin", due=day(14), confirm_quote="on",
                                                    csrfmiddlewaretoken=self.csrf)).status_code, 302)
        self.order = TradeOrder.objects.get()
        tier = self.client.get(self.step_url("cost")).context["source"]["tier"]
        amount = Decimal(tier["tier_total"])
        self.sign(self.order, amount, 91)
        before = self.snapshot()
        cost = self.client.get(self.step_url("cost"))
        result = cost.context["order_review"]
        self.assertGreater(result["quote_spread"], 0)
        self.assertContains(cost, "报价减预计成本")
        self.assertContains(cost, "收支净额不是实际利润")
        target = reverse("enterprise-owner-quote-drafts") + f"?draft={draft.pk}&revision=1"
        self.assertContains(cost, target.replace("&", "&amp;"))
        self.assertEqual(self.client.get(target).context["selected_revision"], cost.context["source"]["revision"])
        pay = self.client.get(self.step_url("payment"))
        self.assertEqual((pay.context["paid"], pay.context["balance"], result["cash"]), (0, amount, None))
        self.assertContains(pay, "暂无收支记录")
        self.assertEqual(self.turnover()[1]["names"], [])
        pages = []
        for path in (self.shipping, self.risks):
            page, trial = self.forecast(path)
            self.assertFalse(trial["details"])
            self.assertEqual([r["income"] for r in trial["periods"]], [0, 0, 0])
            pages.append(page.content.decode())
        self.assertEqual(before, self.snapshot())

        # Replay the same order with a partial receipt and an undated supplier obligation.
        self.entry(self.order, "客户到账", "96.375", "Split")
        self.pending_purchase()
        later = self.snapshot()
        posted = self.client.get(self.step_url("payment"))
        current = posted.context["order_review"]
        self.assertEqual(current["quote_spread"], result["quote_spread"])
        self.assertEqual((current["cash"], current["supplier_open"], posted.context["balance"]),
                         (Decimal("96.375"), 75, amount - Decimal("96.375")))
        self.assertNotIn("actual_result", posted.context)
        self.assertEqual(dict(self.turnover()[1]["totals"])["收支净额"], "96.375")
        self.assertEqual(self.forecast(self.shipping)[1]["pending"], 75)
        self.assertEqual(later, self.snapshot())
        self.check_labels(all("所选币种暂无待收款或试算支出" in h for h in pages),
                          all("第 90 天后的款项不在本次试算内" in h for h in pages),
                          original_spread=str(result["quote_spread"]), due=str(amount), collected=0,
                          later_cash=str(current["cash"]), later_pending=int(current["supplier_open"]))

    def test_one_pending_purchase_is_visible_without_assuming_a_date_or_a_payment(self):
        self.order = self.new("Waiting", "USD")
        self.sign(self.order, "100", 10)
        self.pending_purchase()
        before = self.snapshot()
        page = self.client.get(self.step_url("payment"))
        self.assertEqual(page.context["order_review"]["supplier_open"], 75)
        self.assertContains(page, self.step_url("payable").replace("&", "&amp;"))
        payable = self.client.get(self.step_url("payable"))
        self.assertContains(payable, "Factory · PO-7")
        self.assertContains(payable, "尾款未起算")
        self.assertEqual(self.turnover()[1]["names"], [])
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.step_url("payable")).status_code, 404)
        displays = []
        for path in (self.shipping, self.risks):
            page, cash = self.forecast(path, opening="10")
            self.assertEqual((cash["pending"], len(cash["undated"]), cash["details"]), (75, 1, []))
            self.assertEqual([(p["outgo"], p["gap"], p["balance"]) for p in cash["periods"]], [(0, 0, 10)]*3)
            self.assertContains(page, f'?order={self.order.pk}&amp;tab=payable')
            displays.append(page.content.decode())
        gap, trial = self.forecast(self.shipping, opening="10", expenses=f"{self.today} 15 Rent")
        self.assertEqual([p["gap"] for p in trial["periods"]], [5]*3)
        self.assertContains(gap, "最大缺口 5", count=3)
        self.assertEqual(before, self.snapshot())
        self.check_labels(all(h.count("预计无缺口") == 3 for h in displays),
                          all(h.count("未含日期待定的采购尾款 75 元") == 3 for h in displays + [gap.content.decode()]),
                          pending=int(cash["pending"]), dated_cost=int(cash["periods"][0]["outgo"]))

    def test_voucher_location_does_not_establish_an_original_in_the_monthly_pack(self):
        self.order = self.new("File")
        self.sign(self.order, "120", 8)
        charge = self.entry(self.order, "实际支出", "4", "Voucher", evidence="Location only",
                            expense_type="货代", expense_budget="5")
        before = self.snapshot()
        payment = self.client.get(self.step_url("payment"))
        r = payment.context["order_review"]
        self.assertEqual((r["cash"], r["variance"], r["incomplete"]), (-4, -1, 0))
        self.assertContains(payment, f'#order-entry-{charge.pk}')
        self.assertContains(payment, f'id="order-entry-{charge.pk}"')
        self.assertContains(payment, "实付 4，预计 5，差额 -1")
        self.assertContains(payment, "Location only")
        report = self.client.get(self.shipping)
        self.assertContains(report, 'value="month_evidence"')
        package = self.client.post(self.shipping, dict(action="month_evidence", month=self.month,
                                                       csrfmiddlewaretoken=self.csrf))
        self.assertEqual(package.status_code, 200)
        with ZipFile(BytesIO(b"".join(package.streaming_content))) as pack:
            bookname = f"tradeloom-{self.month}.xlsx"
            self.assertCountEqual(pack.namelist(), [bookname, "index.txt"])
            index = pack.read("index.txt").decode("utf-8-sig")
            self.assertIn("收支流水 第 2 行　未附　未找到同号原件", index)
            book = load_workbook(BytesIO(pack.read(bookname)), data_only=True)
            self.assertEqual([book["收支流水"][c].value for c in ("B2", "F2", "L2")],
                             ["File", "Voucher", "Location only"])
            book.close()
        self.assertEqual(before, self.snapshot())
        html = report.content.decode()
        self.check_labels("凭证包另附清单和原件" in html, "仅填写凭证位置不会附上原件" in html,
                          originals=0, ledger_row=2, cash=int(r["cash"]))

    def test_invalid_dated_expense_is_excluded_instead_of_claiming_no_records(self):
        self.order = self.new("Invalid")
        self.sign(self.order, "120", 9)
        self.entry(self.order, "实际支出", "NaN", "Bad")
        page, data = self.turnover()
        self.assertEqual((data["excluded"], data["series"][-1]["count"], data["line"]), (1, 0, ""))
        self.assertNotIn("收支净额", dict(data["totals"]))
        self.assertContains(page, "1 笔")
        self.assertNotContains(page, "NaN")
        detail = self.client.get(self.step_url("payment"))
        self.assertTrue(detail.context["payment_issue"])
        self.assertIsNone(detail.context["order_review"])
        self.entry(self.new("Valid"), "客户到账", "20", "Settled")
        mixed, partial = self.turnover()
        self.assertEqual((dict(partial["totals"])["收支净额"], partial["excluded"]), ("20", 1))
        self.assertContains(mixed, 'href="' + self.shipping + '"')
        self.check_labels("暂无记录" in page.content.decode().split("<tbody>")[1].split("</tr>")[0],
                          "暂无可计入的流水" in page.content.decode() and
                          "仅汇总可计入的流水" in mixed.content.decode(),
                          valid_net=dict(partial["totals"])["收支净额"], excluded=partial["excluded"])

    def test_twelve_month_currency_receipts_and_day_90_link_without_cross_owner_cash(self):
        self.order = self.new("Domestic")
        self.sign(self.order, "150", 90)
        self.entry(self.order, "客户到账", "100", "In")
        self.entry(self.order, "客户退款", "1", "Refund")
        self.entry(self.order, "实际支出", "2.625", "Out")
        self.entry(self.new("USD", "USD"), "客户到账", "24", "Foreign")
        self.entry(self.new("Private", owner=self.other_owner), "客户到账", "999", "Secret")
        before = self.snapshot()
        amounts = {}
        for currency, expected in (("CNY", "96.375"), ("USD", "24")):
            page, data = self.turnover(currency)
            self.assertEqual(data["excluded"], 0)
            self.assertEqual(data["series"][-1]["amounts"][-1], expected)
            self.assertEqual(dict(data["totals"])["收支净额"], expected)
            self.assertNotContains(page, "仅汇总可计入的流水")
            amounts[currency] = expected
        page, trial = self.forecast(self.risks)
        self.assertContains(page, self.step_url("payment").replace("&", "&amp;"))
        self.assertEqual([p["income"] for p in trial["periods"]], [0, 0, 51])
        self.assertContains(page, "预计无缺口", count=3)
        detail = self.client.get(self.step_url("payment"))
        self.assertEqual((detail.context["paid"], detail.context["balance"],
                          detail.context["order_review"]["cash"]), (99, 51, Decimal("96.375")))
        self.assertEqual(before, self.snapshot())
        self.observed = dict(net=amounts, received_after_refund=99, day90=51)
