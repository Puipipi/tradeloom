"""Owner-only actual supplier quotes and private, non-actionable reverse estimates."""
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
from uuid import uuid4

from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, OwnerSupplierEstimate, OwnerSupplierReply
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as owner
from .test_supplier_sourcing_retries import FormFields


class SupplierPriceArchiveTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(owner.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = owner.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(owner.OwnerSupplierQuoteTests.post)
    create_sourcing = owner.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = owner.OwnerSupplierQuoteTests.reply_fields
    add_reply = owner.OwnerSupplierQuoteTests.add_reply
    quote_fields = owner.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.selected, self.url = self.create_sourcing(self.client, self.csrf)
        self.past = (timezone.localdate() - timedelta(days=1)).isoformat()

    def estimate(self, **changes):
        form = FormFields(self.client.get(self.url), "archive_reverse").fields
        self.assertEqual(form["quantity"], "91.44")
        self.assertEqual(form["source_date"], timezone.localdate().isoformat())
        form.update(supplier="合成供应商甲", reference="B-01", source="目标价扣除模拟加工费",
                    currency="CNY", unit_price="2", tax_basis="excluded", tax_rate="0.1",
                    freight_basis="exworks", freight="9.144")
        form.update(changes)
        return form

    def test_delivery_scope_rank_tax_freight_and_freeze(self):
        past, _ = self.create_sourcing(self.client, self.csrf)
        old = self.add_reply(self.client, self.csrf, past, source_date=self.past, freight_basis="pingshan",
                             unit_price="3", freight="0", tax_basis="included", tax_rate="", sample_fee="0")
        regular = self.add_reply(self.client, self.csrf, self.selected, freight_basis="exworks")
        landed = self.add_reply(self.client, self.csrf, self.selected, supplier="模拟乙", unit="m", min_quantity="1",
                                moq_per_color="1", unit_price="2.56", tax_basis="included", tax_rate="",
                                sample_fee="0", freight="0", freight_basis="pingshan")
        legacy = self.add_reply(self.client, self.csrf, self.selected, unit_price="0.1", freight="0")
        page = self.client.get(self.url + "?history=1")
        groups = {g["destination"]: g for g in page.context["groups"]}
        self.assertEqual(set(groups), {"pingshan", "unspecified"})
        current = groups["pingshan"]
        # 91.44 m = 100 yd. Only merchandise is taxed; freight and sample fee are per batch.
        expected = ((100 * Decimal("2") * Decimal("1.10") + 10 + 5) / Decimal("91.44")).quantize(
            Decimal("0.000001"), rounding=ROUND_CEILING)
        self.assertEqual([(r["reply_id"], r["price"]) for r in current["offered"]],
                         [(landed.pk, "2.560000"), (regular.pk, str(expected))])
        self.assertEqual(current["trends"][0]["first"]["reply_id"], old.pk)
        self.assertEqual(current["trends"][0]["count"], 2)
        self.assertEqual(groups["unspecified"]["offered"][0]["reply_id"], legacy.pk)
        self.assertFalse(groups["unspecified"]["trends"])
        self.assertContains(page, "含运费到坪山")
        self.assertContains(page, "出厂另计到坪山")
        self.assertContains(page, "其他或目的地待核")
        self.assertContains(page, "<polyline", count=1)
        self.assertEqual(self.post(self.client, self.url,
                                   self.quote_fields(self.csrf, self.selected, regular)).status_code, 302)
        tier = BusinessQuoteDraft.objects.get().revisions.get().snapshot["supplier_basis"]["tiers"][0]
        self.assertEqual(tier["terms"]["freight_basis"], "exworks")
        self.assertEqual(tier["terms"]["freight"], "10")

    def test_reject_double_freight_and_keep_operator_input(self):
        fields = self.reply_fields(self.csrf, self.selected, freight_basis="pingshan")
        page = self.post(self.client, self.url, fields)
        self.assertContains(page, "不能重复加收", status_code=400)
        saved = FormFields(page, "add_reply").fields
        self.assertEqual(saved["freight_basis"], "pingshan")
        for basis in ("mixed", ["pingshan", "exworks"]):
            self.assertEqual(self.post(self.client, self.url, dict(fields, freight_basis=basis)).status_code, 400)
        self.assertFalse(OwnerSupplierReply.objects.exists())
        saved["freight"] = "0"
        self.assertEqual(self.post(self.client, self.url, saved).status_code, 302)
        self.assertEqual(OwnerSupplierReply.objects.get().terms["freight_basis"], "pingshan")

    def test_reverse_archive_is_separate_idempotent_and_never_a_supplier_reply(self):
        before, url = self.create_sourcing(self.client, self.csrf)
        data = self.estimate(source_date=self.past)
        for _ in range(2):
            self.assertEqual(self.post(self.client, url, data).status_code, 302)
        self.assertEqual(before.estimates.count(), 1)
        self.assertEqual(self.post(self.client, url, dict(data, freight="0")).status_code, 409)
        current = self.estimate(freight_basis="pingshan", freight="0", tax_basis="included", tax_rate="")
        response = self.post(self.client, self.url, current)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.endswith("?history=1#reverse-archive"))
        page = self.client.get(self.url + "?history=1")
        self.assertFalse(page.context["groups"])
        group, = page.context["reverse_groups"]
        self.assertEqual([r["price"] for r in group["rows"]], ["2.000000", "2.300000"])
        self.assertEqual(group["trends"][0]["source_count"], 2)
        self.assertContains(page, "目标价扣除模拟加工费")
        self.assertContains(page, "<polyline", count=1)
        self.assertFalse(OwnerSupplierReply.objects.exists())
        self.assertNotContains(self.client.get(self.url), 'name="reply_1"')
        actual = self.add_reply(self.client, self.csrf, self.selected, freight_basis="exworks")
        estimate = self.selected.estimates.get()
        page = self.client.get(self.url)
        self.assertContains(page, f'option value="{actual.pk}"')
        self.assertNotContains(page, f'option value="{estimate.pk}"')
        self.assertNotEqual(self.post(self.client, self.url,
                                     self.quote_fields(self.csrf, self.selected, estimate)).status_code, 302)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(self.post(peer, self.url, dict(current, csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(peer.get(self.url + "?history=1").status_code, 404)
        _, peer_url = self.create_sourcing(peer, token, owner=self.other_owner)
        self.assertFalse(peer.get(peer_url + "?history=1").context["reverse_groups"])
        clerk = EmailVerifiedClient()
        clerk.force_login(self.registrar)
        self.assertEqual(clerk.get(self.url + "?history=1").status_code, 403)

    def test_invalid_and_mismatched_estimates(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        data = self.estimate()
        for invalid in (dict(unit_price="0"), dict(quantity="91.4"), dict(tax_rate=""),
                        dict(tax_rate="1.01"), dict(freight_basis="pingshan"), dict(source_date=tomorrow),
                        dict(freight=""), dict(currency=""), dict(unit="yd"), dict(action="add_reply")):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.post(self.client, self.url, dict(data, **invalid)).status_code, 400)
        self.assertFalse(OwnerSupplierEstimate.objects.exists())
        for currency in ("CNY", "USD"):
            self.assertEqual(self.post(self.client, self.url,
                                       dict(data, request_key=uuid4().hex, currency=currency)).status_code, 302)
        groups = self.client.get(self.url + "?history=1").context["reverse_groups"]
        self.assertEqual([g["currency"] for g in groups], ["CNY", "USD"])
        self.assertFalse(any(g["trends"] for g in groups))
        for options in (dict(mode="dye"), dict(quantity="92")):
            _, link = self.create_sourcing(self.client, self.csrf, **options)
            self.assertFalse(self.client.get(link + "?history=1").context["reverse_groups"])
