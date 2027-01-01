"""Owner-only supplier dates on live purchase detail forms, using synthetic orders."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html import unescape
import re
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import close_old_connections, connections
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.deadlines import summary, today
from enterprise_portal.models import PurchaseReceipt, PurchaseReturn, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state


def day(offset=0):
    return (today() + timedelta(days=offset)).isoformat()


class PurchaseProgressTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("progress-owner")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.order = TradeOrder.objects.create(owner=self.owner, number="EX-57", customer="Synthetic",
                                               due=today() + timedelta(days=8), currency="CNY")
        self.trade = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=material"
        self.home = reverse("enterprise-deadlines")
        self.board = self.home + f"?order={self.order.pk}"
        for item in "AB":
            self.order.steps.create(actor=self.owner, kind="design",
                details={"item": item, "name": item, "qty": 10, "per_box": 5})
        self.first = self.material("A", "M1", arrival=2)
        self.line = self.material("B", "M2", arrival=6)
        self.url = self.board + f"&line={self.line.pk}"
        self.token = self.client.get(self.url).context["csrf_token"]
        self.payload = dict(action="supplier_progress", csrfmiddlewaretoken=str(self.token), order_revision="0",
            progress_line=str(self.line.pk), sample_due=day(-2), production_due=day(), dispatch_due=day(3),
            sample_done="", production_done="", dispatch_done="", progress_note="Synthetic <check>")

    def material(self, item, code, vendor="Mill", po="PO-57", arrival=4):
        return self.order.steps.create(actor=self.owner, kind="material", details={
            "vendor": vendor, "material": code, "purchase": po, "item": item, "usage": 1, "spare": 0,
            "name": "Ribbon", "unit": "米", "unit_price": "12", "arrival": day(arrival)})

    def post(self, **changes):
        return self.client.post(self.url, dict(self.payload, **changes))

    def test_purchase_entry_grouped_lines_overdue_soon_and_arrival_risk(self):
        self.assertContains(self.client.get(self.trade), f'href="{self.board}"')
        self.assertContains(self.client.get(self.board), f'href="{self.board.split(self.home)[1]}&amp;line={self.line.pk}"')
        page = self.client.get(self.url)
        match = re.search(r'<form id="supplier-progress-form" method="post" action="([^"]+)">(.*?)</form>',
                          page.content.decode(), re.S)
        self.assertIsNotNone(match)
        self.assertEqual(unescape(match[1]), self.url + "#supplier-progress")
        for key in self.payload:
            self.assertIn(f'name="{key}"', match[2])
        payload = dict(self.payload)
        payload.update(dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', match[2])))
        page = self.client.post(self.url, payload, follow=True)
        for label in ("打样", "生产", "发货", "逾期 2 天", "今天到期", "还剩 3 天", "M1", "M2",
                      "晚于最早计划到货日", "Synthetic &lt;check&gt;"):
            self.assertContains(page, label)
        self.assertNotContains(page, "Synthetic <check>")
        latest = self.order.steps.get(kind="supplier_progress")
        self.assertEqual(latest.details["lines"], [self.first.pk, self.line.pk])
        from enterprise_portal.trade_evidence import TOPIC_BY_KIND, describe
        self.assertEqual(TOPIC_BY_KIND[latest.kind], "采购与收料")
        text = describe(latest)
        for label in ("供应商履约进度", "采购单号　PO-57", "供应商　Mill",
                      f"物料记录号　{self.first.pk}、{self.line.pk}", "打样截止日", "Synthetic <check>"):
            self.assertIn(label, text)
        self.assertEqual((latest.actor, latest.details["vendor"], latest.details["purchase"]),
                         (self.owner, "Mill", "PO-57"))
        self.assertContains(self.client.get(self.board), "打样逾期 2 天")
        self.assertFalse(PurchaseReturn.objects.exists())
        self.assertEqual(summary(self.owner)["follow"], 0)

    def test_completion_is_manual_and_never_books_receipt_or_clears_shortage(self):
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.post(order_revision="1").status_code, 409)
        page = self.post(order_revision="1", sample_done=day(-1), production_done=day(),
                         dispatch_done=day(), progress_note="Local dispatch confirmation")
        self.assertEqual(page.status_code, 302)
        detail = self.client.get(self.url)
        self.assertContains(detail, "逾期完成")
        self.assertContains(detail, "已完成")
        self.assertNotContains(self.client.get(self.board), "打样逾期 2 天")
        self.assertContains(self.client.get(self.board), "已登记阶段均已完成")
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.filter(kind="supplier_progress").count()), (2, 2))
        self.assertEqual([row.shortage for row in state(self.order)["materials"].values()], [10, 10])
        self.assertFalse(PurchaseReceipt.objects.exists())
        self.assertFalse(self.order.steps.filter(kind__in=("stock", "ship", "payment")).exists())

    def test_invalid_or_ambiguous_inputs_and_missing_dates_never_save(self):
        for change in (dict(sample_due="", production_due="", dispatch_due=""), dict(sample_done=day(1)),
                       dict(sample_due="", sample_done=day()), dict(dispatch_due=day(-1)),
                       dict(sample_done=day(), production_done=day(-1)), dict(progress_note=" "),
                       dict(vendor="Forged"), dict(production_due=[day(), day(1)]), dict(dispatch_due="2025-02-30")):
            with self.subTest(change=change):
                self.assertEqual(self.post(**change).status_code, 400)
        self.assertFalse(self.order.steps.filter(kind="supplier_progress").exists())
        page = self.post(sample_due="", production_due="", dispatch_due=day(1))
        self.assertEqual(page.status_code, 302)
        self.assertContains(self.client.get(self.url), "未登记")
        self.assertContains(self.client.get(self.board), "发货还剩 1 天")

    def test_clock_changes_alerts_without_any_write_or_signature_change(self):
        self.assertEqual(self.post(sample_due="", production_due="", dispatch_due=day(2)).status_code, 302)
        self.assertNotContains(self.client.get(self.board), "发货还剩 2 天")
        base = today()
        for delta, message in ((1, "发货还剩 1 天"), (2, "发货今天到期"), (3, "发货逾期 1 天")):
            with patch("enterprise_portal.deadlines.today", return_value=base+timedelta(days=delta)):
                self.assertContains(self.client.get(self.board), message)
                self.assertEqual(summary(self.owner)["follow"], 0)
        self.assertEqual(self.order.steps.filter(kind="supplier_progress").count(), 1)

    def test_clearing_a_recorded_date_needs_explicit_review_and_retains_the_previous_record(self):
        self.assertEqual(self.post(sample_done=day(-1)).status_code, 302)
        correction = dict(order_revision="1", progress_note="Corrected sample status")
        self.assertEqual(self.post(**correction).status_code, 400)
        self.assertEqual(self.post(**correction, confirm_clear="off").status_code, 400)
        self.assertEqual(self.post(**correction, confirm_clear="on").status_code, 302)
        dates = self.order.steps.filter(kind="supplier_progress").values_list("details__sample_done", flat=True)
        self.assertEqual(list(dates), [day(-1), None])
        self.assertContains(self.client.get(self.board), "打样逾期 2 天")

    def test_unchanged_purchase_number_never_transfers_progress_to_another_supplier_or_order(self):
        other = self.material("A", "M3", vendor="Second")
        separate = self.material("A", "M4", po="PO-other")
        self.assertEqual(self.post().status_code, 302)
        for row in (other, separate):
            url = self.board + f"&line={row.pk}"
            self.assertNotContains(self.client.get(url), "Synthetic &lt;check&gt;")
            self.assertEqual(self.client.post(url, dict(self.payload, order_revision="1")).status_code, 409)
        clone = TradeOrder.objects.create(owner=self.owner, number="EX-58", customer="Synthetic",
                                          due=today(), currency="CNY")
        line = clone.steps.create(kind="material", actor=self.owner, details=self.line.details)
        self.assertNotContains(self.client.get(self.home + f"?order={clone.pk}&line={line.pk}"),
                               "Synthetic &lt;check&gt;")
        self.assertEqual(TradeStep.objects.filter(kind="supplier_progress").count(), 1)

    def test_revised_material_invalidates_old_completion_and_retired_purchase_cannot_be_updated(self):
        self.assertEqual(self.post(sample_done=day(-1), production_done=day(), dispatch_done=day()).status_code, 302)
        self.material("A", "M1", arrival=3)
        self.order.revision = 2
        self.order.save()
        self.assertContains(self.client.get(self.board), "物料已变更")
        detail = self.client.get(self.url)
        self.assertContains(detail, "请重新核对")
        self.assertNotContains(detail, f'name="dispatch_done" value="{day()}"')
        self.assertEqual(self.post(order_revision="1").status_code, 409)
        self.material("A", "M1", vendor="Replacement")
        self.material("B", "M2", vendor="Replacement")
        self.assertEqual(self.post(order_revision="2").status_code, 404)
        self.assertNotContains(self.client.get(self.board), "打样逾期")
        self.assertEqual(self.order.steps.filter(kind="supplier_progress").count(), 1)

    def test_filed_contract_and_existing_acknowledgement_deadlines_stay_intact(self):
        entry = PurchaseReturn.objects.create(order=self.order, vendor="Mill", purchase="PO-57", contact="Owner",
            sent=today()-timedelta(days=4), confirmed=today(), due=today()+timedelta(days=1))
        receipt = PurchaseReceipt.objects.create(record=entry, received=timezone.now(), filename="mock", content=b"test")
        address = self.home + f"?contract={entry.pk}"
        self.assertContains(self.client.get(address), f'&amp;line={self.line.pk}#supplier-progress')
        saved = self.post()
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved.url, address + "#supplier-progress")
        self.assertContains(self.client.get(address), "逾期 2 天")
        receipt.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual((bytes(receipt.content), entry.revision, entry.due.isoformat()), (b"test", 1, day(1)))
        self.assertEqual(summary(self.owner)["follow"], 0)

    def test_owner_scope_csrf_and_no_other_profile_access(self):
        self.assertEqual(self.post(csrfmiddlewaretoken="").status_code, 403)
        self.assertEqual(self.client.post(self.url, self.payload, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.post().status_code, 302)
        for user, expected in ((User.objects.create_superuser("another-owner"), 404),
                               (User.objects.create_user("workshop"), 403)):
            client = EmailVerifiedClient()
            client.force_login(user)
            self.assertEqual(client.get(self.url).status_code, expected)
            self.assertEqual(client.post(self.url, dict(self.payload, order_revision="1")).status_code, expected)
            self.assertNotIn(b"Synthetic", client.get(self.board).content)
        self.assertEqual(TradeStep.objects.filter(kind="supplier_progress").count(), 1)


class ConcurrentProgressTests(TransactionTestCase):
    def test_two_updates_against_the_same_order_version_append_once(self):
        owner = User.objects.create_superuser("progress-concurrent")
        order = TradeOrder.objects.create(owner=owner, number="P-1", customer="Synthetic", due=today(), currency="CNY")
        line = order.steps.create(actor=owner, kind="material", details=dict(
            vendor="Mill", purchase="P", material="M", item="A", arrival=day(1)))
        address = reverse("enterprise-deadlines") + f"?order={order.pk}&line={line.pk}"
        clients = [EmailVerifiedClient(enforce_csrf_checks=True) for _ in range(2)]
        for client in clients:
            client.force_login(owner)
            client.get(address)
        barrier = Barrier(2)

        def save(client):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return client.post(address, dict(action="supplier_progress", order_revision="0",
                    csrfmiddlewaretoken=client.cookies["csrftoken"].value, progress_line=line.pk,
                    sample_due="", sample_done="", production_due="", production_done="",
                    dispatch_due=day(1), dispatch_done="", progress_note="Synthetic")).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(save, clients)), [302, 409])
        self.assertEqual(order.steps.filter(kind="supplier_progress").count(), 1)
