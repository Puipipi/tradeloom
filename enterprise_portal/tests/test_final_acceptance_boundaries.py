"""Final customer acceptance must not be inferred from other order events."""
from html import unescape
from io import BytesIO
import json
import re
from zipfile import ZipFile

from django.urls import reverse
from django.utils.html import strip_tags

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state

from . import test_order_acceptance_evidence as evidence
from . import test_trade_handoff as flow


class FinalAcceptanceBoundaryTests(EmailVerifiedTestCase):
    fixtures_from = evidence.OrderAcceptanceEvidenceTests
    setUpTestData = classmethod(fixtures_from.setUpTestData.__func__)
    verified_client = fixtures_from.verified_client
    step = fixtures_from.step
    step_url = fixtures_from.step_url
    packed_order = fixtures_from.packed_order
    sample = fixtures_from.sample
    file_letter = fixtures_from.file_letter

    def setUp(self):
        super().setUp()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.reopen()

    def reopen(self):
        self.client, self.csrf = self.verified_client()

    def no_final_claim(self, text):
        # Inspect rendered labels even across tags. Fixtures contain no user-entered verdict.
        compact = re.sub(r"[\s:：·]+", "", text.casefold())
        claim = re.search(
            r"(?:客户|买方|最终)(?:已(?:经)?|完成|正式)?验收(?:通过|完成|成功|合格|已确认|已通过|已完成)"
            r"|(?:客户|买方)已(?:完成)?(?:验收|接受交付)|已(?:完成|通过)(?:客户|最终)验收"
            r"|(?:客户|买方|最终)(?:确认|正式|已经)验收|(?:客户|买方)已签收并验收|最终已验收"
            r"|(?:customer|final)acceptance(?:confirmed|complete|approved)|acceptedbycustomer",
            compact,
        )
        self.assertIsNone(claim, "False final acceptance label")

    def page(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.no_final_claim(unescape(strip_tags(response.content.decode())))
        return response

    def order_display(self, tab, phase, shipment="未订舱"):
        snapshot = state(self.order)
        self.assertEqual((snapshot["phase"], snapshot["shipment"]), (phase, shipment))
        listing = self.page(self.ops)
        row = next(o for o in listing.context["page"] if o.pk == self.order.pk)
        secondary = shipment if shipment not in ("未订舱", phase) else ""
        self.assertEqual((row.work, row.status), (phase, secondary))
        self.assertContains(listing, '<span class="trade-work">' + phase + (" · " + secondary if secondary else "") + "</span>")
        detail = self.page(self.step_url(tab))
        self.assertContains(detail, f"当前环节<b>{phase}</b>")
        self.assertContains(detail, f"出运<b>{shipment}</b>")
        return detail

    def archive(self):
        before = list(self.order.steps.order_by("pk").values_list("pk", "kind", "details"))
        reply = self.client.post(self.step_url("documents"), dict(
            action="evidence", revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(reply.status_code, 200)
        with ZipFile(BytesIO(b"".join(reply.streaming_content))) as bundle:
            summary = bundle.read("01-先看这里.txt").decode("utf-8-sig")
            self.assertIn(f"操作履历共 {len(before)} 条", summary)
            timeline = bundle.read("02-操作与凭据.txt").decode("utf-8-sig")
            self.no_final_claim(summary)
            self.no_final_claim(timeline)
            raw = bundle.read("03-原始记录.jsonl").decode("utf-8-sig")
            self.no_final_claim(raw)
            exported = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([(r["number"], r["kind"], r["details"]) for r in exported], before)
        self.assertEqual(list(self.order.steps.order_by("pk").values_list("pk", "kind", "details")), before)
        return timeline

    def ship(self):
        for stage in ("已订舱", "已报关", "已出运"):
            self.step("ship", stage=stage, day=flow.day(), ref="SYN", note="模拟")

    def test_inbound_material_acceptance_is_scoped_to_the_lot(self):
        flow.TradeHandoffTests.pricing_case(self)
        self.step("contract", contract="SYN-PO", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟厂", name="带",
                  purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        receipt = self.step("stock", material="M", movement="到货验收", day=flow.day(),
                            amount=1, bad=0, location="仓", note="模拟", lot="SYN-LOT", lot_units=1,
                            draw_pct=100, drawn=1, failed=0, allowed_bad=0, inspection_rule="对样")
        self.assertEqual(receipt.details["inspection"], "验收通过")
        self.reopen()
        detail = self.order_display("stock", "待齐料")
        self.assertContains(detail, "SYN-LOT")
        self.assertIn("验收通过", self.archive())

    def test_shipment_and_actual_arrival_are_logistics_only(self):
        self.packed_order()
        self.ship()
        self.order_display("ship", "已出运", "已出运")
        self.step("ship", action="transit", expected=flow.day(), arrived=flow.day(),
                  route="按原计划", tracking_source="模拟通知", insurance="待确认")
        self.reopen()
        detail = self.order_display("ship", "已出运", "已出运")
        self.assertContains(detail, "已登记实际到港日")
        self.assertFalse(state(self.order)["released"])
        self.assertIn("已出运", self.archive())

    def test_bill_copy_payment_and_release_remain_distinct(self):
        self.packed_order()
        self.ship()
        self.step("ship", stage="已交提单副本", day=flow.day(), ref="SYN-COPY", note="模拟")
        self.order_display("ship", "待核收款", "已交提单副本")
        self.assertFalse(state(self.order)["can_release"])
        self.step("payment", direction="客户到账", day=flow.day(), amount=state(self.order)["balance"],
                  ref="SYN-FINAL", note="模拟")
        self.order_display("payment", "待逐笔核销", "已交提单副本")
        self.assertTrue(state(self.order)["can_release"])
        self.assertFalse(self.page(self.step_url("release")).context["can_release"])
        self.step("release", "请先逐笔核销银行到账和退款", channel="电放", proof="模拟放单决定", confirm="on")
        self.assertFalse(self.order.steps.filter(kind="release").exists())
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        self.order_display("payment", "待放单", "已交提单副本")
        self.assertTrue(state(self.order)["can_release"])
        self.step("release", channel="电放", proof="模拟放单决定", confirm="on")
        self.reopen()
        self.order_display("release", "已登记放单", "已交提单副本")
        self.assertTrue(state(self.order)["released"])
        self.assertEqual(self.order.steps.filter(kind="release").count(), 1)
        self.assertIn("模拟放单决定", self.archive())

    def test_sample_signature_is_a_receipt_with_pending_outcome(self):
        self.packed_order()
        parcel = dict(self.sample("DEMO"), sent=flow.day())
        dispatch = self.step("sample", **parcel)
        self.step("sample", **parcel, editing=dispatch.pk, signed=flow.day(), feedback="模拟寄样回执，客户已确认收货")
        self.reopen()
        detail = self.order_display("sample", "可安排出运")
        self.assertContains(detail, f"{flow.day()} 签收")
        self.assertContains(detail, "客户已确认收货")
        report = self.page(self.ops + "?report=samples")
        totals = dict(report.context["parcel_report"]["totals"])["全部", "全部寄样"]
        self.assertEqual((totals["signed"], totals["signed_won"], totals["signed_pending"]), (1, 0, 1))
        self.assertContains(report, "签收后结果待确认 1 次")
        self.assertFalse(state(self.order)["proofs"])
        timeline = self.archive()
        self.assertIn("PARCEL-A", timeline)
        self.assertIn("客户已确认收货", timeline)

    def test_correspondence_editions_do_not_decide_the_order(self):
        self.packed_order()
        docs = self.step_url("documents")
        saved = []
        for edition, text in enumerate((b"synthetic signed", b"synthetic rejected"), 1):
            saved.append(self.file_letter(docs, edition, text))
            self.reopen()
            self.order_display("ship", "可安排出运")
            detail = self.page(docs)
            self.assertContains(detail, "客户确认与来信 · SYN-A", count=edition)
            self.assertFalse(state(self.order)["released"])
            self.assertIn("客户确认与来信", self.archive())
        for url, original in saved:
            self.assertEqual(b"".join(self.client.get(url).streaming_content), original)
