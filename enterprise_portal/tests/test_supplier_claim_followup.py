"""Prior supplier claims are prompts for the owner, never scoring or posting inputs."""
from html import unescape

from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_scorecard import performance
from . import test_trade_complaint_trace as cartons
from . import test_trade_handoff as flow


class SupplierClaimFollowupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    shipment = cartons.ComplaintTraceTests.shipment
    report = cartons.ComplaintTraceTests.report
    remedy = cartons.ComplaintTraceTests.remedy

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = self.current = TradeOrder.objects.create(owner=self.owner, number="CURRENT", customer="模拟",
                                                             due=flow.day(20), currency="CNY")
        self.step("design", item="A", name="花带", request="模拟", spec="卷带", color="蓝", qty=50,
                  per_box=50, sample="样")
        self.vendor = "模拟甲厂"
        self.offer = self.step("offer", item="A", vendor=self.vendor, position="备选", reference="模拟", price=2,
                               unit="码", tax="含税含运", moq=200, need=200, lead=2, quality="稳定", priority="价格",
                               sample_status="passed", delivery_status="possible", capability="模拟试样")
        self.url = self.step_url("offer") + "&performance=1"

    def panel(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        return unescape(page.content.decode().split('<div id="scorecard">')[1].split("<h3>按客户要求比选</h3>")[0])

    def test_open_claim_has_owner_receipt_and_exact_carton_links_without_writes(self):
        receipt, _ = self.shipment("HISTORY-A")
        claim = self.remedy(receipt, "PRIVATE-REMEDY")
        self.report("PRIVATE-BUYER-ISSUE")
        before = list(TradeStep.objects.values_list("pk", "details"))
        text = self.panel()
        self.assertIn("HISTORY-A", text)
        self.assertIn("LOT-1", text)
        self.assertIn("待整改", text)
        self.assertIn("不计入评分", text)
        self.assertNotIn("PRIVATE-", text)
        stock = self.step_url("stock") + f"&claim={receipt.pk}#claim"
        trace = self.step_url("pack") + "&box=22#trace"
        for link in (stock, trace):
            self.assertIn(f'href="{link}"', text)
        self.assertEqual(self.client.get(stock).context["claim_form"]["prior"].value(), str(claim.pk))
        self.assertContains(self.client.get(trace), "PRIVATE-BUYER-ISSUE")
        self.assertEqual(before, list(TradeStep.objects.values_list("pk", "details")))

    def test_latest_claim_and_customer_closure_are_independent(self):
        receipt, _ = self.shipment("LIFECYCLE")
        case = self.report("Never publish the customer narrative")
        self.assertNotIn("收货处理待跟进", self.panel())
        first = self.remedy(receipt, "old")
        pending = self.remedy(receipt, "new", prior=first.pk, status="待追偿", deadline=flow.day(5))
        self.report("resolved", prior=case.pk, status="已结案", outcome="confirmed")
        text = self.panel()
        self.assertIn("待追偿", text)
        self.assertNotIn("待整改", text)
        self.assertIn("没有可单独对应的未结客诉", text)
        self.assertNotIn("box=22#trace", text)
        self.assertEqual(text.count(f"claim={receipt.pk}#claim"), 1)
        closed = self.remedy(receipt, "done", prior=pending.pk, status="已结案", result_note="已核实")
        self.assertNotIn("收货处理待跟进", self.panel())
        self.remedy(receipt, "reopen", prior=closed.pk, status="待复验", change_note="更正")
        self.assertIn("待复验", self.panel())

    def test_replaced_link_needs_new_case_confirmation_even_for_same_receipt(self):
        receipt, link = self.shipment("RECHECK")
        self.remedy(receipt, "check")
        case = self.report("review")
        self.step("pack", action="lot_link", box=22, cancel=link.pk, evidence="待核")
        self.assertNotIn("box=22#trace", self.panel())
        self.step("pack", action="lot_link", box=22, through=22, receipt=receipt.pk, evidence="新凭据")
        text = self.panel()
        self.assertIn(f"claim={receipt.pk}#claim", text)
        self.assertNotIn("box=22#trace", text)
        self.report("reviewed", prior=case.pk)
        self.report("second", case_no="CC-2")
        self.assertEqual(self.panel().count("box=22#trace"), 1)

    def test_multiple_lots_do_not_attribute_a_case_to_one_supplier_claim(self):
        receipt, _ = self.shipment("TWO-LOTS", second_lot=True)
        second = self.order.steps.get(kind="stock", details__lot="LOT-2")
        self.remedy(receipt, "check")
        self.step("pack", action="lot_link", box=22, through=22, receipt=second.pk, evidence="另一批")
        self.report("two lots")
        text = self.panel()
        self.assertIn("收货处理待跟进 · 2", text)
        self.assertIn(f"claim={receipt.pk}#claim", text)
        self.assertIn(f"claim={second.pk}#claim", text)
        self.assertNotIn("box=22#trace", text)
        self.assertEqual(text.count("没有可单独对应的未结客诉"), 2)

    def test_inconsistent_claim_or_unreviewed_order_cannot_supply_a_prompt(self):
        receipt, _ = self.shipment("MISMATCH")
        original = self.remedy(receipt, "check")
        self.assertIn("MISMATCH", self.panel())
        for changes in (dict(lot="OTHER"), dict(item="X"), dict(material="N"),
                        dict(purchase="DIFFERENT"), dict(vendor="近似厂"), dict(status="")):
            self.order.steps.create(actor=self.owner, kind="claim", details=dict(original.details, **changes))
            self.assertNotIn("MISMATCH", self.panel())
        self.order.steps.create(actor=self.owner, kind="claim", details=original.details)
        self.order.steps.create(actor=self.owner, kind="review", details={"decision": "退回"})
        self.assertNotIn("MISMATCH", self.panel())

    def test_other_owner_current_order_and_spelling_never_cross_match(self):
        receipt, _ = self.shipment("OWNER-ONLY")
        self.remedy(receipt, "owner-private")
        mine = self.order
        self.client, self.csrf = self.verified_client(self.other_owner)
        self.owner = self.other_owner
        receipt, _ = self.shipment("PEER-ONLY")
        self.remedy(receipt, "peer-private")
        with self.assertNumQueries(1):
            stats = performance(self.current, [self.vendor, self.vendor + "厂"])
        self.assertTrue(hasattr(stats[self.vendor], "followups"))
        self.assertEqual([r["number"] for r in stats[self.vendor].followups], ["OWNER-ONLY"])
        self.assertFalse(stats[self.vendor + "厂"].followups)
        self.assertFalse(performance(mine, [self.vendor])[self.vendor].followups)
        self.assertNotContains(self.client.get(self.url), "OWNER-ONLY", status_code=404)
        denied = self.ops + f"?order={mine.pk}&tab=stock&claim={receipt.pk}#claim"
        self.assertEqual(self.client.get(denied).status_code, 404)

    def test_open_claim_cannot_change_score_or_create_payments(self):
        receipt, _ = self.shipment("SCORE")
        args = dict(action="compare_suppliers", basis=self.offer.pk, price_weight=1, quality_weight=2,
                    delivery_weight=1, design_weight=0, response_weight=0, csrfmiddlewaretoken=self.csrf,
                    revision=self.current.revision)
        before = self.client.post(self.url, args).context["ranked"]
        self.assertTrue(before["results"])
        self.remedy(receipt, "private", expected=42)
        self.report("complaint")
        count = TradeStep.objects.count()
        page = self.client.post(self.url, args)
        self.assertContains(page, "收货处理待跟进")
        self.assertEqual(page.context["ranked"], before)
        self.assertEqual(TradeStep.objects.count(), count)
        self.assertFalse(TradeStep.objects.filter(kind__in=("payment", "settle")).exists())

    def test_receipt_without_lot_is_labelled_for_manual_review(self):
        flow.TradeHandoffTests.prepare_reports(self)
        receipt = self.order.steps.get(kind="stock", details__movement="到货验收")
        self.remedy(receipt, "legacy")
        with self.assertNumQueries(1):
            stats = performance(self.current, ["模拟工厂"])["模拟工厂"]
        self.assertTrue(hasattr(stats, "followups"))
        prompts = stats.followups
        self.assertEqual(len(prompts), 1)
        self.assertFalse(prompts[0]["lot"])
        self.assertEqual(prompts[0]["boxes"], [])

    def test_incomplete_historical_carton_cannot_break_receipt_review_or_create_a_match(self):
        receipt, link = self.shipment("OLD-EVIDENCE")
        self.remedy(receipt, "receipt")
        self.report("owner review")
        stale = dict(link.details)
        stale.pop("through")
        self.order.steps.create(actor=self.owner, kind="lot_link", details=stale)
        text = self.panel()
        self.assertIn(f"claim={receipt.pk}#claim", text)
        self.assertIn("没有可单独对应的未结客诉", text)
        self.assertNotIn("box=22#trace", text)

    def test_repacked_carton_and_returned_material_do_not_supply_a_live_case(self):
        receipt, link = self.shipment("PACK-CHANGED")
        self.remedy(receipt, "check")
        self.report("case")
        self.assertIn("box=22#trace", self.panel())
        pack = self.order.steps.get(pk=link.details["pack"])
        self.order.steps.create(actor=self.owner, kind="pack", details=pack.details)
        self.assertNotIn("box=22#trace", self.panel())
        receipt, _ = self.shipment("ISSUE-REVERSED")
        self.remedy(receipt, "check")
        self.report("case")
        self.assertEqual(self.panel().count("box=22#trace"), 1)
        issue = self.order.steps.get(kind="stock", details__movement="生产领料")
        self.order.steps.create(actor=self.owner, kind="stock", details=dict(issue.details, movement="余料退库"))
        self.assertNotIn("box=22#trace", self.panel())
