"""Synthetic, owner-only order reviews reconciled with the monthly workbook."""
from io import BytesIO
import re

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_order_review import order_review
from . import test_freight_readback as freight
from . import test_trade_actuals as actual
from . import test_trade_order_review as review


class FreightBasisTests(EmailVerifiedTestCase):
    base = review.OrderReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step = base.step
    step_url = base.step_url
    fields = actual.ActualReviewTests.fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def signed(self, number, owner=None):
        order = TradeOrder.objects.create(owner=owner or self.owner, number=number, currency="USD",
                                          customer="Fixture", due=review.day(10))
        order.steps.create(kind="contract", actor=order.owner, details={
            "amount": "100", "contract": number, "balance_date": str(review.day(10)),
            "deposit": "0", "terms": "Synthetic"})
        return order

    def row(self, order, amount, ref="F-10", direction="实际支出", **changes):
        data = dict(day="2026-03-16", ref=ref, amount=str(amount), direction=direction, note="Fixture")
        if direction == "实际支出":
            data.update(expense_type="货代", evidence="Voucher-index", container_no="Box")
        return order.steps.create(kind="payment", actor=order.owner, details={**data, **changes})

    def snapshot(self):
        return (list(TradeOrder.objects.order_by("pk").values_list("pk", "revision")),
                list(TradeStep.objects.order_by("pk").values_list("pk", "details")))

    def read(self, order, tab="payment"):
        self.order = order
        url = self.step_url(tab)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        section = page.content.decode().split('id="order-review"', 1)[1].split("</section>", 1)[0]
        self.assertIn("收支净额不是实际利润", section)
        self.assertNotIn("actual_result", page.context)
        return page.context["order_review"], section

    def export(self):
        page = self.client.post(self.shipping, dict(month="2026-03", action="month_book",
                                                    csrfmiddlewaretoken=self.csrf))
        self.assertEqual(page.status_code, 200)
        book = load_workbook(BytesIO(page.content), data_only=True)
        data = {sheet.title: list(sheet.values)[1:] for sheet in book}
        book.close()
        self.assertTrue(any("净额不能当作订单利润" in line[2] for line in data["核对说明"]))
        return data

    def item(self, section, row):
        part = section.split(f'#order-entry-{row.pk}">', 1)[1].split("</p>", 1)[0]
        return re.sub("<[^>]+>", "", part).strip()

    def test_shared_reference_budget_and_cash_remain_order_scoped(self):
        a, b = self.signed("A"), self.signed("B")
        self.row(a, 45, "R1", "客户到账")
        self.row(a, 65, "R2", "客户到账")
        self.row(a, 10, "RF", "客户退款")
        first = self.row(a, 4, expense_budget="5", expense_lines="1 拖车\n3 货代")
        self.row(b, 100, "R3", "客户到账")
        second = self.row(b, 6, evidence="")
        self.row(self.signed("PRIVATE", self.other_owner), 99)
        before = self.snapshot()
        data = self.export()
        self.assertEqual(data["按币种汇总"], [("2026-03", "USD", 210, 10, 10, 190)])
        self.assertEqual(data["支出预算核对"], [("2026-03", "USD", "货代", 2, 10, 1, 6, 4, 5, -1, "部分已填")])
        lines = [(i, r) for i, r in enumerate(data["收支流水"], 2) if r[5] == "F-10"]
        self.assertEqual({(r[1], r[4], r[8]) for _, r in lines}, {("A", 4, 5), ("B", 6, None)})
        missing = next(i for i, r in lines if r[1] == "B")
        self.assertTrue(any(r[4:7] == ("B", "收支流水", missing) and "凭证位置" in r[2]
                            for r in data["核对说明"]))
        notices = []
        for tab in ("cost", "payment"):
            x, one = self.read(a, tab)
            y, two = self.read(b, tab)
            self.assertEqual((x["received"], x["refunds"], x["cash"], y["cash"]), (110, 10, 96, 94))
            self.assertEqual((x["budget"], x["comparable"], x["variance"], y["variance"]), (5, 4, -1, None))
            self.assertEqual((x["missing_notes"], y["missing_notes"], y["unpriced"]), (0, 1, 6))
            self.assertIn("实付 4，预计 5，差额 -1", self.item(one, first))
            self.assertIn("实付 6，未填预计", self.item(two, second))
            self.assertNotIn(f"#order-entry-{second.pk}", one)
            self.assertIn(f'?order={b.pk}&amp;tab=payment#order-entry-{second.pk}', two)
            self.assertNotIn(f"#order-entry-{first.pk}", two)
            self.assertNotIn("待核对凭证位置", self.item(one, first))
            notices.append("待核对凭证位置" in self.item(two, second))
        self.assertEqual(before, self.snapshot())
        self.observed = dict(cash=[int(x["cash"]), int(y["cash"])], totals=data["按币种汇总"],
                             comparison=data["支出预算核对"], row_warning=notices)
        self.assertEqual(notices, [True, True], "inline evidence warning absent")
        self.assertEqual((x["incomplete"], y["incomplete"]), (0, 1))
        self.assertIn("预计是原预算，不另计入实付", one)
        self.assertContains(self.client.get(self.step_url("payment")), f'id="order-entry-{second.pk}"')
        self.assertNotIn("核对资料不全", one)
        self.assertIn("1 笔支出的核对资料不全，已计入实付", two)

    def test_missing_reference_or_note_never_inherits_another_voucher(self):
        order = self.signed("History")
        blank = self.row(order, 2, ref="   ", note=" ", expense_budget="0")
        complete = self.row(order, 7, ref="OK", expense_budget="7")
        note = self.row(order, 3, ref="NOTE", note="", evidence="   ")
        before = self.snapshot()
        snapshot = state(order)
        with self.assertNumQueries(0):
            direct = order_review(order, snapshot, None)
        data = self.export()
        issues = [row[2] for row in data["核对说明"] if row[1] == "资料缺项"]
        self.assertCountEqual(issues, ["未填流水或凭证号、用途和核对依据", "未填用途和核对依据、凭证位置"])
        r, html = self.read(order)
        self.assertEqual(r, direct)
        self.assertEqual((r["cash"], r["budget"], r["comparable"], r["variance"], r["unpriced"]),
                         (-12, 7, 9, 2, 3))
        self.assertIn("实付 2，预计 0，差额 2", self.item(html, blank))
        self.assertNotIn("待核对", self.item(html, complete))
        self.assertNotIn("Voucher-index", html)
        self.assertEqual(before, self.snapshot())
        flags = ["未填编号" in self.item(html, blank),
                 "待核对流水或凭证号、用途和核对依据" in self.item(html, blank),
                 "待核对用途和核对依据、凭证位置" in self.item(html, note)]
        self.observed = dict(issues=sorted(issues), cash=int(r["cash"]), row_warning=flags)
        self.assertEqual(flags, [True] * 3, "inline evidence warning absent")
        self.assertEqual((r["incomplete"], r["missing_notes"]), (2, 1))
        self.assertIn("2 笔支出的核对资料不全，已计入实付", html)
        self.assertIn("其中 1 笔支出未填凭证位置", html)

    def test_apparent_double_entry_remains_unresolved_without_allocation_evidence(self):
        a, b = self.signed("X"), self.signed("Y")
        for order in (a, b):
            self.row(order, 10, evidence="", expense_budget="10")
        before = self.snapshot()
        data = self.export()
        self.assertEqual(data["按币种汇总"], [("2026-03", "USD", 0, 0, 20, -20)])
        self.assertEqual(data["支出预算核对"][0][7:10], (20, 20, 0))
        flags = []
        for order in (a, b):
            r, html = self.read(order)
            self.assertEqual((r["cash"], r["variance"], len(r["expenses"])), (-10, 0, 1))
            self.assertIn("实付减预计 0", html)
            flags.append("仅凭相同编号无法判断是否重复分摊" in html)
        self.assertEqual(before, self.snapshot())
        self.observed = dict(recorded=data["按币种汇总"], row_warning=flags)
        self.assertEqual(flags, [True, True], "inline evidence warning absent")

    def test_manual_settlement_needs_its_own_basis_and_never_adds_ledger_expenses(self):
        a, b = self.signed("A"), self.signed("B")
        for order, amount in ((a, 4), (b, 6)):
            self.row(order, 100, order.number, "客户到账")
            self.row(order, amount)
        before = self.snapshot()
        diffs = []
        for self.order, freight, difference in ((a, 28, 265), (b, 42, 251)):
            url = self.step_url("payment")
            # Supplied CNY shares in a read-only trial. No split or exchange rate inferred from USD rows.
            fields = self.fields(freight=str(freight), expense_basis="F-10/" + self.order.number,
                                 budget="440", budget_basis="BUD", planned_fx="6.8")
            for missing in ({"expense_basis":" "}, {"verified":""}, {"freight":""}, {"budget_basis":""}):
                denied = self.client.post(url, {**fields, **missing})
                self.assertTrue(denied.context["actual_form"].errors)
                self.assertNotIn("actual_result", denied.context)
            page = self.client.post(url, fields)
            self.assertContains(page, "不是会计净利润")
            result = page.context["actual_result"]
            self.assertEqual(result, dict(gross=700, fx=7, bank=7, cost=407 + freight, difference=difference,
                                          fx_delta=20, cost_delta=407 + freight - 440))
            diffs.append(int(result["difference"]))
            self.assertNotIn("actual_result", self.client.get(url).context)
        self.assertEqual(before, self.snapshot())
        self.observed = dict(cny_difference=diffs)

    def test_unsettled_quote_and_invalid_payment_cannot_substitute_for_cash(self):
        order = self.signed("OPEN")
        self.order = order
        offer = freight.FreightReadbackTests.quote(self, "Fixture", 35)
        table = self.client.get(self.step_url("ship")).context["freight_table"]
        self.assertEqual((table[0]["offers"][0]["pk"], table[0]["offers"][0]["amount"]), (offer.pk, 70))
        before = self.snapshot()
        r, html = self.read(order)
        self.assertIsNone(r["cash"])
        self.assertEqual(r["expenses"], [])
        self.assertContains(self.client.get(self.step_url("payment")), "暂无实付记录，成本仍待核实")
        self.assertNotIn("实付 70", html)
        self.assertEqual(before, self.snapshot())
        self.row(order, "NaN")
        page = self.client.get(self.step_url("payment"))
        self.assertTrue(page.context["payment_issue"])
        self.assertIsNone(page.context["order_review"])
        self.assertNotIn("actual_result", page.context)
        self.observed = dict(quote_cny=int(table[0]["offers"][0]["amount"]), cash=r["cash"],
                             blocked=bool(page.context["payment_issue"]))
