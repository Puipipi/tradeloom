"""Carton evidence must respect receipt order and confirmed production use."""
from io import BytesIO
from zipfile import ZipFile

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_scorecard import performance
from . import test_trade_complaint_trace as cartons
from . import test_trade_handoff as flow


class CartonIssueWindowTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    report = cartons.ComplaintTraceTests.report
    remedy = cartons.ComplaintTraceTests.remedy

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="LOT-TEST", customer="模拟",
                                               currency="CNY", due=flow.day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红",
                  qty=100, per_box=30, sample="样", code="4006381333931", carton_code="5901234123457")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(15), terms="模拟")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟甲厂",
                  name="带", purchase="PO-A", tax="含税", arrival=flow.day(), sequence=1, checks="对样",
                  unit="码", unit_price=2, usage=1)
        self.stock = dict(material="M", day=flow.day(), bad=0, location="仓", note="模拟")

    def receive(self, lot, amount, failed=0):
        return self.step("stock", **self.stock, movement="到货验收", amount=amount, lot=lot, lot_units=20,
                         draw_pct=10, drawn=2, failed=failed, allowed_bad=0, inspection_rule="对样")

    def ship(self, *, both=False, recheck=False, extra=False, late=False):
        work_day = flow.day(-2 if late else 0)
        self.stock["day"] = work_day
        if extra:
            self.step("material", item="A", material="N", category="包装材料", spare=0, vendor="模拟乙厂",
                      name="纸管", purchase="PO-B", tax="含税", arrival=flow.day(), sequence=2, checks="对样",
                      unit="个", unit_price=1, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        first = self.receive("LOT-A", 90 if both else 100)
        if recheck:
            pending = self.receive("LOT-B", 10, failed=1)
        if both:
            second = self.receive("LOT-B", 10)
        self.step("stock", **self.stock, movement="生产领料", amount=100)
        if extra:
            self.stock.update(material="N")
            second = self.receive("LOT-A", 100)
            self.step("stock", **self.stock, movement="生产领料", amount=100)
        elif not both:
            self.stock["day"] = flow.day()
            second = self.receive("LOT-B", 10)
            if late:
                self.step("stock", **self.stock, movement="生产领料", amount=10)
        usage = [("LOT-A", 90), ("LOT-B", 10)] if both else [("LOT-A", 100)]
        self.finish(work_day, usage, extra=extra, late=late)
        return first, pending if recheck else second

    def finish(self, work_day, usage, *, extra=False, late=False):
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=work_day,
                         task_sample="样", machines=1, workers=1, rate=100, sequence=1)
        for lot, count in usage:
            details = dict(usage_material="M", usage_unit="码", usage_lot=lot, usage_confirm="on",
                           usage_other="N|个|LOT-A|100|0" if extra else "") if lot else {}
            self.step("report", plan=plan.pk, day=work_day, operator="班", hours=4, good=count, bad=0,
                      waste=0, used=count, **details)
        self.step("quality", item="A", day=work_day, checked=10, defects=0, decision="通过", note="模拟",
                  scan_code="4006381333931", scan_carton_code="5901234123457")
        self.pack = self.step("pack", item="A", first=1, length=40, width=30, height=20, net=14, gross=16,
                              tail_net=3, tail_gross=4, marks="模拟", confirmed_marks="on")
        for stage in ("已订舱", "已报关", "已出运"):
            self.step("ship", stage=stage, day=flow.day(-1 if late else 0), ref=stage, note="模拟")

    def trace(self, box):
        return self.client.get(self.step_url("pack") + f"&box={box}").context["trace"]

    def test_full_and_tail_cartons_keep_separate_evidence(self):
        first, second = self.ship(both=True)
        for receipt, box, through in ((first, 1, 3), (second, 4, 4)):
            self.step("pack", action="lot_link", box=box, through=through, receipt=receipt.pk, evidence="装箱凭据")
        self.remedy(first, "FIRST")
        self.remedy(second, "SECOND")
        self.report("TAIL", box=4, affected=10)
        self.assertEqual(self.trace(2)["links"][0].details["receipt"], str(first.pk))
        tail = self.trace(4)
        self.assertEqual(tail["mark"]["each"], 10)
        self.assertEqual(len(tail["cases"][0]["sources"]), 1)
        _, source = tail["cases"][0]["sources"][0]
        self.assertEqual((source["ref"], source["received"], source["unit"]), (str(second.pk), 10, "码"))
        claim = source["claim"].details
        self.assertEqual((claim["lot"], claim["issue"], claim["vendor"]), ("LOT-B", "SECOND", "模拟甲厂"))
        fields = dict(revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        sheet = load_workbook(BytesIO(self.client.post(self.step_url("pack"),
                             dict(fields, action="packing_book")).content))
        marks = sheet["正侧唛核对稿"]
        self.assertEqual([marks[cell].value for cell in ("B2", "B7", "B18", "B23")],
                         ["1–3", "30 EACH", "4", "10 EACH"])
        with ZipFile(BytesIO(self.client.post(self.step_url("pack"), dict(fields, action="barcode_zip")).content)) as z:
            self.assertEqual(z.namelist(), ["001-unit-4006381333931.png", "001-carton-5901234123457.png", "条码清单.txt"])

    def test_two_suppliers_reusing_a_lot_code_do_not_share_a_claim(self):
        first, second = self.ship(extra=True)
        self.remedy(first, "FIRST")
        self.remedy(second, "SECOND")
        self.step("pack", action="lot_link", box=4, through=4, receipt=second.pk, evidence="尾箱纸管")
        self.report("TAIL", box=4, affected=1)
        sources = self.trace(4)["cases"][0]["sources"]
        self.assertEqual(len(sources), 1)
        _, entry = sources[0]
        self.assertEqual((entry["ref"], entry["material"], entry["unit"]), (str(second.pk), "N", "个"))
        self.assertEqual(entry["claim"].details["vendor"], "模拟乙厂")
        self.assertEqual(entry["claim"].details["purchase"], "PO-B")
        page = self.client.get(self.step_url("pack") + "&box=4")
        comparison = page.content.decode().split("本箱客诉与收货核对", 1)[1].split("同款工序与质检", 1)[0]
        self.assertIn("模拟乙厂", comparison)
        self.assertNotIn("模拟甲厂", comparison)
        self.assertIn("SECOND", comparison)
        self.assertNotIn("FIRST", comparison)

    def test_later_receipt_is_visible_but_not_selectable(self):
        first, second = self.ship()
        choices = {e["ref"]: e["eligible"] for e in self.trace(4)["incoming"]}
        self.assertEqual(choices, {str(first.pk): True, str(second.pk): False})
        page = self.client.get(self.step_url("pack") + "&box=4")
        select = page.content.decode().split('<select name="receipt"', 1)[1].split("</select>", 1)[0]
        self.assertIn("LOT-A", select)
        self.assertNotIn("LOT-B", select)

    def test_issue_after_actual_dispatch_cannot_support_an_earlier_carton(self):
        first, second = self.ship(late=True)
        choices = {e["ref"]: e["eligible"] for e in self.trace(4)["incoming"]}
        self.assertEqual(choices, {str(first.pk): True, str(second.pk): False})

    def test_direct_link_requires_an_issue_after_acceptance(self):
        _, second = self.ship()
        self.step("pack", "同款已合格", action="lot_link", box=4, through=4, receipt=second.pk, evidence="模拟")
        self.assertFalse(self.order.steps.filter(kind="lot_link").exists())

    def test_reinspection_takes_effect_at_acceptance_not_original_arrival(self):
        _, second = self.ship(recheck=True)
        possible = [r["ref"] for r in self.trace(4)["incoming"] if r["eligible"]]
        self.assertNotIn(str(second.pk), possible)

    def test_legacy_unissued_link_cannot_anchor_complaint_or_supplier_prompt_but_can_be_revoked(self):
        self.check_legacy_link(late=False)

    def test_post_dispatch_issue_does_not_revive_a_supplier_prompt(self):
        self.check_legacy_link(late=True)

    def check_legacy_link(self, *, late):
        _, second = self.ship(late=late)
        self.check_excluded_link(second)

    def check_excluded_link(self, second):
        self.remedy(second, "UNISSUED-CLAIM")
        entry = next(e for e in self.trace(4)["incoming"] if e["ref"] == str(second.pk))
        # Old versions accepted this selection, so preserve its receipt and the saved case for review.
        link = self.order.steps.create(actor=self.owner, kind="lot_link", details=dict(
            pack=self.pack.pk, item="A", receipt=str(second.pk), label=entry["label"],
            box=4, through=4, cancel="", evidence="OLD-EVIDENCE"))
        case = self.order.steps.create(actor=self.owner, kind="complaint", details=dict(
            item="A", pack=self.pack.pk, case_no="OLD", box=4, status="待核实", reported=str(flow.day()),
            follow_up=str(flow.day()), affected=1, issue="OLD-CASE", link_ids=[link.pk]))
        current = TradeOrder.objects.create(owner=self.owner, number="NEXT", customer="模拟",
                                            currency="CNY", due=flow.day(10))
        prompt, = performance(current, ["模拟甲厂"])["模拟甲厂"].followups
        with self.subTest("supplier"):
            self.assertEqual(prompt["boxes"], [])
        with self.subTest("complaint"):
            trace = self.trace(4)
            self.assertTrue(trace["cases"][0]["changed"])
            self.assertFalse(trace["cases"][0]["sources"])
            page = self.client.get(self.step_url("pack") + "&box=4")
            self.assertContains(page, "OLD-EVIDENCE")
            self.assertNotContains(page, "UNISSUED-CLAIM")
            self.assertContains(page, "领料依据不足")
        with self.subTest("new case"):
            self.assertEqual(self.report("NEW", box=4).details["link_ids"], [])
        self.step("pack", action="lot_link", box=4, cancel=link.pk, evidence="核对撤回")
        self.assertEqual(self.trace(4)["links"], [])
        case.refresh_from_db()
        self.assertEqual(case.details["link_ids"], [link.pk])

    def two_receipts(self, *, recheck=False):
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        first = self.receive("LOT-A", 100, failed=int(recheck))
        if recheck:
            self.receive("LOT-A", 100)
        second = self.receive("LOT-B", 10)
        self.step("stock", **self.stock, movement="生产领料", amount=100)
        return first, second

    def test_all_usage_confirmed_elsewhere_withholds_b_and_rejects_direct_link(self):
        _, second = self.two_receipts()
        self.finish(flow.day(), [("LOT-A", 100)])
        page = self.client.get(self.step_url("pack") + "&box=4")
        select = page.content.decode().split('<select name="receipt"', 1)[1].split("</select>", 1)[0]
        self.assertIn("LOT-A", select)
        self.assertContains(page, "LOT-B")
        self.assertFalse(self.trace(4)["links"])
        with self.subTest("picker"):
            self.assertNotIn("LOT-B", select)
        with self.subTest("direct"):
            self.step("pack", "同款已合格", action="lot_link", box=4, through=4, receipt=second.pk, evidence="错选")
            self.assertFalse(self.order.steps.filter(kind="lot_link").exists())

    def test_partial_attribution_does_not_infer_the_remainder(self):
        first, second = self.two_receipts()
        self.finish(flow.day(), [("LOT-A", 90), ("", 10)])
        trace = self.trace(4)
        self.assertEqual({r["ref"] for r in trace["incoming"] if r["eligible"]}, {str(first.pk), str(second.pk)})
        self.assertFalse(trace["links"])
        link = self.step("pack", action="lot_link", box=4, through=4, receipt=second.pk, evidence="另核装箱单")
        self.assertEqual(self.report("TAIL", box=4).details["link_ids"], [link.pk])

    def test_unallocated_input_is_not_a_confirmed_lot(self):
        first, second = self.two_receipts()
        self.finish(flow.day(), [("", 100)])
        trace = self.trace(4)
        self.assertEqual({r["ref"] for r in trace["incoming"] if r["eligible"]}, {str(first.pk), str(second.pk)})
        self.assertFalse(trace["links"])
        self.assertEqual(self.report("TAIL", box=4).details["link_ids"], [])

    def test_reinspection_uses_accepted_row_for_usage_but_stable_ref_for_link(self):
        first, second = self.two_receipts(recheck=True)
        self.finish(flow.day(), [("LOT-A", 100)])
        usage = self.order.steps.get(kind="report").details["usage_rows"][0]
        self.assertNotEqual(usage["receipt"], str(first.pk))
        self.remedy(first, "RECHECKED")
        link = self.step("pack", action="lot_link", box=4, through=4, receipt=first.pk, evidence="复检后装箱")
        self.assertEqual(self.report("TAIL", box=4).details["link_ids"], [link.pk])
        current = TradeOrder.objects.create(owner=self.owner, number="NEXT", customer="模拟",
                                            currency="CNY", due=flow.day(10))
        prompt, = performance(current, ["模拟甲厂"])["模拟甲厂"].followups
        self.assertEqual(prompt["boxes"], [4])
        self.assertEqual([r["ref"] for r in self.trace(4)["incoming"] if r["eligible"]], [str(first.pk)])

    def test_fully_returned_issue_has_no_eligible_receipt(self):
        self.two_receipts()
        self.step("stock", **self.stock, movement="余料退库", amount=100)
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=14, gross=16,
                  tail_net=3, tail_gross=4, marks="模拟", confirmed_marks="on")
        self.assertFalse(any(r["eligible"] for r in self.trace(4)["incoming"]))

    def test_fully_returned_extra_issue_cannot_support_a_conflicting_old_link(self):
        _, second = self.two_receipts()
        self.step("stock", **self.stock, movement="生产领料", amount=10)
        self.step("stock", **self.stock, movement="余料退库", amount=10)
        self.finish(flow.day(), [("LOT-A", 100)])
        self.check_excluded_link(second)

    def test_mixed_old_links_keep_only_consistent_source_and_both_audit_ids(self):
        first, second = self.two_receipts()
        self.finish(flow.day(), [("LOT-A", 100)])
        self.remedy(first, "VALID")
        self.remedy(second, "STALE")
        valid = self.step("pack", action="lot_link", box=4, through=4, receipt=first.pk, evidence="装箱凭据")
        stale = self.order.steps.create(actor=self.owner, kind="lot_link", details=dict(
            pack=self.pack.pk, item="A", receipt=str(second.pk), label="LOT-B",
            box=4, through=4, cancel="", evidence="原有记录"))
        case = self.order.steps.create(actor=self.owner, kind="complaint", details=dict(
            item="A", pack=self.pack.pk, case_no="OLD", box=4, status="待核实", reported=str(flow.day()),
            follow_up=str(flow.day()), affected=1, issue="OLD-CASE", link_ids=[valid.pk, stale.pk]))
        trace = self.trace(4)
        self.assertEqual({r.pk for r in trace["links"]}, {valid.pk, stale.pk})
        self.assertTrue(trace["cases"][0]["changed"])
        self.assertEqual([key for key, _ in trace["cases"][0]["sources"]], [valid.pk])
        self.assertEqual(self.report("NEW", box=4).details["link_ids"], [valid.pk])
        current = TradeOrder.objects.create(owner=self.owner, number="NEXT", customer="模拟",
                                            currency="CNY", due=flow.day(10))
        prompts = performance(current, ["模拟甲厂"])["模拟甲厂"].followups
        self.assertEqual({p["lot"]: p["boxes"] for p in prompts}, {"LOT-A": [], "LOT-B": []})
        self.step("pack", action="lot_link", box=4, cancel=stale.pk, evidence="核对撤回")
        self.assertEqual([r.pk for r in self.trace(4)["links"]], [valid.pk])
        case.refresh_from_db()
        self.assertEqual(case.details["link_ids"], [valid.pk, stale.pk])
