from datetime import timedelta
from decimal import Decimal
import re
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision
from enterprise_portal.owner_quotes import OwnerQuoteError, normalize_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class OwnerQuoteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
                                           codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="quote-owner", email="quote-owner@example.test")
        cls.other_owner = User.objects.create_user(username="quote-other", email="quote-other@example.test")
        cls.registrar = User.objects.create_user(username="quote-registrar", email="quote-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(reverse("enterprise-owner-quote-drafts"))
        if user == self.registrar:
            self.assertEqual(page.status_code, 403)
            return client, ""
        self.assertEqual(page.status_code, 200, page.content[:500])
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode("ascii")
        self.assertIn("csrftoken", client.cookies)
        return client, token

    def payload(self, **changes):
        today = timezone.localdate()
        quote_end = today + timedelta(days=7)
        result = {
            "customer_label": "试制客户 A", "item_label": "38mm 涤纶带", "quote_unit": "卷",
            "quote_currency": "CNY", "quote_date": today.isoformat(), "valid_until": quote_end.isoformat(),
            "basis_evidence": "老板手工录入的测试成本凭据 REF-001", "basis_date": today.isoformat(),
            "basis_valid_until": quote_end.isoformat(), "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "10", "cost_1": "2.50", "margin_1": "20",
            "quantity_2": "100", "cost_2": "2.20", "margin_2": "25",
            "quantity_3": "", "cost_3": "", "margin_3": "",
            "quantity_4": "", "cost_4": "", "margin_4": "",
            "quantity_5": "", "cost_5": "", "margin_5": "",
        }
        result.update(changes)
        return result

    @staticmethod
    def post(client, fields):
        return client.post(reverse("enterprise-owner-quote-drafts"), urlencode(fields),
                           content_type="application/x-www-form-urlencoded")

    def test_workbench_entry_create_readback_append_only_revision_and_idempotence(self):
        route = reverse("enterprise-owner-quote-drafts")
        client, csrf = self.verified_client(self.owner)
        overview = client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, 'href="/enterprise/business/quotation-drafts/"')
        history = client.get(reverse("enterprise-quotations"))
        self.assertContains(history, 'href="/enterprise/business/quotation-drafts/"')

        first_key = uuid4().hex
        create_fields = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": first_key,
                         **self.payload()}
        created = self.post(client, create_fields)
        self.assertEqual(created.status_code, 302, created.content[:500])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = BusinessQuoteRevision.objects.get(draft=draft, revision=1)
        self.assertEqual(first.snapshot["customer_identity"], "owner_entered_unlinked_label")
        self.assertEqual(first.snapshot["calculation"]["tiers"][0]["unit_price"], "3.13")
        self.assertEqual(first.snapshot["calculation"]["tiers"][0]["tier_total"], "31.30")
        self.assertEqual(first.snapshot["calculation"]["tiers"][1]["unit_price"], "2.94")
        self.assertEqual(first.snapshot["calculation"]["fx"], "none; basis currency must equal quote currency")

        readback = client.get(created["Location"])
        self.assertContains(readback, "试制客户 A")
        self.assertContains(readback, "38mm 涤纶带")
        self.assertContains(readback, "追加式版本记录")
        update_key = uuid4().hex
        changed = self.payload(item_label="38mm 涤纶带（修订）")
        update_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": update_key,
                         "draft_id": str(draft.pk), "expected_revision": "1", **changed}
        revised = self.post(client, update_fields)
        self.assertEqual(revised.status_code, 302, revised.content[:500])
        self.assertEqual(BusinessQuoteRevision.objects.filter(draft=draft).count(), 2)
        self.assertEqual(BusinessQuoteRevision.objects.get(draft=draft, revision=2).snapshot["item_label"], "38mm 涤纶带（修订）")
        replay = self.post(client, update_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(BusinessQuoteRevision.objects.filter(draft=draft).count(), 2)
        stale_fields = {**update_fields, "request_key": uuid4().hex, "expected_revision": "1"}
        self.assertEqual(self.post(client, stale_fields).status_code, 409)
        first.refresh_from_db()
        self.assertEqual(first.snapshot["item_label"], "38mm 涤纶带")

    def test_owner_boundary_session_csrf_and_bad_revision_query(self):
        owner, csrf = self.verified_client(self.owner)
        create = self.post(owner, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": uuid4().hex,
                                   **self.payload()})
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}").status_code, 404)
        self.assertEqual(owner.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision=NaN").status_code, 404)
        self.assertEqual(owner.post(reverse("enterprise-owner-quote-drafts"), {"action": "create"}).status_code, 403)
        registrar, _ = self.verified_client(self.registrar)
        self.assertEqual(registrar.get(reverse("enterprise-owner-quote-drafts")).status_code, 403)

    def test_explicit_basis_currency_expiry_precision_and_decimal_bounds(self):
        base = self.payload()
        near_limit = normalize_quote({**base, "cost_1": "1000000000000", "quantity_1": "1000000000000",
                                      "margin_1": "99.99999999", "cost_2": "", "quantity_2": "", "margin_2": ""})
        self.assertGreater(len(near_limit["calculation"]["tiers"][0]["tier_total"].replace(".", "")), 28)
        for changes in (
            {"basis_currency": "USD"},
            {"basis_valid_until": (timezone.localdate() + timedelta(days=1)).isoformat()},
            {"price_precision": "١"},
            {"price_precision": "99999999999999999999"},
            {"margin_1": "100"},
        ):
            with self.subTest(changes=changes), self.assertRaises(OwnerQuoteError):
                normalize_quote({**base, **changes})
