"""Freshness at the point of an owner-confirmed handoff. Every ERP adapter is synthetic."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.owner_quote_erp import OwnerQuoteErpError
from enterprise_portal.owner_quotes import revise_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.erpnext.client import ErpNextError
from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink
from . import test_owner_quote_erp as fixtures


class QuoteHandoffFreshnessTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerQuoteErpBridgeTests.setUpTestData.__func__)
    quote_payload = fixtures.OwnerQuoteErpBridgeTests.quote_payload
    make_quote = fixtures.OwnerQuoteErpBridgeTests.make_quote
    fields = fixtures.OwnerQuoteErpBridgeTests.fields
    post_fields = fixtures.OwnerQuoteErpBridgeTests.post_fields

    def setUp(self):
        super().setUp()
        self.draft, self.v1 = self.make_quote()
        self.route = reverse("enterprise-owner-quote-drafts")
        self.page = f"{self.route}?draft={self.draft.pk}&revision=1"
        self.order = f"{reverse('enterprise-trade-operations')}?new=1&quote={self.draft.pk}&version=1&tier=1"
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.csrf = self.client.cookies["csrftoken"].value
        self.erp_data = self.fields(self.v1, csrfmiddlewaretoken=self.csrf)
        self.adapter = fixtures.FakeQuoteErpClient()
        mock_client = patch("workbench.erpnext.api._client_from_settings", return_value=self.adapter)
        self.get_client = mock_client.start()
        self.addCleanup(mock_client.stop)

    def revise(self):
        revise_quote(self.owner, self.draft.pk, dict(self.quote_payload(), cost_1="3"), 1, uuid4().hex)

    def submit_erp(self):
        return self.post_fields(self.client, self.route, self.erp_data)

    def assert_denied_before_creation(self, result, status):
        self.assertEqual((result.status_code, len(self.adapter.create_calls), ErpNextDraftOperation.objects.count(),
                          OwnerQuoteErpDraftLink.objects.count()), (status, 0, 0, 0))

    def test_new_version_during_mapping_prevents_fresh_erp_draft(self):
        read = self.adapter.get_record

        def revise_during_read(doctype, code):
            if doctype == "Item" and self.draft.revisions.count() == 1:
                self.revise()
            return read(doctype, code)

        self.adapter.get_record = revise_during_read
        result = self.submit_erp()
        self.assertEqual(self.draft.revisions.count(), 2)
        self.assert_denied_before_creation(result, 409)

    def test_owner_loses_grant_during_mapping(self):
        read = self.adapter.get_record

        def revoke_during_read(doctype, code):
            if doctype == "Item":
                self.owner.groups.get(name="企业老板").permissions.clear()
            return read(doctype, code)

        self.adapter.get_record = revoke_during_read
        result = self.submit_erp()
        self.assert_denied_before_creation(result, 403)
        self.assertNotContains(result, self.v1.snapshot["customer_label"], status_code=403)
        self.assertContains(result, reverse("enterprise-workbench-overview"), status_code=403)
        self.assertNotContains(result, 'name="request_key"', status_code=403)

    def test_expiry_during_mapping_leaves_no_unstarted_link(self):
        end = timezone.localdate() + timedelta(days=7)
        read = self.adapter.get_record
        with patch("django.utils.timezone.localdate", return_value=end) as clock:
            def advance_during_read(doctype, code):
                if doctype == "Item":
                    clock.return_value = end + timedelta(days=1)
                return read(doctype, code)

            self.adapter.get_record = advance_during_read
            self.assert_denied_before_creation(self.submit_erp(), 409)

    def test_last_valid_day_then_expiry_keeps_review_and_drops_both_create_actions(self):
        end = timezone.localdate() + timedelta(days=7)
        with patch("django.utils.timezone.localdate", return_value=end):
            latest = self.client.get(self.page)
            self.assertContains(latest, "客户确认后转生产与采购")
            self.assertContains(latest, 'value="erpnext_create_draft"')
            self.assertContains(self.client.get(self.order), 'name="confirm_quote"')
        with patch("django.utils.timezone.localdate", return_value=end + timedelta(days=1)):
            old = self.client.get(self.page)
            self.assertContains(old, "内部核算 · 版本 1")
            self.assertContains(old, "基于当前版本填写并保存新版本")
            self.assert_denied_before_creation(self.submit_erp(), 409)
            self.get_client.assert_not_called()
            for label in ("客户确认后转生产与采购", 'value="erpnext_create_draft"'):
                with self.subTest(label=label):
                    self.assertFalse(label in old.content.decode())

    def test_saved_order_link_on_expired_quote_is_review_only(self):
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate() + timedelta(days=8)):
            data = dict(number="SYN-LATE", due=timezone.localdate() + timedelta(days=3),
                        confirm_quote="on", csrfmiddlewaretoken=self.csrf)
            rejected = self.client.post(self.order, data)
            self.assertContains(rejected, "报价已过期")
            self.assertEqual(rejected.context["new"]["number"].value(), "SYN-LATE")
            self.assertContains(rejected, 'value="SYN-LATE"')
            self.assertNotContains(rejected, ">建立单据</button>")
            self.assertFalse(TradeOrder.objects.exists())
            expired = self.client.get(self.order)
            self.assertContains(expired, "查看报价版本 1")
            self.assertFalse('name="confirm_quote"' in expired.content.decode())
            self.assertContains(expired, "报价已过期")

    def test_last_day_confirmed_links_survive_expiry_without_offering_repeat_order(self):
        end = timezone.localdate() + timedelta(days=7)
        with patch("django.utils.timezone.localdate", return_value=end):
            self.assertEqual(self.submit_erp().status_code, 302)
            data = dict(number="SYN-END", due=end + timedelta(days=3), confirm_quote="on",
                        csrfmiddlewaretoken=self.csrf)
            self.assertEqual(self.client.post(self.order, data).status_code, 302)
        with patch("django.utils.timezone.localdate", return_value=end + timedelta(days=1)):
            self.assertContains(self.client.get(self.page), "QTN-SYNTH-1")
            review = self.client.get(self.order)
            order = TradeOrder.objects.get()
            self.assertContains(review, f'?order={order.pk}&amp;tab=design')
            self.assertNotContains(review, 'name="confirm_separate"')
            self.assertEqual(order.quote_revision, self.v1)
            self.assertEqual(len(self.adapter.create_calls), 1)

    def test_new_request_checks_permissions_before_order_or_erp(self):
        self.owner.groups.clear()
        self.assertEqual(self.client.get(self.page).status_code, 403)
        self.assert_denied_before_creation(self.submit_erp(), 403)
        self.assertEqual(self.client.get(self.order).status_code, 403)
        self.assertEqual(self.client.post(self.order, {"csrfmiddlewaretoken": self.csrf}).status_code, 403)
        self.assertFalse(TradeOrder.objects.exists())

    def test_historical_unknown_operation_can_be_read_without_another_create(self):
        create = self.adapter.create_quotation_draft

        def timeout(payload):
            name = create(payload)["data"]["name"]
            raise ErpNextError("unavailable", "synthetic timeout", remote_name=name)

        self.adapter.create_quotation_draft = timeout
        self.assertEqual(self.submit_erp().status_code, 302)
        link = OwnerQuoteErpDraftLink.objects.get()
        self.revise()
        history = self.client.get(self.page)
        self.assertContains(history, "此版本已有 ERP 操作")
        self.assertContains(history, 'value="erpnext_reconcile"')
        self.assertNotContains(history, 'value="erpnext_create_draft"')
        self.assertNotContains(history, "客户确认后转生产与采购")
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate() + timedelta(days=8)):
            self.assertContains(self.client.get(self.page), 'value="erpnext_reconcile"')
            result = self.post_fields(self.client, self.route, {
                "csrfmiddlewaretoken": self.csrf, "action": "erpnext_reconcile", "link_id": str(link.pk)})
        self.assertEqual(result.status_code, 302)
        self.assertEqual(len(self.adapter.create_calls), 1)
        self.assertEqual(ErpNextDraftOperation.objects.get().status, ErpNextDraftOperation.Status.SUCCEEDED)
        self.assertEqual(self.draft.revisions.get(revision=1).snapshot, self.v1.snapshot)

    def test_unstarted_historical_link_keeps_status_without_dead_retry(self):
        with patch("enterprise_portal.owner_quote_erp._result_for_link",
                   side_effect=OwnerQuoteErpError("Synthetic interrupted preparation", status=503)):
            self.assertEqual(self.submit_erp().status_code, 503)
        link = OwnerQuoteErpDraftLink.objects.get()
        self.assertIsNone(link.operation_id)
        self.assertContains(self.client.get(self.page), 'value="erpnext_reconcile"')
        self.revise()
        history = self.client.get(self.page)
        self.assertContains(history, "操作准备尚未确认")
        result = self.post_fields(self.client, self.route, {
            "csrfmiddlewaretoken": self.csrf, "action": "erpnext_reconcile", "link_id": str(link.pk)})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.adapter.create_calls, [])
        self.assertFalse('value="erpnext_reconcile"' in history.content.decode())

    def test_historical_unknown_operation_cannot_start_again_on_a_new_erp_instance(self):
        def timeout(payload):
            self.adapter.create_calls.append(payload)
            raise ErpNextError("unavailable", "synthetic timeout")

        self.adapter.create_quotation_draft = timeout
        self.assertEqual(self.submit_erp().status_code, 302)
        link = OwnerQuoteErpDraftLink.objects.get()
        self.revise()
        other = fixtures.FakeQuoteErpClient()
        other.instance_id = "different-synthetic-erp"
        self.get_client.return_value = other
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate() + timedelta(days=8)):
            result = self.post_fields(self.client, self.route, {
                "csrfmiddlewaretoken": self.csrf, "action": "erpnext_reconcile", "link_id": str(link.pk)})
        self.assertEqual((len(other.create_calls), ErpNextDraftOperation.objects.count()), (0, 1))
        self.assertEqual(result.status_code, 409)
        self.assertEqual(OwnerQuoteErpDraftLink.objects.get().operation_id, link.operation_id)
