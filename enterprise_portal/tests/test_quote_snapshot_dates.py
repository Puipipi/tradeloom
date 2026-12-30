"""A stored quote may predate a required field. Its original evidence stays readable."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision, TradeOrder
from enterprise_portal.owner_quotes import OwnerQuoteError, normalize_quote, quote_snapshot_digest
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink
from . import test_owner_quote_erp as fixtures


class StoredQuoteDateTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerQuoteErpBridgeTests.setUpTestData.__func__)
    quote_payload = fixtures.OwnerQuoteErpBridgeTests.quote_payload
    fields = fixtures.OwnerQuoteErpBridgeTests.fields
    post_fields = fixtures.OwnerQuoteErpBridgeTests.post_fields

    def setUp(self):
        super().setUp()
        self.client = EmailVerifiedClient(enforce_csrf_checks=True, raise_request_exception=False)
        self.client.force_login(self.owner)
        self.route = reverse("enterprise-owner-quote-drafts")
        self.client.get(self.route)
        self.csrf = self.client.cookies["csrftoken"].value

    def stored(self, snapshot):
        # Model-level fixture only. Do not bypass the digest check on the order path.
        digest = quote_snapshot_digest(snapshot)
        draft = BusinessQuoteDraft.objects.create(owner=self.owner, create_request_key=uuid4().hex,
                                                  create_payload_digest=digest, latest_revision=1)
        revision = BusinessQuoteRevision.objects.create(
            draft=draft, owner=self.owner, revision=1, request_key=uuid4().hex, payload_digest=digest, snapshot=snapshot,
        )
        return revision, f"{self.route}?draft={draft.pk}&revision=1"

    def test_current_writer_requires_real_dates(self):
        for key in ("quote_date", "valid_until"):
            data = self.quote_payload()
            data.pop(key)
            with self.assertRaises(OwnerQuoteError):
                normalize_quote(data)
            with self.assertRaises(OwnerQuoteError):
                normalize_quote({**data, key: "9999-02-30"})

    def test_sparse_record_remains_readable_and_repair_creates_a_separate_version(self):
        sparse = {"customer_label": "Synthetic legacy label", "origin": {}}
        original, url = self.stored(sparse)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Synthetic legacy label")
        self.assertContains(page, "追加式版本记录")
        self.assertContains(page, "请核对原始依据后保存新版本")
        self.assertNotContains(page, 'aria-label="给客户的报价文字"')
        self.assertContains(page, 'name="quote_date" required value=""')
        self.assertContains(page, f'name="quote_date" required value="{timezone.localdate().isoformat()}"', count=1)
        data = dict(self.quote_payload(), action="revise", draft_id=original.draft_id, expected_revision=1,
                    request_key=uuid4().hex, copy_version="0", csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.post_fields(self.client, self.route, data).status_code, 302)
        history = self.client.get(url)
        self.assertContains(history, "查看最新版本 2")
        self.assertNotContains(history, 'aria-label="给客户的报价文字"')
        self.assertEqual(BusinessQuoteRevision.objects.get(pk=original.pk).snapshot, sparse)
        current = self.client.get(self.route, {"draft": original.draft_id})
        self.assertContains(current, 'aria-label="给客户的报价文字"')
        self.assertContains(current, 'value="erpnext_create_draft"')

    def test_empty_stored_snapshot_does_not_acquire_todays_date(self):
        _, url = self.stored({})
        self.assertContains(self.client.get(url), 'name="quote_date" required value=""')

    def test_bad_stored_dates_hide_copy_and_new_handoff_but_keep_evidence(self):
        for field, bad in (("quote_date", None), ("valid_until", None), ("quote_date", []),
                           ("quote_date", ""), ("valid_until", 99991231), ("valid_until", "9999-02-30"),
                           ("quote_date", "0000-01-01"), ("valid_until", "99991231"),
                           ("valid_until", (timezone.localdate() - timedelta(days=1)).isoformat()),
                           ("quote_date", (timezone.localdate() + timedelta(days=1)).isoformat())):
            with self.subTest(field=field, bad=bad):
                snapshot = normalize_quote(self.quote_payload())
                if bad is None:
                    snapshot.pop(field)
                else:
                    snapshot[field] = bad
                original, url = self.stored(snapshot)
                page = self.client.get(url)
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, "synthetic test basis")
                for marker in ('aria-label="给客户的报价文字"', 'value="erpnext_create_draft"',
                               '客户确认后转生产与采购', '?negotiation='):
                    self.assertFalse(marker in page.content.decode(), marker)
                self.assertEqual(BusinessQuoteRevision.objects.get(pk=original.pk).snapshot, snapshot)

    def test_invalid_dates_cannot_convert_through_saved_order_links(self):
        for key, bad in (("valid_until", "9999-02-30"), ("quote_date", None), ("valid_until", None),
                         ("quote_date", (timezone.localdate() + timedelta(days=1)).isoformat())):
            with self.subTest(key=key, bad=bad):
                snapshot = normalize_quote(self.quote_payload())
                if bad is None:
                    snapshot.pop(key)
                else:
                    snapshot[key] = bad
                row, _ = self.stored(snapshot)
                url = f"{reverse('enterprise-trade-operations')}?new=1&quote={row.draft_id}&version=1&tier=1"
                response = self.client.post(url, dict(number=f"SYN-{row.pk.hex[:8]}",
                    due=timezone.localdate() + timedelta(days=2), confirm_quote="on", csrfmiddlewaretoken=self.csrf))
                self.assertEqual((response.status_code, TradeOrder.objects.filter(quote_revision=row).count()), (404, 0))
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_invalid_calendar_day_blocks_erp_before_mapping(self):
        snapshot = normalize_quote(self.quote_payload())
        snapshot["valid_until"] = "9999-02-30"
        row, _ = self.stored(snapshot)
        adapter = fixtures.FakeQuoteErpClient()
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter) as lookup:
            response = self.post_fields(self.client, self.route, self.fields(row, csrfmiddlewaretoken=self.csrf))
        self.assertEqual((response.status_code, lookup.call_count, len(adapter.create_calls)), (409, 0, 0))
        self.assertFalse(OwnerQuoteErpDraftLink.objects.exists())
        self.assertFalse(ErpNextDraftOperation.objects.exists())
