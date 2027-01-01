"""M7-02. No bank, message, customer or carrier action, all requests use the test client."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from io import BytesIO
import json
from zipfile import ZipFile
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import OperationalError, connection, connections
from django.test import TransactionTestCase
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow

day = flow.day


class _Setup:
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    release = dict(channel="电放", proof="SYN-REVIEW", confirm="on")

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SYN-BL", customer="合成客户",
                                               currency="USD", due=day(10))
        self.step("design", item="A", name="模拟带", request="模拟", spec="卷带",
                  color="红", qty=20, per_box=10, sample="样")
        self.contract = self.step("contract", contract="C", amount=100, deposit=30, deposit_date=day(),
                                  balance_date=day(5), terms="收齐放单")
        self.deposit = self.money("DEP", 30)
        self.step("material", item="A", material="MA", category="标准件", spare=0, vendor="模拟",
                  name="A", purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样",
                  unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for move in ("到货验收", "生产领料"):
            self.step("stock", material="MA", movement=move, day=day(), amount=20, bad=0, location="仓", note="模拟")
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=day(),
                         task_sample="样", machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=1, good=20, bad=0, waste=0, used=20)
        self.step("quality", item="A", day=day(), checked=2, defects=0, decision="通过", note="模拟")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net="3.2",
                  gross="4.5", marks="模拟", confirmed_marks="on")
        for stage in ("已订舱", "已报关", "已出运"):
            self.step("ship", stage=stage, day=day(), ref=stage, note="SYN")
        self.url = self.step_url("release")

    def money(self, ref, amount, direction="客户到账", **fields):
        return self.step("payment", direction=direction, day=day(), ref=ref, amount=amount,
                         note="SYN-BANK", **fields)

    def copy(self):
        return self.step("ship", stage="已交提单副本", day=day(), ref="BL-17", note="SYN-COPY")

    def post(self, values, url=None):
        return self.client.post(url or self.url, dict(revision=self.order.revision, csrfmiddlewaretoken=self.csrf) | values)

    def unchanged(self):
        self.order.refresh_from_db()
        return self.order.revision, list(self.order.steps.values_list("pk", "kind", "actor_id", "details"))

    def block(self, data, url=None):
        before = self.unchanged()
        page = self.post(data, url)
        self.assertIn(page.status_code, (200, 403, 409))
        self.assertEqual(before, self.unchanged())
        return page

    def ask(self, copy):
        return dict(action="bl_collection", copy_id=str(copy.pk), requested_on=day(),
                    request_proof="SYN-COLLECT", requested="on")


class BillReleaseTests(_Setup, EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)

    def test_copy_to_collection_records_actual_open_amount_once(self):
        self.block(self.release)
        copy = self.copy()
        ship = self.client.get(self.step_url("ship"))
        self.assertIn(f"?order={self.order.pk}&amp;tab=release#bl_collection", ship.content.decode())
        page = self.client.get(self.url)
        self.assertIn("登记尾款催收", page.content.decode())
        self.assertIn("70 USD", page.content.decode())
        self.assertFalse(page.context["can_release"])
        values = self.ask(copy)
        for fields in (dict(requested="off"), dict(requested=["on", "on"]), dict(request_proof=" "),
                       dict(requested_on=day(-1)), dict(requested_on=day(1)), dict(copy_id=str(copy.pk+1)),
                       dict(revision=self.order.revision-1), dict(amount=1)):
            self.block(values | fields)
        response = self.post(values)
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        record = self.order.steps.get(kind="bl_collection")
        self.assertEqual(record.actor, self.owner)
        self.assertEqual((record.details["copy_id"], record.details["copy_ref"], record.details["currency"],
                          Decimal(record.details["outstanding"])), (copy.pk, "BL-17", "USD", Decimal(70)))
        self.assertContains(self.client.get(response.url), "SYN-COLLECT")
        self.block(values)
        self.block(self.release)
        self.assertEqual(state(self.order)["paid"], 30)
        self.assertFalse(mail.outbox)

    def test_amount_without_independent_bank_evidence_never_unlocks(self):
        self.copy()
        self.money("BAL", 70)
        page = self.client.get(self.url)
        self.assertFalse(page.context["can_release"])
        self.assertNotIn("金额已核齐", page.content.decode())
        self.assertIn("核销", page.content.decode())
        self.assertContains(page, "disabled>保存 · 放单确认")
        self.block(self.release)

    def test_equal_duplicate_historical_bank_entries_never_unlock(self):
        self.copy()
        self.money("BAL", 35)
        self.order.steps.create(actor=self.owner, kind="payment", details=dict(day=str(day()),
                                ref="bal", amount="35", direction="客户到账", note="SYN-duplicate"))
        self.assertEqual(state(self.order)["balance"], 0)
        self.block(self.release)
        self.assertFalse(self.client.get(self.url).context["can_release"])


    def test_future_and_missing_bank_references_cannot_justify_a_release(self):
        self.copy()
        for invalid in (dict(day=str(day(1)), ref="SYN-LATER"), dict(day=str(day()), ref=" ")):
            with self.subTest(invalid=invalid):
                from django.db import transaction
                with transaction.atomic():
                    self.order.steps.create(actor=self.owner, kind="payment", details=dict(
                        invalid, direction="客户到账", amount="70", note="SYN-old"))
                    self.assertEqual(state(self.order)["balance"], 0)
                    self.assertFalse(self.client.get(self.url).context["can_release"])
                    self.block(self.release)
                    transaction.set_rollback(True)

    def reviewer(self):
        self.reviewer_account = get_user_model().objects.create_user(username="synthetic-reconciler")
        self.step("assign", member=self.reviewer_account.username, duty="reconcile", method="分配")
        self.worker = EmailVerifiedClient(enforce_csrf_checks=True)
        self.worker.force_login(self.reviewer_account)
        self.work = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=reconcile"
        self.assertEqual(self.worker.get(self.work).status_code, 200)

    def verify(self, row, decision="verify"):
        previous = self.order.revision
        result = self.worker.post(self.work, dict(action="finance_review", revision=previous,
            payment_id=row.pk, checked_amount=row.details["amount"] if decision == "verify" else "",
            decision=decision, reason="SYN-checked", confirmed="on",
            csrfmiddlewaretoken=self.worker.cookies["csrftoken"].value))
        self.assertEqual(result.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, previous+1)
        record = self.order.steps.last()
        self.assertEqual((record.kind, record.details["payment_id"], record.actor),
                         ("finance_review", row.pk, self.reviewer_account))
        return record

    def test_acquired_bill_must_match_copy_even_after_receipt_verification(self):
        self.reviewer()
        self.verify(self.deposit)
        payment = self.money("REST", "70")
        self.verify(payment)
        self.copy()
        self.order.steps.create(actor=self.owner, kind="export_event",
            details={"event":"bill", "reference":"OTHER-BL", "day":day().isoformat(), "label":"取得提单", "note":"合成记录"})
        self.assertEqual(state(self.order)["phase"], "提单号待核对")
        page = self.client.get(self.url)
        self.assertFalse(page.context["can_release"])
        self.assertContains(page, "取得的提单号与交副本记录不一致")
        for channel in ("寄正本", "电放"):
            self.block(self.release | {"channel":channel})
        self.order.steps.create(actor=self.owner, kind="export_event",
            details={"event":"bill", "reference":"BL-17", "day":day().isoformat(), "label":"更正提单", "note":"合成记录"})
        self.assertEqual(state(self.order)["phase"], "待放单")
        self.assertTrue(self.client.get(self.url).context["can_release"])

    def test_telex_only_after_verified_balance_and_human_decision(self):
        self.reviewer()
        self.verify(self.deposit)
        copy = self.copy()
        request = self.ask(copy)
        self.assertEqual(self.post(request).status_code, 302)
        self.order.refresh_from_db()
        collection = self.order.steps.get(kind="bl_collection")
        part = self.money("PART", "69.999999")
        self.verify(part)
        self.block(self.release)
        self.assertEqual(state(self.order)["balance"], Decimal("0.000001"))
        rest = self.money("REST", "0.000001")
        self.block(self.release)
        self.verify(rest)
        self.money("BOX", 4, "实际支出")
        page = self.client.get(self.url)
        self.assertTrue(page.context["can_release"])
        self.assertContains(page, "已逐笔核对银行实际到账和退款")
        self.assertContains(page, f'?order={self.order.pk}&amp;tab=reconcile')
        self.assertContains(page, "SYN-COLLECT")
        self.assertNotContains(page, "凭证 BOX")
        for bad in (dict(confirm=""), dict(confirm=["on","on"]), dict(channel=["寄正本","电放"]),
                    dict(proof=""), dict(channel="提单副本"), dict(paid_at_release=100),
                    dict(confirm="off"), dict(revision=self.order.revision-1)):
            self.block(self.release | bad)
        for suffix in ("&tab=release", f"&order={self.order.pk}"):
            self.block(self.release, self.url+suffix)
        before = self.order.revision
        self.verify(rest, "withdraw")
        self.assertEqual(state(self.order)["phase"], "待逐笔核销")
        self.assertFalse(self.client.get(self.url).context["can_release"])
        self.block(self.release | dict(revision=before))
        self.block(self.release)
        restored = self.verify(rest)
        review = dict(action="bank_review", buyer_name="买方", buyer_country="中国", paying_bank="合成甲",
                      paying_country="中国", receiving_bank="合成乙", receiving_country="中国",
                      source_version="SYN-V1", checked_on=day(), decision="暂缓放单", bank_note="SYN-HOLD")
        self.step("release", **review)
        self.block(self.release)
        self.step("release", **dict(review, decision="已人工复核", confirmed_review="on"))
        revision = self.order.revision
        saved = self.step("release", **self.release)
        frozen = deepcopy(saved.details)
        self.assertEqual((saved.actor, frozen["channel"], frozen["copy_ref"], frozen["copy_id"],
                          frozen["collection_id"], frozen["reviewed_revision"], frozen["contract_id"]),
                         (self.owner, "电放", "BL-17", copy.pk, collection.pk, revision, self.contract.pk))
        self.assertEqual(Decimal(frozen["paid_at_release"]), 100)
        self.assertEqual(frozen["bank_entries"][-1]["review_id"], restored.pk)
        self.assertEqual([x["payment_id"] for x in frozen["bank_entries"]],[self.deposit.pk,part.pk,rest.pk])
        self.block(self.release)
        self.block(request)
        self.money("RETURN", "1", "客户退款")
        self.client, self.csrf = self.verified_client()
        history = self.client.get(self.url)
        self.assertContains(history, "放单时核对的银行流水")
        self.assertContains(history, "凭证 REST")
        self.assertNotContains(history, "凭证 RETURN")
        self.assertContains(history, "放单后账款有变化")
        self.assertContains(history, "SYN-REVIEW")
        self.assertEqual(self.order.steps.get(kind="release").details, frozen)
        before = self.unchanged()
        export = self.post(dict(action="evidence"), self.step_url("documents"))
        self.assertEqual(export.status_code, 200)
        with ZipFile(BytesIO(b"".join(export.streaming_content))) as bundle:
            self.assertIsNone(bundle.testzip())
            timeline = bundle.read("02-操作与凭据.txt").decode("utf-8-sig")
            self.assertIn("SYN-COLLECT", timeline)
            self.assertIn("SYN-REVIEW", timeline)
            records = [json.loads(line) for line in bundle.read("03-原始记录.jsonl").splitlines()]
            [decision] = [r for r in records if r["kind"] == "release"]
            self.assertEqual(decision["details"], frozen)
            self.assertEqual(decision["actor"], self.owner.pk)
            by_number = {r["number"]: r for r in records}
            self.assertEqual(by_number[frozen["copy_id"]]["details"]["stage"], "已交提单副本")
            self.assertEqual(by_number[frozen["collection_id"]]["details"], collection.details)
            for item in frozen["bank_entries"]:
                check = by_number[item["review_id"]]
                self.assertEqual(check["actor"], self.reviewer_account.pk)
                self.assertEqual(check["details"]["payment_id"], item["payment_id"])
                self.assertEqual(check["details"]["decision"], "verify")
        self.assertEqual(before, self.unchanged())
        self.assertFalse(mail.outbox)

    def test_prepayment_is_not_a_collection_and_original_is_a_single_choice(self):
        self.reviewer()
        rest = self.money("BALANCE", 70, receipt_total=90)
        self.verify(self.deposit)
        self.verify(rest)
        self.block(self.release)
        copy = self.copy()
        page = self.client.get(self.url)
        self.assertContains(page, "无须补填未发生的催收")
        self.block(self.ask(copy))
        self.assertFalse(self.order.steps.filter(kind="bl_collection").exists())
        self.assertTrue(page.context["can_release"])
        record = self.step("release", channel="寄正本", proof="SYN-ORIGINAL", confirm="on")
        self.assertEqual(record.details["channel"], "寄正本")
        self.assertIsNone(record.details["collection_id"])
        self.assertEqual(Decimal(record.details["paid_at_release"]), 100)
        self.block(self.release)
        self.assertEqual(self.order.steps.filter(kind="release").count(), 1)
        self.assertFalse(mail.outbox)

    def test_owner_only_and_unavailable_or_mismatched_rechecks(self):
        from enterprise_portal.trade_reconciliation import finance_state
        self.reviewer()
        copy = self.copy()
        peer, csrf = self.verified_client(self.other_owner)
        for client, token, code in [(peer, csrf, 404), (self.worker, self.worker.cookies["csrftoken"].value, 403)]:
            current = self.unchanged()
            for data in (self.ask(copy), self.release):
                denied = client.post(self.url, dict(data, csrfmiddlewaretoken=token, revision=self.order.revision))
                self.assertEqual(denied.status_code, code)
                self.assertNotIn("BL-17", denied.content.decode())
            self.assertEqual(current, self.unchanged())
        rest = self.money("BALANCE", 70)
        self.verify(self.deposit)
        self.verify(rest)
        real = finance_state(self.order, user=self.owner)
        self.assertTrue(real["ar"]["cleared"])
        self.assertTrue(self.client.get(self.url).context["can_release"])
        path = "enterprise_portal.trade_bl_release._finance"
        for exception in (ImportError("synthetic"), OperationalError("synthetic")):
            with patch(path, side_effect=exception):
                page = self.block(self.release)
                self.assertContains(page, "暂时无法核实")
                self.assertFalse(page.context["can_release"])
                self.assertFalse(page.context["form"]["confirm"].value())
        for patch_data in (dict(order_id=str(self.other_owner.pk)), dict(currency="CNY"),
                           dict(revision=self.order.revision-1), dict(payments=[]),
                           dict(payments=real["payments"][:1]*2), dict(ar={}),
                           dict(ar=dict(real["ar"], cleared=False))):
            with patch(path, return_value=real | patch_data):
                self.block(self.release)
        # A successful GET is insufficient. Fail the first read during a new POST, while locked.
        with patch(path, side_effect=[OperationalError("during commit"),real]) as read:
            failure = self.block(self.release)
            self.assertEqual(read.call_count, 1)
            self.assertFalse(failure.context["can_release"])
            self.assertContains(failure,"暂时无法核实")
            self.assertFalse(failure.context["form"]["confirm"].value())
        self.assertFalse(mail.outbox)



class CompetingReleaseTests(_Setup, TransactionTestCase):
    reviewer = BillReleaseTests.reviewer
    verify = BillReleaseTests.verify

    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("syn-release-race")
        super().setUp()

    def test_two_competing_decisions_leave_one_release(self):
        self.assertTrue(connection.features.has_select_for_update)
        self.reviewer()
        self.copy()
        rest = self.money("BAL", 70)
        self.verify(self.deposit)
        self.verify(rest)
        self.assertTrue(self.client.get(self.url).context["can_release"])
        actors = [(self.verified_client(), channel) for channel in ("寄正本", "电放")]
        revision = self.order.revision
        gate = Barrier(2, timeout=20)

        def save(settings):
            (client, csrf), channel = settings
            def meet(execute, sql, params, many, context):
                if "FOR UPDATE" in sql and self.order._meta.db_table in sql:
                    gate.wait()
                return execute(sql, params, many, context)
            try:
                with connection.execute_wrapper(meet):
                    response = client.post(self.url, dict(channel=channel, csrfmiddlewaretoken=csrf,
                        revision=revision, proof="SYN-" + channel, confirm="on"))
                return channel, response.status_code, response.content.decode()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, actors))
        self.assertEqual(sorted(status for _, status, _ in results), [200, 302])
        saved = self.order.steps.get(kind="release")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision+1)
        for channel, status, html in results:
            if status == 302:
                self.assertEqual(saved.details["channel"], channel)
                self.assertEqual(saved.details["proof"], "SYN-" + channel)
            else:
                self.assertIn("本单已更新", html)
                self.assertNotIn("保存 · 放单确认", html)
        self.assertFalse(mail.outbox)
