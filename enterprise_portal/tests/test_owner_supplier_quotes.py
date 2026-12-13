from datetime import timedelta
from decimal import Decimal, ROUND_CEILING, localcontext
import re
from urllib.parse import urlencode
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    BusinessQuoteDraft, BusinessQuoteRevision, OwnerQuoteSourcing, OwnerSupplierReply,
)
from enterprise_portal.owner_quotes import OwnerQuoteError, revise_quote
from enterprise_portal.owner_supplier_quotes import create_customer_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class OwnerSupplierQuoteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="supplier-owner", email="supplier-owner@example.test")
        cls.other_owner = User.objects.create_user(username="supplier-other", email="supplier-other@example.test")
        cls.registrar = User.objects.create_user(username="supplier-registrar", email="supplier-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)

    def verified_client(self, user=None):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user or self.owner)
        page = client.get(reverse("enterprise-owner-quote-sourcing"))
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        return client, token

    @staticmethod
    def post(client, route, fields):
        return client.post(route, urlencode(fields, doseq=True), content_type="application/x-www-form-urlencoded")

    def create_sourcing(self, client, csrf, *, quantity="91.44", owner=None):
        fields = {"csrfmiddlewaretoken": csrf, "action": "create_sourcing", "request_key": uuid4().hex,
            "customer_label": "测试客户 A", "item_label": "38mm 罗纹带", "quote_unit": "m",
            "specification": "38mm 酒红", "mode": "stock", "quantity_1": quantity,
            "quantity_2": "", "quantity_3": "", "quantity_4": "", "quantity_5": ""}
        response = self.post(client, reverse("enterprise-owner-quote-sourcing"), fields)
        self.assertEqual(response.status_code, 302, response.content[:1000])
        sourcing = OwnerQuoteSourcing.objects.get(owner=owner or self.owner, request_key=fields["request_key"])
        self.assertEqual(sourcing.rfq_text.endswith("尚未发送。"), True)
        return sourcing, response["Location"]

    def reply_fields(self, csrf, sourcing, *, quantity="91.44", **changes):
        terms = {"csrfmiddlewaretoken": csrf, "action": "add_reply", "request_key": uuid4().hex,
            "supplier": "合成供应商甲", "reference": "Q-20261211-01", "source": "测试报价单第 3 行",
            "source_date": timezone.localdate().isoformat(),
            "valid_until": (timezone.localdate() + timedelta(days=14)).isoformat(),
            "unit": "yd", "currency": "CNY", "unit_price": "2", "min_quantity": "100",
            "moq_per_color": "100", "tax_basis": "excluded", "tax_rate": "0.1",
            "freight": "10", "sample_fee": "5", "sample_fee_included_in_quote": "yes",
            "sample_terms": "供应商报价明确另收并同意本档计入", "lead_time": "7 天",
            "mode": "stock", "specification": "38mm 酒红", "applies_to": [quantity]}
        terms.update(changes)
        return terms

    def add_reply(self, client, csrf, sourcing, **changes):
        fields = self.reply_fields(csrf, sourcing, **changes)
        response = self.post(client, reverse("enterprise-owner-quote-sourcing-detail", args=[sourcing.pk]), fields)
        self.assertEqual(response.status_code, 302, response.content[:1000])
        return OwnerSupplierReply.objects.get(owner=self.owner, sourcing=sourcing, request_key=fields["request_key"])

    def quote_fields(self, csrf, sourcing, reply, *, valid_days=5):
        return {"csrfmiddlewaretoken": csrf, "action": "create_customer_quote", "request_key": uuid4().hex,
            "quote_currency": "CNY", "valid_until": (timezone.localdate() + timedelta(days=valid_days)).isoformat(),
            "price_precision": "2", "quantity_1": "91.44", "margin_1": "20", "reply_1": str(reply.pk),
            **{f"{key}_{i}": "" for i in range(2, 6) for key in ("quantity", "margin", "reply")}}

    def test_supplier_response_to_normal_quote_preserves_arithmetic_and_provenance(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        self.assertContains(client.get(url), "可复制询价草稿")
        reply = self.add_reply(client, csrf, sourcing)
        detail = client.get(url)
        self.assertContains(detail, "合成供应商甲")
        self.assertContains(detail, "按已选回复创建正式个人报价草稿")
        create_fields = self.quote_fields(csrf, sourcing, reply)
        created = self.post(client, url, create_fields)
        self.assertEqual(created.status_code, 302, created.content[:1000])
        with patch("enterprise_portal.owner_supplier_quotes.timezone.localdate",
                   return_value=timezone.localdate() + timedelta(days=20)):
            replay = self.post(client, url, create_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(replay["Location"], created["Location"])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)
        revision = draft.revisions.get(revision=1)
        basis = revision.snapshot["supplier_basis"]
        self.assertEqual(basis["tiers"][0]["reply_id"], str(reply.pk))
        self.assertEqual(basis["tiers"][0]["terms"]["reference"], "Q-20261211-01")
        with localcontext() as context:
            context.prec = 60
            exact_cost = (Decimal(235) / Decimal("91.44")).quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
        stored_cost = Decimal(revision.snapshot["calculation"]["tiers"][0]["unit_cost"])
        self.assertEqual(stored_cost, exact_cost)
        self.assertEqual(revision.snapshot["calculation"]["tiers"][0]["unit_price"], "3.22")
        readback = client.get(created["Location"])
        self.assertContains(readback, "供应商成本来源（不可变快照）")
        self.assertContains(readback, "明确分摊至本报价成本")
        self.assertEqual(OwnerSupplierReply.objects.filter(sourcing=sourcing).count(), 1)

    def test_precision_moq_boundary_and_ineligible_quantity(self):
        client, csrf = self.verified_client()
        sourcing, _ = self.create_sourcing(client, csrf)
        reply = self.add_reply(client, csrf, sourcing)
        base = self.quote_fields(csrf, sourcing, reply)
        # 91.44 m equals exactly 100 yd; comparison happens in metres before division.
        create_customer_quote(self.owner, sourcing.pk, {k: v for k, v in base.items() if k != "csrfmiddlewaretoken"},
                              selected_replies={"91.44": str(reply.pk)})
        bad = {**base, "request_key": uuid4().hex, "quantity_1": "91.4399"}
        with self.assertRaisesRegex(OwnerQuoteError, "数量档必须与此询价"):
            create_customer_quote(self.owner, sourcing.pk, {k: v for k, v in bad.items() if k != "csrfmiddlewaretoken"},
                                  selected_replies={"91.4399": str(reply.pk)})
        below_moq_source, _ = self.create_sourcing(client, csrf, quantity="90")
        reply2 = self.add_reply(client, csrf, below_moq_source, quantity="90")
        bad_quote = self.quote_fields(csrf, below_moq_source, reply2)
        bad_quote["quantity_1"] = "90"
        bad_quote["request_key"] = uuid4().hex
        with self.assertRaisesRegex(OwnerQuoteError, "低于供应商最低数量"):
            create_customer_quote(self.owner, below_moq_source.pk,
                {k: v for k, v in bad_quote.items() if k != "csrfmiddlewaretoken"},
                selected_replies={"90": str(reply2.pk)})

    def test_foreign_stale_currency_precision_and_separate_sample_are_rejected(self):
        client, csrf = self.verified_client()
        sourcing, _ = self.create_sourcing(client, csrf)
        incomplete = self.reply_fields(csrf, sourcing, tax_rate="")
        missing_tax = self.post(client, reverse("enterprise-owner-quote-sourcing-detail", args=[sourcing.pk]), incomplete)
        self.assertEqual(missing_tax.status_code, 400)
        self.assertFalse(OwnerSupplierReply.objects.filter(sourcing=sourcing).exists())
        reply = self.add_reply(client, csrf, sourcing)
        data = {k: v for k, v in self.quote_fields(csrf, sourcing, reply).items() if k != "csrfmiddlewaretoken"}
        with self.assertRaisesRegex(OwnerQuoteError, "报价币种"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "quote_currency": "USD"},
                                  selected_replies={"91.44": str(reply.pk)})
        with self.assertRaisesRegex(OwnerQuoteError, "小数精度"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "price_precision": "١"},
                                  selected_replies={"91.44": str(reply.pk)})
        foreign_client, foreign_csrf = self.verified_client(self.other_owner)
        foreign_sourcing, _ = self.create_sourcing(foreign_client, foreign_csrf, owner=self.other_owner)
        foreign_reply = self.reply_fields(foreign_csrf, foreign_sourcing)
        foreign_reply.update({"unit": "m", "min_quantity": "1", "moq_per_color": "1", "applies_to": ["91.44"]})
        foreign_reply_obj, _ = __import__("enterprise_portal.owner_supplier_quotes", fromlist=["add_supplier_reply"]).add_supplier_reply(
            self.other_owner, foreign_sourcing.pk,
            {k: v for k, v in foreign_reply.items() if k not in ("csrfmiddlewaretoken", "applies_to")},
            foreign_reply["applies_to"])
        with self.assertRaises(OwnerQuoteError):
            create_customer_quote(self.owner, sourcing.pk, data, selected_replies={"91.44": str(foreign_reply_obj.pk)})
        no_sample_allocation = self.add_reply(client, csrf, sourcing, request_key=uuid4().hex,
            reference="Q-UNALLOCATED", sample_fee_included_in_quote="no")
        with self.assertRaisesRegex(OwnerQuoteError, "单列样费"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "request_key": uuid4().hex},
                                  selected_replies={"91.44": str(no_sample_allocation.pk)})
        expired = reply.terms.copy()
        expired["valid_until"] = timezone.localdate().isoformat()
        reply.terms = expired
        # Append-only database model refuses updates; test expiry through the captured date boundary instead.
        data["valid_until"] = (timezone.localdate() + timedelta(days=16)).isoformat()
        with patch("enterprise_portal.owner_supplier_quotes.timezone.localdate",
                   return_value=timezone.localdate() + timedelta(days=15)):
            with self.assertRaisesRegex(OwnerQuoteError, "已过期"):
                create_customer_quote(self.owner, sourcing.pk, data, selected_replies={"91.44": str(reply.pk)})

    def test_sourcing_and_reply_history_are_owner_private_and_manual_switch_is_explicit(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        reply = self.add_reply(client, csrf, sourcing)
        create_fields = self.quote_fields(csrf, sourcing, reply)
        created = self.post(client, url, create_fields)
        self.assertEqual(created.status_code, 302)
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = draft.revisions.get(revision=1)
        revise_route = reverse("enterprise-owner-quote-drafts")
        raw = {"customer_label": first.snapshot["customer_label"], "item_label": first.snapshot["item_label"],
            "quote_unit": first.snapshot["quote_unit"], "quote_currency": "CNY",
            "quote_date": first.snapshot["quote_date"], "valid_until": first.snapshot["valid_until"],
            "basis_evidence": first.snapshot["basis_evidence"], "basis_date": first.snapshot["basis_date"],
            "basis_valid_until": first.snapshot["basis_valid_until"], "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "91.44", "cost_1": "3.00", "margin_1": "20",
            **{f"{field}_{i}": "" for i in range(2, 6) for field in ("quantity", "cost", "margin")}}
        revision_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": uuid4().hex,
            "draft_id": str(draft.pk), "expected_revision": "1", **raw}
        self.assertEqual(self.post(client, revise_route, revision_fields).status_code, 409)
        revision_fields["manual_basis_confirmed"] = "yes"
        revised = self.post(client, revise_route, revision_fields)
        self.assertEqual(revised.status_code, 302)
        second = draft.revisions.get(revision=2)
        self.assertNotIn("supplier_basis", second.snapshot)
        self.assertEqual(second.snapshot["pricing_basis"]["type"], "manual_after_supplier.v1")
        replay = self.post(client, revise_route, revision_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(draft.revisions.count(), 2)
        # Future manual revisions retain a visible switched-basis marker.
        next_fields = {**revision_fields, "request_key": uuid4().hex, "expected_revision": "2",
                       "item_label": "手工修订商品"}
        next_response = self.post(client, revise_route, next_fields)
        self.assertEqual(next_response.status_code, 302)
        self.assertEqual(draft.revisions.get(revision=3).snapshot["pricing_basis"], second.snapshot["pricing_basis"])
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(other.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}").status_code, 404)
