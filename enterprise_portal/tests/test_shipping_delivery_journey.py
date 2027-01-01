"""Offline owner journeys. Delivery records and trade orders are separate ledgers."""
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from enterprise_portal.models import PurchaseReturn
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from workbench.delivery.storage import DELIVERY_FILES
from workbench.models import Artifact, ArtifactVersion, EventLog, WorkflowStep

from . import test_delivery_versions as catalog
from . import test_order_acceptance_evidence as evidence
from . import test_trade_dispatch_cartons as dispatch
from .test_trade_handoff import day


class ShippingJourneyTests(dispatch.DispatchCartonTests):
    """Reuse the full two-style order and its three dispatch controls."""
    file_letter = evidence.OrderAcceptanceEvidenceTests.file_letter

    def read_delivery(self, phase, released):
        url = reverse("enterprise-assistant-records")
        params = {"kind": "delivery", "key": self.order.number}
        header = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        before = list(self.order.steps.values_list("pk", flat=True))
        response = self.client.get(url, params, **header)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual((body["total"], body["pending_release"]), (1, int(not released)))
        row, = body["orders"]
        self.assertEqual(set(row), {"number", "due", "phase", "shipment", "released",
                                    "delivery_decision", "quote_reference"})
        self.assertEqual(row["delivery_decision"], "proposed")
        self.assertIs(row["quote_reference"], False)
        self.assertEqual((row["number"], row["phase"], row["shipment"], row["released"]),
                         (self.order.number, phase, state(self.order)["shipment"], released))
        self.assertEqual(self.client.get(url, params, HTTP_X_TRADELOOM_REVISION="obsolete").status_code, 403)
        self.assertEqual(self.client.post(url, dict(params, csrfmiddlewaretoken=self.csrf), **header).status_code, 405)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url, params,
            HTTP_X_TRADELOOM_REVISION=ui_policy_snapshot(self.other_owner)["ui_revision"]).json()["orders"], [])
        self.assertEqual(list(self.order.steps.values_list("pk", flat=True)), before)

    def test_comparable_quotes_use_full_cost_without_changing_the_recorded_route(self):
        args = dict(action="freight", quote_ref="SYN", quote_until=day(2),
                    origin_port="港甲", destination_port="港乙", scope="门到港", box_type="40HQ", units=2,
                    sea_currency="USD", sea_rate=7, fuel_cost=50, truck_cost=850, weigh_cost=27,
                    loading_cost=400, customs_cost=500, insurance_cost=100, sail_date=day(1), eta_date=day(10),
                    route_note="模拟可能绕行")
        self.step("ship", forwarder="低运费", sea_cost=200, other_cost=3000, **args)
        self.step("ship", forwarder="低总价", sea_cost=300, other_cost=0, **args)
        page = self.client.get(self.step_url("ship"))
        offers = page.context["freight_table"][0]["offers"]
        self.assertEqual([o["d"]["forwarder"] for o in offers], ["低总价", "低运费"])
        self.assertGreater(offers[1]["gap"], 0)
        self.assertFalse(state(self.order)["transit"])
        self.assertFalse(self.order.steps.filter(kind__in=("ship","payment")).exists())
        self.read_delivery("可安排出运", False)

    def test_versioned_packing_release_refund_complaint_and_archive(self):
        def download(revision):
            return self.client.post(self.step_url("pack"), dict(
                revision=revision, action="packing_book", csrfmiddlewaretoken=self.csrf))

        def marks(revision):
            doc = download(revision)
            self.assertIn(f"-r{revision}.xlsx", doc["Content-Disposition"])
            book = load_workbook(BytesIO(doc.content), read_only=True)
            try:
                self.assertIn(f"R{revision}", book["装箱单"]["A1"].value)
                self.assertEqual(book["正侧唛核对稿"]["B23"].value, "10 EACH")
                return book["装箱单"]["K6"].value
            finally:
                book.close()

        old = self.order.revision
        self.assertEqual(marks(old), 9)
        self.step("pack", item="A", first=11, length=40, width=30, height=20, net="3.2",
                  gross="4.8", tail_net="1.6", tail_gross="2.4", marks="改版甲", confirmed_marks="on")
        stale = download(old)
        self.assertNotIn("Content-Disposition", stale)
        self.assertContains(stale, "本单已更新")
        self.assertEqual(marks(self.order.revision), 9.6)
        self.read_delivery("可安排出运", False)
        ship = dict(day=day(), ref="SYN-BL", note="模拟")
        for stage in ("已订舱", "已报关", "已出运", "已交提单副本"):
            self.step("ship", stage=stage, **ship)
        self.step("ship", "按订舱", stage="已报关", **ship)
        self.assertEqual(self.order.steps.filter(kind="ship").count(), 4)
        self.step("payment", direction="客户到账", day=day(), amount=88, ref="SYN-88", note="模拟")
        release = dict(channel="电放", proof="模拟内部复核", confirm="on")
        self.step("release", "尚未核清", **release)
        self.read_delivery("待核收款", False)
        self.step("payment", direction="客户到账", day=day(), amount=1, ref="SYN-1", note="模拟")
        self.read_delivery("待逐笔核销", False)
        review = dict(action="bank_review", buyer_name="模拟买方", buyer_country="中国", paying_bank="模拟行甲",
                      paying_country="中国", receiving_bank="模拟行乙", receiving_country="中国",
                      source_version="SYN-1", checked_on=day(), decision="暂缓放单", bank_note="模拟人工待查")
        self.step("payment", **review)
        self.step("release", "暂停放单", **release)
        self.read_delivery("待复核收款风险", False)
        review.update(decision="已人工复核", bank_note="模拟人工复核记录")
        self.step("release", "银行意见后再确认", **review)
        self.step("release", confirmed_review="on", **review)
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        self.read_delivery("待放单", False)
        self.step("release", **release)
        self.step("payment", direction="客户退款", day=day(), amount=1, ref="SYN-R", note="模拟退回")
        self.client, self.csrf = self.verified_client()
        self.read_delivery("已登记放单", True)
        self.assertEqual(len(state(self.order)["pending_cash"]), 1)
        complaint = dict(action="complaint", case_no="SYN-13", box=13, reported=day(),
                         contact="模拟", issue="尾箱差异", status="待核实", follow_up=day(), replacement=0, credit=0)
        self.step("pack", "超过本箱实装量", affected=6, **complaint)
        case = self.step("pack", affected=1, **complaint)
        self.assertContains(self.client.get(self.step_url("pack")+f"&case={case.pk}"), "SYN-13")
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 3)
        self.assertEqual(self.order.steps.filter(kind="release").count(), 1)

        docs = self.step_url("documents")
        PurchaseReturn.objects.create(order=self.order, vendor="模拟", purchase="P", contact="模拟",
                                      sent=day(), due=day(1))
        originals = [self.file_letter(docs, i, b"fixture-" + bytes([48+i])) for i in (1, 2)]
        request = dict(action="evidence", originals="on", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        wrong = self.client.post(docs, dict(request, revision=old))
        self.assertNotIn("Content-Disposition", wrong)
        peer, token = self.verified_client(self.other_owner)
        self.assertNotIn("Content-Disposition", peer.post(docs, dict(request, csrfmiddlewaretoken=token)))
        bundle = self.client.post(docs, request)
        with ZipFile(BytesIO(b"".join(bundle.streaming_content))) as archive:
            self.assertEqual(len(archive.namelist()), 5)
            attached = [archive.read(n) for n in archive.namelist() if n.startswith("其他原件/")]
            self.assertCountEqual(attached, [content for _, content in originals])
            self.assertIn("未归档签章文件", archive.read("01-先看这里.txt").decode("utf-8-sig"))
            timeline = archive.read("02-操作与凭据.txt").decode("utf-8-sig")
            self.assertIn("SYN-13", timeline)
            self.assertNotIn("客户已验收", timeline)
            records = [json.loads(line) for line in archive.read("03-原始记录.jsonl").decode().splitlines()]
            self.assertEqual([r["number"] for r in records], list(self.order.steps.values_list("pk", flat=True)))
        self.read_delivery("已登记放单", True)


class DeliveryPaneJourneyTests(EmailVerifiedTestCase):
    fixtures_from = evidence.OrderAcceptanceEvidenceTests
    setUpTestData = classmethod(fixtures_from.setUpTestData.__func__)
    verified_client = fixtures_from.verified_client
    make_workflow = catalog.DeliveryVersionPortalTests.make_workflow

    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(TRADELOOM_ARTIFACT_ROOT=self.root))
        self.client, self.csrf = self.verified_client()
        self.a, self.b = self.make_workflow(), self.make_workflow()
        self.index = reverse("enterprise-delivery-versions")
        self.files = reverse("enterprise-workbench-files")
        self.deliveries = reverse("enterprise-workbench-deliverables")
        self.bytes = {}

    def generation(self, task, attempt, decision):
        # Seed only stored receipts. No media generation, orchestration or external actor.
        step = WorkflowStep.objects.create(task=task, step_key="generate_deliverables",
                                           status="completed", attempt=attempt)
        ids = []
        for kind, filename in DELIVERY_FILES.items():
            artifact, _ = Artifact.objects.get_or_create(task=task, artifact_type=kind,
                defaults={"storage_key": f"{task.pk}-{kind}"})
            artifact.status = "approved" if decision == "approve" else "rejected"
            artifact.current_version = attempt
            artifact.save()
            content = f"{task.pk} {kind} r{attempt}".encode()
            relative = f"{task.pk}/{step.pk}/{filename}"
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            version = ArtifactVersion.objects.create(artifact=artifact, version=attempt, file_path=relative,
                                                    sha256=sha256(content).hexdigest(), status=artifact.status)
            self.bytes[version.pk] = content
            ids.append(version.pk)
        step.output_refs = {"artifact_version_ids": sorted(ids)}
        step.save()
        event = EventLog.objects.create(task=task, event_type="delivery_bundle_reviewed", actor="synthetic",
            payload_summary={"refs": {"generation_step_id": step.pk, "decision": decision,
                "artifact_version_ids": sorted(ids)}})
        return sorted(ids), event

    def fixture(self):
        self.old, _ = self.generation(self.a, 1, "reject")
        self.current, self.event = self.generation(self.a, 2, "approve")
        self.other, _ = self.generation(self.b, 1, "approve")

    def rows(self, route):
        page = self.client.get(route)
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page["Cache-Control"])
        if route == self.index:
            return {v["version_id"]: v for v in page.context["rows"]}
        if route == self.files:
            return {v["id"]: v for v in page.context["file_browser_rows"]}
        return {v["version_id"]: v for a in page.context["artifacts"] for v in a["version_rows"]}

    def test_rejected_history_exact_download_return_and_denied_reads(self):
        self.fixture()
        before = list(EventLog.objects.values_list("pk", "payload_summary"))
        for route in (self.index, self.files, self.deliveries):
            rows = self.rows(route)
            self.assertCountEqual(rows, self.bytes)
            for key, content in self.bytes.items():
                row = rows[key]
                self.assertEqual(row["status_label"], "已驳回" if key in self.old else "已批准")
                response = self.client.get(row["download_url"])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Disposition"], 'attachment; filename="' + row["filename"] + '"')
                self.assertEqual(b"".join(response.streaming_content), content)
        self.client, self.csrf = self.verified_client()
        reopened = self.rows(self.index)
        self.assertCountEqual([k for k, v in reopened.items() if v["approved"]], self.current + self.other)
        row = reopened[self.current[0]]
        self.assertEqual(self.client.get(reverse("enterprise-delivery-download", args=[self.b.pk, self.current[0]])).status_code, 404)
        self.assertEqual(self.client.get(row["download_url"], {"revision": "other"}).status_code, 400)
        self.assertEqual(self.client.get(self.index, {"file": "other"}).status_code, 400)
        denied = EmailVerifiedClient()
        denied.force_login(get_user_model().objects.create_user(username="no-delivery-access"))
        for url in (self.index, self.files, self.deliveries, row["download_url"]):
            reply = denied.get(url)
            self.assertEqual(reply.status_code, 403)
            self.assertNotIn(self.a.pk.encode(), reply.content)
        self.client.logout()
        self.assertEqual(self.client.get(row["download_url"]).status_code, 302)
        self.assertEqual(list(EventLog.objects.values_list("pk", "payload_summary")), before)

    def mismatch(self, route):
        self.fixture()
        self.event.payload_summary["refs"]["artifact_version_ids"] = self.other
        self.event.save()
        self.client, self.csrf = self.verified_client()
        before = list(EventLog.objects.values_list("pk", "payload_summary"))
        standalone = self.rows(self.index)
        self.assertEqual({standalone[k]["status_label"] for k in self.current}, {"版本待核对"})
        rows = self.rows(route)
        self.assertEqual({rows[k]["status_label"] for k in self.other}, {"已批准"})
        self.assertEqual({rows[k]["status_label"] for k in self.old}, {"已驳回"})
        self.assertEqual({rows[k]["status_label"] for k in self.current}, {"版本待核对"},
                         "Mismatched receipt still advertised as approved in the embedded pane")
        self.assertFalse(any(rows[k]["status"] in ("approved","已批准") for k in self.current))
        page = self.client.get(route)
        if route == self.files:
            payload = page.content.decode().split('id="file-browser-rows" type="application/json">', 1)[1].split("</script>", 1)[0]
            self.assertEqual({r["status"] for r in json.loads(payload) if r["id"] in self.current}, {"版本待核对"})
        if route == self.deliveries:
            self.assertContains(page, "版本待核对")
            affected = [a for a in page.context["artifacts"] if a["task"].pk == self.a.pk]
            self.assertEqual(len(affected), 5)
            self.assertTrue(all(a["status_label"] == "版本待核对" and a["status"] != "approved" for a in affected))
            # An older page can show the header for a current version outside its page.
            ArtifactVersion.objects.filter(pk__in=self.old).update(created_at=timezone.now()-timedelta(days=1))
            with patch("enterprise_portal.delivery_versions._LIST_LIMIT", 5):
                older = self.client.get(route, {"versions_page": 3})
                groups = list(older.context["artifacts"])
                self.assertEqual(len(groups), 5)
                self.assertTrue(all(a["status_label"] == "版本待核对" for a in groups))
                self.assertTrue(all(v["status_label"] == "已驳回" for a in groups for v in a["version_rows"]))
        self.assertEqual(list(EventLog.objects.values_list("pk", "payload_summary")), before)
        self.event.payload_summary["refs"]["artifact_version_ids"] = self.current
        self.event.save()
        restored = self.rows(route)
        self.assertEqual({restored[k]["status_label"] for k in self.current}, {"已批准"})

    def test_files_with_foreign_review_receipt(self):
        self.mismatch(self.files)

    def test_deliverables_with_foreign_review_receipt(self):
        self.mismatch(self.deliveries)
