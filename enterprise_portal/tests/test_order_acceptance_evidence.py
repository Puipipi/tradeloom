"""Synthetic order records. A sample receipt and an archived letter have different meanings."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal import trade_practice
from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state, validate

from . import test_trade_handoff as flow


class OrderAcceptanceEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.report = self.ops + "?report=samples"

    def sample(self, item):
        swatch = self.step("sample", item=item, sample_id="S1", edition="新制",
                           plate=0, film=0, proof_fee=0, payer="自担")
        return dict(action="parcel", swatches=[swatch.pk], carrier="Demo", tracking="PARCEL-A",
                    sent=flow.day(-4), wait_days=0, postage=10, outcome="待回访")

    def contracted_sample(self):
        flow.TradeHandoffTests.pricing_case(self)
        parcel = self.sample("A")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        return parcel

    def totals(self):
        page = self.client.get(self.report)
        self.assertEqual(page.status_code, 200)
        return dict(page.context["parcel_report"]["totals"])["全部", "全部寄样"]

    def packed_order(self):
        # Seed a small checked order with the application's own practice recipe.
        demo = trade_practice._Example()
        self.order = TradeOrder.objects.create(owner=self.owner, number="QA-ORDER", customer="模拟",
                                              currency="CNY", due=demo.due)

        def post(kind, **fields):
            data = validate(demo, fields, kind, demo.snapshot)
            row = self.order.steps.create(actor=self.owner, kind=kind, details=data)
            demo._rows.append(row)
            demo.snapshot = state(demo)
            return row

        with patch.object(trade_practice, "_Example", return_value=demo), patch.object(demo, "add", post):
            trade_practice.calculation({"qty": "120", "vendor": "2", "margin": "20"}, stage="pack")
        self.assertTrue(state(self.order)["ready"])

    def test_floor_receipt_dispatch_release_and_customer_evidence_reopen_separately(self):
        self.packed_order()
        parcel = dict(self.sample("DEMO"), sent=flow.day())
        worker = get_user_model().objects.create_user(username="qa-floor")
        self.step("assign", member=worker.username, duty="report", method="分配")
        plan = self.order.steps.get(kind="plan")
        move_data = dict(action="floor_move", plan=plan.pk, units=120, zone="成品区", slot="台一",
                         sender="班组", tag="FLOOR-1", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.step_url("report") + "&floor=1", move_data).status_code, 302)
        self.order.refresh_from_db()
        move = self.order.steps.get(kind="floor_move")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        receipt = dict(action="floor_receipt", movement=move.pk, decision="接收", checked=120,
                       receiver="质检", placement="台一", revision=self.order.revision)
        self.assertEqual(staff.post(tasks + "&floor=1", receipt).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.steps.get(kind="floor_receipt").actor_id, worker.pk)
        self.assertFalse(state(self.order)["parcels"])

        dispatch = self.step("sample", **parcel)
        for stage in ("已订舱", "已报关", "已出运", "已交提单副本"):
            self.step("ship", stage=stage, day=flow.day(), ref="SYN", note="模拟")
        self.assertFalse(state(self.order)["can_release"])
        self.step("payment", direction="客户到账", day=flow.day(), amount=state(self.order)["balance"],
                  ref="SYN-FINAL", note="模拟")
        self.assertTrue(state(self.order)["can_release"])
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        self.step("release", channel="电放", proof="模拟放单决定", confirm="on")
        self.assertEqual(self.totals()["signed"], 0)
        self.assertEqual(state(self.order)["phase"], "已登记放单")
        submitted = dict(parcel, editing=dispatch.pk, signed=flow.day(), revision=self.order.revision)
        self.assertEqual(staff.post(tasks, submitted).status_code, 403)
        self.assertEqual(staff.post(self.step_url("sample"), submitted).status_code, 403)
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 1)
        signed = self.step("sample", **parcel, editing=dispatch.pk, signed=flow.day())
        self.assertEqual(signed.actor_id, self.owner.pk)
        self.assertEqual(self.totals()["signed"], 1)
        self.assertEqual(self.totals()["signed_won"], 0)
        self.assertEqual(self.totals()["signed_pending"], 1)
        self.assertFalse(state(self.order)["proofs"])
        self.assertEqual(state(self.order)["phase"], "已登记放单")
        peer, peer_token = self.verified_client(self.other_owner)
        self.assertNotIn(b"PARCEL-A", peer.get(self.report).content)
        peer.post(self.step_url("sample"), dict(submitted, csrfmiddlewaretoken=peer_token))
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 2)
        self.client, self.csrf = self.verified_client()
        self.assertContains(self.client.get(self.step_url("sample")), f"{flow.day()} 签收")
        # A later customer letter neither rewrites receipt history nor reverses release.
        documents = self.step_url("documents")
        for edition, text in enumerate((b"synthetic signed", b"synthetic rejected"), 1):
            original, _ = self.file_letter(documents, edition, text)
            self.assertEqual(staff.get(original).status_code, 403)
        self.client, self.csrf = self.verified_client()
        self.assertEqual((self.totals()["signed"], self.totals()["signed_won"]), (1, 0))
        self.assertEqual(state(self.order)["phase"], "已登记放单")
        returned = self.step("sample", **dict(parcel, editing=signed.pk, outcome="已退回", feedback="模拟退件"))
        self.assertEqual(self.totals()["signed"], 0)
        self.assertContains(self.client.get(self.step_url("sample")), "已退回")
        self.assertEqual([r.pk for r in state(self.order)["parcels"]], [returned.pk])
        signed.refresh_from_db()
        self.assertEqual(signed.details["signed"], str(flow.day()))
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 3)
        self.assertEqual(self.order.steps.filter(kind="release").count(), 1)
        self.assertTrue(state(self.order)["released"])
        self.step("assign", member=worker.username, duty="report", method="撤回")
        self.assertEqual(staff.get(tasks).status_code, 403)
        self.assertEqual(staff.post(tasks + "&floor=1", receipt).status_code, 403)

    def file_letter(self, docs, edition, text):
        # Opaque in-memory header fixtures only. No signature or document rendering.
        content = b"%PDF-1.4\n% " + text + b"\n%%EOF"
        data = dict(action="file_original", category="客户确认与来信", reference="SYN-A",
                    confirm_file="on", attachment=SimpleUploadedFile("synthetic.pdf", content),
                    revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(docs, data).status_code, 302)
        self.order.refresh_from_db()
        row = self.order.steps.last()
        self.assertEqual((row.kind, row.details["edition"], row.actor_id), ("attachment", edition, self.owner.pk))
        return f"{docs}&original={row.pk}", content

    def test_customer_letters_are_versioned_evidence_only(self):
        self.packed_order()
        docs = self.step_url("documents")
        phase = state(self.order)["phase"]
        saved = [self.file_letter(docs, 1, b"synthetic signed"), self.file_letter(docs, 2, b"synthetic rejected")]
        self.client, self.csrf = self.verified_client()
        peer, peer_token = self.verified_client(self.other_owner)
        for route, content in saved:
            original = self.client.get(route)
            self.assertEqual(b"".join(original.streaming_content), content)
            self.assertNotIn("Content-Disposition", peer.get(route))
        foreign = dict(action="file_original", category="客户确认与来信", reference="SYN-A",
                       attachment=SimpleUploadedFile("synthetic.pdf", b"%PDF-1.4\n% peer\n%%EOF"),
                       confirm_file="on", revision=self.order.revision, csrfmiddlewaretoken=peer_token)
        self.assertNotEqual(peer.post(docs, foreign).status_code, 302)
        self.assertEqual(self.order.steps.filter(kind="attachment").count(), 2)
        self.assertEqual(state(self.order)["phase"], phase)
        self.assertFalse(state(self.order)["released"])
        self.assertFalse(state(self.order)["parcels"])
        self.owner.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        self.assertEqual(self.client.get(saved[0][0]).status_code, 403)

    def test_customer_rejection_requires_new_sample_and_preserves_evidence(self):
        flow.TradeHandoffTests.pricing_case(self)
        proof = dict(action="proof", item="A", checkpoint="边线", evidence="模拟客户回复")
        rejected = self.step("sample", **proof, decision="退回整改", version="1", defect="模拟偏差")
        seal = dict(proof, decision="确认封样", location="模拟柜", correction="模拟复验")
        self.step("sample", "这一版已退回", **seal, version="1")
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        newer = self.step("sample", **seal, version="2")
        self.client, self.csrf = self.verified_client()
        self.assertContains(self.client.get(self.step_url("sample")), "确认封样")
        self.assertEqual(state(self.order)["proofs"]["A"].pk, newer.pk)
        self.assertFalse(state(self.order)["proof_pending"])
        self.assertFalse(state(self.order)["released"])
        self.assertEqual(self.order.steps.get(pk=rejected.pk).details["decision"], "退回整改")
        pending = self.step("sample", **proof, decision="待客户确认", version="3")
        self.step("sample", "这条产前样记录已保存", **seal, version="2")
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        self.assertEqual(state(self.order)["proofs"]["A"].pk, pending.pk)

    def test_invalid_historical_signature_does_not_create_receipt_or_follow_up(self):
        parcel = self.contracted_sample()
        self.step("sample", "签收日须在", **parcel, signed=flow.day(-5))
        signed = self.step("sample", **parcel, signed=flow.day(-1))
        for index, invalid in enumerate((str(flow.day(-5)), str(flow.day(1)), "not-a-date", True)):
            self.order.steps.create(actor=self.owner, kind="parcel", details=dict(
                signed.details, tracking=f"BAD-{index}", signed=invalid))
        self.client, self.csrf = self.verified_client()
        totals = self.totals()
        self.assertEqual(totals["signed"], 1, "Invalid dates were counted as customer receipts")
        self.assertEqual((totals["signed_pending"], totals["due"]), (1, 1))
        page = self.client.get(self.step_url("sample"))
        self.assertContains(page, "签收日期待核对", count=4)
        self.assertNotContains(page, "not-a-date 签收")
        self.assertContains(self.client.get(self.report), "签收日期待核对", count=4)
        self.assertFalse(any("BAD-" in alert for alert in state(self.order)["alerts"]))
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 5)

    def test_superseded_contract_does_not_confirm_a_signed_conversion(self):
        parcel = self.contracted_sample()
        row = self.step("sample", **dict(parcel, signed=flow.day(), outcome="已转单", feedback="模拟"))
        self.assertEqual(self.totals()["signed_won"], 1)
        self.order.steps.create(actor=self.owner, kind="contract", details={})
        self.assertFalse(state(self.order)["contract"])
        self.step("sample", "先登记本单合同", **dict(parcel, editing=row.pk, signed=flow.day(),
                                                  outcome="已转单", feedback="模拟"))
        self.client, self.csrf = self.verified_client()
        totals = self.totals()
        self.assertEqual(totals["signed_won"], 0, "Old contract still counted as conversion")
        self.assertEqual((totals["signed"], totals["signed_pending"], totals["won"]), (1, 1, 0))
        for route in (self.report, self.step_url("sample")):
            self.assertContains(self.client.get(route), "转单依据待核对")
        self.assertEqual(self.order.steps.get(pk=row.pk).details["outcome"], "已转单")
