"""M7-01 and M7-02, stock versus sample receipt versus bill and cash evidence."""
from copy import deepcopy
from io import BytesIO
import json
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeAssignment
from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal.trade_logic import state
from . import test_trade_dispatch_cartons as dispatch
from . import test_order_acceptance_evidence as evidence
from .test_trade_handoff import day


class CopyEvidenceTests(dispatch.DispatchCartonTests):
    sample = evidence.OrderAcceptanceEvidenceTests.sample
    file_letter = evidence.OrderAcceptanceEvidenceTests.file_letter
    release = dict(channel="电放", proof="SYN-INTERNAL", confirm="on")

    def observe(self, tag, **details):
        """The offline verifier attaches a read-only result observer."""

    def post(self, tab, **data):
        return self.client.post(self.step_url(tab), dict(
            revision=self.order.revision, csrfmiddlewaretoken=self.csrf) | data)

    def saved(self):
        self.order.refresh_from_db()
        return self.order.revision, list(self.order.steps.order_by('pk').values_list('pk', 'kind', 'details'))

    def rejected(self, tab, **data):
        before = self.saved()
        response = self.post(tab, **data)
        self.assertIn(response.status_code, [200, 403, 409])
        self.assertEqual(self.saved(), before)
        self.assertNotIn('Content-Disposition', response)
        return response

    def ship(self, stage, ref):
        return self.step("ship", stage=stage, day=day(), ref=ref, note="SYN-LOGISTICS")

    def dispatch(self):
        for stage, ref in (("已订舱", "BK-1"), ("已报关", "CU-1"), ("已出运", "SAIL-1")):
            self.ship(stage, ref)

    def money(self, amount, ref, direction="客户到账"):
        return self.step("payment", direction=direction, day=day(), amount=amount, ref=ref, note="SYN-MONEY")

    def month(self):
        response = self.client.post(self.shipping, dict(action="month_book", month=day().isoformat()[:7],
                                                         csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 200)
        self.assertIn('Content-Disposition', response)
        doc = load_workbook(BytesIO(response.content))
        self.addCleanup(doc.close)
        return doc

    def check_historical(self, label, changes):
        if label == "missing-departure":
            self.ship("已订舱", "BK-1")
            self.ship("已报关", "CU-1")
        else:
            self.dispatch()
        if label == "bad-newer-copy":
            self.ship("已交提单副本", "EARLIER-COPY")
        self.money(89, 'IN-1')
        copy = dict(stage="已交提单副本", day=day().isoformat(), ref="BL-1", note="SYN-COPY")
        for k, v in changes.items():
            if v is None:
                del copy[k]
            else:
                copy[k] = v
        # Simulate an already stored incomplete step. The current form rejects these fields.
        self.order.steps.create(kind="ship", actor=self.owner, details=copy)
        before = self.saved()
        snap = state(self.order)
        page = self.client.get(self.step_url("release"))
        self.assertEqual(page.status_code, 200)
        content = page.content.decode()
        held = "提单副本待核对" in content and "暂不可放单" in content
        issues = []
        if label in ("blank-ref", "missing-ref"):
            book = self.month()
            issues = [r[2] for r in book["核对说明"].values if r[1] == "资料缺项"]
            self.assertTrue(any("未填单号" in v for v in issues))
        # Preserve the actual HTTP status for missing-key errors rather than replacing the exception.
        normal = self.client.raise_request_exception
        self.client.raise_request_exception = False
        try:
            response = self.post("release", **self.release)
        finally:
            self.client.raise_request_exception = normal
        after = self.saved()
        count = self.order.steps.filter(kind="release").count()
        self.observe(label, eligible=snap["can_release"], phase=snap["phase"], held=held,
                     export_gaps=issues, status=response.status_code, releases=count, unchanged=before == after)
        self.assertEqual((snap["can_release"], snap["phase"], held, response.status_code, count, before == after),
                         (False, "提单副本待核对", True, 200, 0, True))
        self.assertIsNone(snap["copy_record"])
        self.assertNotContains(page, "已于 ")
        self.assertContains(self.client.get(self.step_url("ship")), "提单副本待核对")
        self.assertEqual(state(self.order)["shipment"], "已交提单副本")

    def test_blank_number_disagrees_with_month_review(self):
        self.check_historical("blank-ref", {"ref": "  "})

    def test_absent_number_cannot_release(self):
        self.check_historical("missing-ref", {"ref": None})

    def test_absent_day_cannot_release(self):
        self.check_historical("missing-day", {"day": None})

    def test_impossible_day_cannot_release(self):
        self.check_historical("bad-day", {"day": "2026-02-30"})

    def test_future_copy_cannot_release(self):
        self.check_historical("future-day", {"day": day(1).isoformat()})

    def test_copy_before_departure_cannot_release(self):
        self.check_historical("before-departure", {"day": day(-1).isoformat()})

    def test_missing_departure_cannot_be_inferred_from_a_copy(self):
        self.check_historical("missing-departure", {})

    def test_bad_newer_copy_does_not_reuse_an_older_reference(self):
        self.check_historical("bad-newer-copy", {"ref": ""})

    def test_released_order_remains_historical_if_later_copy_is_incomplete(self):
        self.dispatch()
        self.ship("已交提单副本", "SIGNED-COPY")
        self.money(89, "IN-1")
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        released = self.step("release", **self.release)
        self.order.steps.create(kind="ship", actor=self.owner, details=dict(
            stage="已交提单副本", day=day().isoformat(), ref="", note="SYN-INCOMPLETE"))
        snapshot = state(self.order)
        self.assertTrue(snapshot["released"])
        self.assertFalse(snapshot["can_release"])
        self.assertEqual(snapshot["phase"], "已登记放单")
        self.rejected("release", **self.release)
        self.assertEqual(self.order.steps.get(kind="release").details, released.details)
        page = self.client.get(self.step_url("release"))
        self.assertContains(page, "SIGNED-COPY")
        self.observe("historical", released=True, current_warning="提单副本待核对" in page.content.decode())
        self.assertContains(page, "提单副本待核对")

    def test_protected_roles_and_single_release(self):
        self.dispatch()
        self.rejected("ship", stage="已交提单副本", day=day(), ref="", note="SYN")
        self.rejected("ship", stage="已交提单副本", day=day(), ref="BL-1", note="")
        self.rejected("ship", stage="已交提单副本", day=day(-1), ref="BL-1", note="SYN")
        self.money(89, "FULL")
        self.rejected("release", **self.release)
        self.ship("已交提单副本", "BL-1")
        self.assertTrue(state(self.order)["can_release"])
        self.rejected("release", **dict(self.release, proof=""))
        self.rejected("release", **dict(self.release, confirm="off"))
        self.rejected("release", **dict(self.release, confirm=["on", "on"]))
        before = self.saved()
        url = self.step_url("release")
        peer, csrf = self.verified_client(self.other_owner)
        worker = get_user_model().objects.create_user(username="synthetic-cash")
        TradeAssignment.objects.create(order=self.order, member=worker, duty="payment")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        task = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=payment"
        self.assertEqual(staff.get(task).status_code, 200)
        packet = dict(self.release, revision=before[0])
        peer_denial = peer.post(url, dict(packet, csrfmiddlewaretoken=csrf))
        worker_denial = staff.post(url, packet)
        self.assertEqual((peer_denial.status_code, worker_denial.status_code), (404, 403))
        self.assertEqual(before, self.saved())
        self.money(1, "REFUND", "客户退款")
        self.rejected("release", revision=before[0], **self.release)
        self.rejected("release", **self.release)
        self.money(1, "RESTORE")
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        record = self.step("release", **self.release)
        self.rejected("release", **self.release)
        self.assertEqual(self.order.steps.filter(kind="release").count(), 1)
        self.assertEqual(record.details["copy_ref"], "BL-1")
        self.observe("roles", worker=worker_denial.status_code, peer=peer_denial.status_code,
                     single_release=1, paid=record.details["paid_at_release"])

    def test_distinct_dispatch_sample_and_finance_history(self):
        parcel = dict(self.sample("A"), sent=day())
        sent = self.step("sample", **parcel)
        self.ship("已订舱", "BK-1")
        transit = dict(action="transit", expected=day(), route="按原计划", tracking_source="SYN-NOTICE", insurance="待确认")
        self.rejected("ship", **transit, arrived=day())
        self.ship("已报关", "CU-1")
        self.ship("已出运", "SAIL-1")
        self.assertFalse(state(self.order)["transit"].get("arrived"))
        self.step("ship", **transit, arrived=day())
        self.assertFalse(state(self.order)["released"])
        self.assertFalse(state(self.order)["can_release"])
        self.rejected("ship", **transit, arrived="")
        receipt = self.step("sample", **parcel, editing=sent.pk, signed=day())
        self.assertEqual(receipt.details["outcome"], "待回访")
        self.assertFalse(state(self.order)["proofs"])
        self.assertFalse(state(self.order)["released"])
        self.ship("已交提单副本", "BL-42")
        self.assertFalse(state(self.order)["can_release"])
        self.money(88, "IN-88")
        self.rejected("release", **self.release)
        self.money(1, "IN-1")
        self.assertTrue(state(self.order)["can_release"])
        self.assertFalse(state(self.order)["released"])
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        saved = self.step("release", **self.release)
        frozen = deepcopy(saved.details)
        outgoing = self.money(1, "R-1", "客户退款")
        incoming = self.money(1, "REPAY")
        pending = state(self.order)
        self.assertEqual((pending["paid"], pending["balance"], len(pending["pending_cash"])), (89, 0, 2))
        self.client, self.csrf = self.verified_client()
        self.assertContains(self.client.get(self.step_url("release")), "放单后流水仍待复核")
        review = dict(action="cash_review", confirmed="on", statement="SYN-CHECK", received_total="89")
        self.rejected("payment", **dict(review, received_total="88"))
        self.rejected("payment", **dict(review, confirmed=["on","on"]))
        check = self.step("payment", **review)
        self.assertEqual(check.details["payments"], [outgoing.pk, incoming.pk])
        self.rejected("payment", **review)
        self.client, self.csrf = self.verified_client()
        self.order.refresh_from_db()
        snap = state(self.order)
        self.assertEqual((snap["phase"], snap["shipment"], snap["released"], snap["can_release"], snap["pending_cash"]),
                         ("已登记放单", "已交提单副本", True, False, []))
        self.assertEqual(self.order.steps.get(kind="release").details, frozen)
        self.assertEqual(snap["transit"]["arrived"], day().isoformat())
        detail = self.client.get(self.step_url("release"))
        self.assertContains(detail, "BL-42")
        self.assertNotContains(detail, "客户已验收")
        self.assertContains(self.client.get(self.step_url("ship")), "已登记实际到港日")
        before = self.saved()
        docs = self.post("documents", action="evidence")
        self.assertEqual(docs.status_code, 200)
        with ZipFile(BytesIO(b"".join(docs.streaming_content))) as z:
            self.assertIsNone(z.testzip())
            ledger = [json.loads(line) for line in z.read("03-原始记录.jsonl").decode("utf-8-sig").splitlines()]
            timeline = z.read("02-操作与凭据.txt").decode("utf-8-sig")
            self.assertNotIn("客户已验收", timeline)
            self.assertIn("BL-42", timeline)
            self.assertIn("SYN-CHECK", timeline)
        self.assertEqual([(r["number"], r["kind"], r["details"]) for r in ledger], before[1])
        book = self.month()
        ship = [r[2:4] for r in list(book["出运凭证索引"].values)[1:]]
        amounts = [r[4] for r in list(book["收支流水"].values)[1:]]
        self.assertEqual(ship, [("已订舱", "BK-1"), ("已报关", "CU-1"), ("已出运", "SAIL-1"), ("已交提单副本", "BL-42")])
        self.assertEqual(sorted(amounts), [1,1,1,88])
        self.assertEqual(list(book["按币种汇总"].values)[1][2:], (90,1,0,89))
        self.assertEqual(before, self.saved())
        self.observe("journey", ship=ship, actual_arrival=True, sample_receipt=receipt.details["outcome"],
                     copy=frozen["copy_ref"], paid_at_release=frozen["paid_at_release"], pending_before_review=2,
                     cash_reviewed=len(check.details["payments"]), pending_after_review=0, monthly=[90,1,0,89],
                     archive_rows=len(ledger), release_history=1)
