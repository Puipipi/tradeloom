from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision
from enterprise_portal.owner_quotes import create_quote, revise_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.erpnext.drafts import DraftOperationError
from workbench.erpnext.client import ErpNextError
from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink


class FakeQuoteErpClient:
    instance_id = "fixture-erp"

    def __init__(self):
        self.create_calls = []
        self.remote = None

    def get_record(self, doctype, name):
        rows = {
            "Company": {"name": name, "default_currency": "CNY", "company_name": "Synthetic Co", "is_group": 0},
            "Customer": {"name": name, "customer_name": "Synthetic Customer", "disabled": 0},
            "Item": {"name": name, "item_code": name, "item_name": "Synthetic Item",
                     "stock_uom": "卷", "disabled": 0},
        }
        return SimpleNamespace(doctype=doctype, data=rows[doctype])

    def create_quotation_draft(self, payload):
        self.create_calls.append(payload)
        self.remote = {
            "doctype": "Quotation",
            "data": {"name": "QTN-SYNTH-1", "modified": "2026-12-11 10:00:00", "docstatus": 0,
                     "quotation_to": "Customer", "company": payload["company"],
                     "party_name": payload["party_name"], "transaction_date": payload["transaction_date"],
                     "valid_till": payload["valid_till"], "currency": payload["currency"],
                     "items": payload["items"]},
            "external_ref": {"instance_id": self.instance_id, "modified": "2026-12-11 10:00:00"},
            "truncated_children": [],
        }
        return {"data": {"name": "QTN-SYNTH-1"}}

    def get_quotation_draft(self, name):
        if not self.remote or self.remote["data"]["name"] != name:
            raise DraftOperationError("not_found", "missing fixture", 404)
        return self.remote


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class OwnerQuoteErpBridgeTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
                                           codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="erp-quote-owner", email="erp-quote-owner@example.test")
        cls.owner.groups.add(owner_group)

    def quote_payload(self):
        today = timezone.localdate()
        end = today + timedelta(days=7)
        return {
            "customer_label": "本地未关联客户称呼", "item_label": "缎带", "quote_unit": "卷",
            "quote_currency": "CNY", "quote_date": today.isoformat(), "valid_until": end.isoformat(),
            "basis_evidence": "synthetic test basis", "basis_date": today.isoformat(),
            "basis_valid_until": end.isoformat(), "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "10", "cost_1": "2.50", "margin_1": "20",
            "quantity_2": "", "cost_2": "", "margin_2": "",
            "quantity_3": "", "cost_3": "", "margin_3": "",
            "quantity_4": "", "cost_4": "", "margin_4": "",
            "quantity_5": "", "cost_5": "", "margin_5": "",
        }

    def make_quote(self):
        draft, revision, _ = create_quote(self.owner, self.quote_payload(), uuid4().hex)
        return draft, revision

    def fields(self, revision, **changes):
        result = {
            "csrfmiddlewaretoken": "synthetic-csrf", "action": "erpnext_create_draft",
            "revision_id": str(revision.pk), "quantity": "10",
            "company_code": "SYNTH-CO", "customer_code": "SYNTH-CUSTOMER", "item_code": "SYNTH-ITEM",
            "mapping_confirmed": "yes",
        }
        result.update(changes)
        return result

    def post_fields(self, client, route, fields):
        return client.post(route, urlencode(fields), content_type="application/x-www-form-urlencoded")

    def test_owner_action_uses_saved_tier_and_persists_one_reconcilable_draft(self):
        draft, revision = self.make_quote()
        adapter = FakeQuoteErpClient()
        client = self.client
        client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            response = self.post_fields(client, route, self.fields(revision))
            self.assertEqual(response.status_code, 302, response.content[:500])
            operation = ErpNextDraftOperation.objects.get(doctype="Quotation")
            link = OwnerQuoteErpDraftLink.objects.get(owner=self.owner, revision=revision)
            self.assertEqual(link.operation_id, operation.pk)
            self.assertEqual(operation.status, ErpNextDraftOperation.Status.SUCCEEDED)
            self.assertEqual(adapter.create_calls[0]["items"], [{
                "item_code": "SYNTH-ITEM", "qty": "10", "rate": "3.13", "uom": "卷",
            }])
            self.assertEqual(adapter.create_calls[0]["party_name"], "SYNTH-CUSTOMER")
            self.assertEqual(response["Location"], f"{route}?draft={draft.pk}&revision=1")
            page = client.get(response["Location"])
            self.assertIn(b"ERPNext", page.content)
            self.assertContains(page, "QTN-SYNTH-1")

            replay = self.post_fields(client, route, self.fields(revision))
            self.assertEqual(replay.status_code, 302)
            self.assertEqual(ErpNextDraftOperation.objects.filter(doctype="Quotation").count(), 1)
            self.assertEqual(OwnerQuoteErpDraftLink.objects.filter(owner=self.owner, revision=revision).count(), 1)
            self.assertEqual(len(adapter.create_calls), 1)

    def test_post_cannot_change_saved_rate_or_skip_explicit_mapping_confirmation(self):
        _, revision = self.make_quote()
        adapter = FakeQuoteErpClient()
        self.client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            forged = self.post_fields(self.client, route, {**self.fields(revision), "rate": "0.01"})
            self.assertEqual(forged.status_code, 400)
            unchecked = self.post_fields(self.client, route, self.fields(revision, mapping_confirmed="no"))
            self.assertEqual(unchecked.status_code, 400)
        self.assertEqual(adapter.create_calls, [])
        self.assertEqual(ErpNextDraftOperation.objects.count(), 0)

    def test_company_group_is_not_accepted_as_trading_company(self):
        _, revision = self.make_quote()
        adapter = FakeQuoteErpClient()
        original = adapter.get_record

        def get_record(doctype, code):
            record = original(doctype, code)
            if doctype == "Company":
                record.data["is_group"] = 1
            return record

        adapter.get_record = get_record
        self.client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            response = self.post_fields(self.client, route, self.fields(revision))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(ErpNextDraftOperation.objects.count(), 0)
        self.assertEqual(OwnerQuoteErpDraftLink.objects.count(), 0)

    def test_stale_revision_is_rejected_before_adapter_and_cross_owner_cannot_read(self):
        draft, revision = self.make_quote()
        new_payload = {**self.quote_payload(), "item_label": "修订后的商品"}
        revise_quote(self.owner, str(draft.pk), new_payload, "1", uuid4().hex)
        adapter = FakeQuoteErpClient()
        self.client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            stale = self.post_fields(self.client, route, self.fields(revision))
            self.assertEqual(stale.status_code, 409)
            self.assertContains(stale, "已过时", status_code=409)
            stranger = User.objects.create_user(username="other-erp-quote")
            other = type(self.client)()
            other.force_login(stranger)
            hidden = other.get(f"{route}?draft={draft.pk}&revision=1")
            self.assertEqual(hidden.status_code, 403)
        self.assertEqual(adapter.create_calls, [])
        self.assertEqual(OwnerQuoteErpDraftLink.objects.count(), 0)

    def test_duplicate_post_reuses_same_link_and_changed_mapping_is_rejected(self):
        _, revision = self.make_quote()
        adapter = FakeQuoteErpClient()
        self.client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            self.assertEqual(self.post_fields(self.client, route, self.fields(revision)).status_code, 302)
            replay = self.post_fields(self.client, route, self.fields(revision))
            self.assertEqual(replay.status_code, 302)
            conflict = self.post_fields(self.client, route, self.fields(revision, item_code="DIFFERENT-ITEM"))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(OwnerQuoteErpDraftLink.objects.filter(owner=self.owner, revision=revision).count(), 1)
        self.assertEqual(ErpNextDraftOperation.objects.filter(doctype="Quotation").count(), 1)
        self.assertEqual(len(adapter.create_calls), 1)

    def test_uncertain_remote_create_stays_uncertain_and_replay_does_not_post_again(self):
        _, revision = self.make_quote()
        adapter = FakeQuoteErpClient()

        def uncertain_create(payload):
            adapter.create_calls.append(payload)
            raise ErpNextError("unavailable", "synthetic timeout")

        adapter.create_quotation_draft = uncertain_create
        self.client.force_login(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            first = self.post_fields(self.client, route, self.fields(revision))
            self.assertEqual(first.status_code, 302)
            operation = ErpNextDraftOperation.objects.get(doctype="Quotation")
            self.assertEqual(operation.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
            replay = self.post_fields(self.client, route, self.fields(revision))
            self.assertEqual(replay.status_code, 302)
            operation.refresh_from_db()
        self.assertEqual(operation.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
        self.assertEqual(len(adapter.create_calls), 1)
