"""Synthetic purchase and receipt papers. Reviewing a sheet never accepts stock."""
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class StockPaperReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    pricing_case = flow.TradeHandoffTests.pricing_case
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.pricing_case()
        self.material(1)
        self.material(2)

    def material(self, i):
        self.step("material", item="A", material=f"M{i}", category="标准件", spare=0, vendor="甲厂",
                  name=f"带{i}", purchase="P", tax="含税", arrival=flow.day(), sequence=i,
                  checks="对样", unit="码", unit_price=2, usage=1)

    def url(self, kind):
        return self.step_url("documents") + "&kind=" + kind

    def submit(self, kind, **fields):
        response = self.client.post(self.url(kind), dict(fields, revision=self.order.revision,
                                                         csrfmiddlewaretoken=self.csrf))
        self.order.refresh_from_db()
        self.assertEqual(response.status_code, 302, response.context and response.context.get("warning"))

    def sheet(self, kind, batch, *lines):
        self.submit(kind, action="read", batch=batch, pasted="\n".join(("物料编号\t数量\t单位", *lines)))
        return sorted(row["pk"] for row in self.client.get(self.url(kind)).context["pending"] if row["batch"] == batch)

    def test_excess_and_missing_line_visible_before_and_after_paper_confirmation(self):
        for pk in self.sheet("purchase", "PO-1", "M1\t100\t码", "M2\t100\t码"):
            self.submit("purchase", action="confirm", source=pk)
        receipt, = self.sheet("receipt", "IN-1", "带1\t101\t码")
        self.assertContains(self.client.get(self.url("receipt")), "入库表多 1 码")
        self.submit("receipt", action="confirm", source=receipt)
        history = list(self.order.steps.values_list("kind", "details"))
        for kind in ("purchase", "receipt"):
            page = self.client.get(self.url(kind))
            self.assertContains(page, "入库表多 1 码")
            self.assertContains(page, "入库表未匹配")
            self.assertContains(page, "PO-1 第 3 行")
            self.assertContains(page, "M2")
            self.assertContains(page, "不代表验收")
        self.assertEqual(list(self.order.steps.values_list("kind", "details")), history)
        self.assertFalse(self.order.steps.filter(kind__in=("stock", "payment", "payable")).exists())

    def test_partial_split_only_totals_distinct_explicit_sheets_and_rejects_stale_ids(self):
        plan, = self.sheet("purchase", "P", "M1\t100\t码")
        first, = self.sheet("receipt", "R1", "M1\t40.25\t码")
        self.assertContains(self.client.get(self.url("receipt")), "入库表少 59.75 码")
        second, = self.sheet("receipt", "R2", "M1\t59.75\t码")
        url = self.url("receipt")
        self.assertContains(self.client.get(url), 'name="receipt_sheet"')
        self.assertNotContains(self.client.get(url), "两表数量相同")
        selected = f"&plan_sheet={plan}&receipt_sheet={first}&receipt_sheet={second}"
        self.assertContains(self.client.get(url + selected), "两表数量相同")
        for invalid in ("&receipt_sheet=99999999", f"&receipt_sheet={first}", f"&plan_sheet={plan}"):
            self.assertNotContains(self.client.get(url + selected + invalid), "两表数量相同")
        self.submit("receipt", action="skip", source=second)
        self.assertNotContains(self.client.get(url + selected), "入库表少")
        self.assertContains(self.client.get(url), "入库表少 59.75 码")
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url + selected).status_code, 404)

    def test_split_delivery_compares_both_lines_without_rewriting_checked_evidence(self):
        plan, _ = self.sheet("purchase", "P", "M1\t100\t码", "M2\t8\t码")
        initial, _ = self.sheet("receipt", "R1", "M1\t80.000001\t码", "M2\t3\t码")
        self.submit("receipt", action="confirm", source=initial)
        original = self.order.steps.get(kind="paper_check").details
        later, _ = self.sheet("receipt", "R2", "M1\t20\t码", "M2\t4\t码")
        url = self.url("receipt") + f"&plan_sheet={plan}&receipt_sheet={initial}&receipt_sheet={later}"
        page = self.client.get(url)
        self.assertContains(page, "所选入库表合计 100.000001 码")
        self.assertContains(page, "入库表多 0.000001 码")
        self.assertContains(page, "所选入库表合计 7 码")
        self.assertContains(page, "入库表少 1 码")
        self.assertEqual(self.order.steps.get(kind="paper_check").details, original)
        self.assertFalse(self.order.steps.filter(kind__in=("stock", "payment", "payable")).exists())

    def test_unconfirmed_unit_mismatch_and_ambiguous_duplicates_never_get_a_total(self):
        self.sheet("purchase", "P", "M1\t100\t码", "M2\t100\t码")
        self.sheet("receipt", "R", "M1\t101\t米", "M2\t100\t", "带1\t5\t码")
        page = self.client.get(self.url("receipt"))
        self.assertContains(page, "同表物料重复")
        self.assertContains(page, "单位缺失或不同")
        self.assertContains(page, "单位不一致")
        self.assertNotContains(page, "两表数量相同")
        self.assertNotContains(page, "入库表多")

    def test_duplicate_plans_unplanned_line_and_new_material_revision(self):
        one, two = self.sheet("purchase", "P1", "M1\t80\t码", "带1\t20\t码")
        self.submit("purchase", action="confirm", source=one)
        receipt, extra = self.sheet("receipt", "R", "M1\t80\t码", "M2\t10\t码")
        url = self.url("receipt")
        page = self.client.get(url)
        self.assertContains(page, "同表物料重复")
        self.assertContains(page, "采购表未匹配")
        self.assertNotContains(page, "两表数量相同")
        self.submit("purchase", action="skip", source=two)
        self.assertContains(self.client.get(url), "两表数量相同")
        self.material(1)
        self.assertContains(self.client.get(url), "备料版本已变")
        latest, = self.sheet("purchase", "P2", "M1\t80\t码")
        self.assertNotContains(self.client.get(url), "两表数量相同")
        self.assertContains(self.client.get(url + f"&plan_sheet={latest}&receipt_sheet={receipt}"), "两表数量相同")
        self.assertNotContains(self.client.get(self.url("payment")), "采购计划与入库记录对照")
