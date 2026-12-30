"""Read-only negotiation review on a synthetic owner quote revision."""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision, QuoteWorkingCopy
from enterprise_portal.owner_quotes import create_quote, revise_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink
from . import test_owner_quotes as quotes, test_owner_supplier_quotes as sourcing


class NegotiationReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerQuoteTests.verified_client
    payload = quotes.OwnerQuoteTests.payload
    post = staticmethod(sourcing.OwnerSupplierQuoteTests.post)
    reply_fields = sourcing.OwnerSupplierQuoteTests.reply_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)
        self.route = reverse("enterprise-owner-quote-drafts")
        self.draft, self.revision, _ = create_quote(self.owner, self.payload(), uuid4().hex)
        self.detail = f"{self.route}?draft={self.draft.pk}&revision=1"
        self.review = f"{self.route}?negotiation={self.revision.pk}"

    def evidence(self, quantity="10", **changes):
        data = dict(csrfmiddlewaretoken=self.csrf, action="negotiation", revision_id=str(self.revision.pk),
                    quantity=quantity, history="2.801", peer="3.178", retail_low="2.70", retail_high="3.151",
                    break_even="2.507", confirmed="yes")
        for key in ("history", "peer", "retail", "break_even"):
            data.update({key+"_quantity": quantity, key+"_unit": "卷", key+"_currency": "CNY",
                         key+"_source": "合成核对记录-" + key})
        return {**data, **changes}

    def preview(self, status=200, **changes):
        def snapshot():
            return [list(model.objects.order_by("pk").values()) for model in (
                BusinessQuoteDraft, BusinessQuoteRevision, QuoteWorkingCopy, OwnerQuoteErpDraftLink,
                ErpNextDraftOperation)]
        before = snapshot()
        page = self.client.post(self.review, self.evidence(**changes))
        self.assertEqual(before, snapshot())
        self.assertEqual(page.status_code, status)
        return page

    def test_saved_version_opens_a_separate_private_non_saving_form(self):
        detail = self.client.get(self.detail)
        self.assertContains(detail, f'href="?negotiation={self.revision.pk}"')
        review = self.client.get(self.review)
        self.assertContains(review, "首报与让步试算")
        self.assertContains(review, 'href="{}"'.format(reverse("enterprise-workbench-overview")))
        self.assertContains(review, f'href="?draft={self.revision.draft_id}"')
        self.assertContains(review, 'name="quantity"', count=1)
        self.assertContains(review, "2.50 CNY/卷")
        self.assertIn("no-store", review["Cache-Control"])
        for marker in ("quote-working.js", "keep_input", "erpnext_create_draft", 'value="revise"',
                       'value="create"', "request_key", "owner-quote-form"):
            self.assertNotContains(review, marker)
        self.assertIsNone(review.context.get("result"))

    def test_offer_is_the_upper_common_tick_and_floor_stays_distinct(self):
        page = self.preview()
        result = page.context["result"]
        self.assertEqual((result["first"], result["lower"], result["room"], result["floor"]),
                         (D("3.15"), D("2.81"), D("0.34"), D("2.51")))
        for amount in ("3.15", "2.81", "0.34", "2.51"):
            self.assertContains(page, amount)
        self.assertContains(page, "不会")
        self.assertNotContains(self.client.get(self.detail), "合成核对记录")
        self.assertIsNone(self.client.get(self.review).context.get("result"))

    def test_each_boundary_can_bind_and_zero_concession_is_valid(self):
        for fields, first, lower in (
            (dict(history="3.50", peer="2.6", retail_low="2.843"), "3.15", "2.85"),
            (dict(peer="3.115", break_even="3.011"), "3.11", "3.02"),
            (dict(peer="3.11", history="3.11"), "3.11", "3.11"),
            (dict(quantity="100", history="2.20", break_even="2.203", retail_low="2.2"), "3.15", "2.21"),
        ):
            with self.subTest(fields=fields):
                result = self.preview(**fields).context["result"]
                self.assertEqual((result["first"], result["lower"], result["room"]),
                                 (D(first), D(lower), D(first) - D(lower)))

    def test_no_overlap_or_no_tick_never_fabricates_a_price(self):
        for changes in (dict(break_even="3.2"), dict(retail_high="2.79"),
                        dict(history="3.141", peer="3.149"), dict(retail_low="3.15", retail_high="3.15",
                                                               break_even="3.1501")):
            with self.subTest(changes=changes):
                page = self.preview(**changes)
                result = page.context["result"]
                self.assertIn("floor", result)
                self.assertNotIn("first", result)
                self.assertNotIn("room", result)
                self.assertContains(page, "暂不建议首报")

    def test_every_source_needs_comparable_amount_quantity_currency_and_unit(self):
        for key in ("history", "peer", "retail", "break_even"):
            for suffix, value in (("_currency", "USD"), ("_quantity", "100"), ("_unit", "米"),
                                  ("_source", "")):
                field = key + suffix
                with self.subTest(field=field):
                    page = self.preview(**{field: value})
                    self.assertIn(field, page.context["form"].errors)
                    self.assertIsNone(page.context.get("result"))
        for field, value in (("confirmed", ""), ("confirmed", "no"), ("quantity", "20"),
                             ("break_even", "2.499"), ("history", "NaN"), ("peer", ""),
                             ("retail_low", "4"), ("retail_high", "0"), ("retail_low", "1.000000001")):
            with self.subTest(field=field, value=value):
                page = self.preview(**{field: value})
                self.assertTrue(page.context["form"].errors)
                self.assertIsNone(page.context.get("result"))

    def test_stale_expired_and_foreign_versions_cannot_supply_a_basis(self):
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.review).status_code, 404)
        self.assertEqual(peer.post(self.review, self.evidence(csrfmiddlewaretoken=token)).status_code, 404)
        registrar, _ = self.verified_client(self.registrar)
        self.assertEqual(registrar.get(self.review).status_code, 403)
        self.assertEqual(EmailVerifiedClient().get(self.review).status_code, 302)
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate() + timedelta(days=8)):
            self.preview(status=409)
        _, latest, _ = revise_quote(self.owner, self.draft.pk, self.payload(cost_1="3"), 1, uuid4().hex)
        self.preview(status=409)
        history = self.client.get(self.detail)
        self.assertNotContains(history, "?negotiation=")
        self.assertContains(history, self.revision.snapshot["item_label"])
        self.assertContains(self.client.get(self.detail[:-1] + "2"), f"?negotiation={latest.pk}")

    def test_duplicate_fields_wrong_id_and_write_actions_are_rejected(self):
        self.preview(status=403, csrfmiddlewaretoken="")
        for changes in (dict(action="revise"), dict(action="erpnext_create_draft"), dict(cost_1="0.01"),
                        dict(quantity=["10", "100"]), dict(history=["1", "3"]), dict(revision_id=str(uuid4()))):
            self.preview(status=400, **changes)
        self.assertEqual(self.client.get(self.review + "&negotiation=" + str(uuid4())).status_code, 404)
        self.assertEqual(self.client.get(self.review + "&draft=" + str(self.draft.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.route + "?negotiation=bad").status_code, 404)

    def test_incomplete_or_inconsistent_snapshot_cannot_offer_a_price(self):
        from enterprise_portal.owner_quotes import quote_snapshot_digest
        for changes in (dict(quote_unit=""), dict(basis_currency="USD"), dict(valid_until=None),
                        dict(basis_evidence=""), dict(calculation={"precision": 2, "tiers": []})):
            with self.subTest(changes=changes):
                snapshot = {**self.revision.snapshot, **changes}
                digest = quote_snapshot_digest(snapshot)
                draft = BusinessQuoteDraft.objects.create(owner=self.owner, latest_revision=1,
                                                          create_request_key=uuid4().hex, create_payload_digest=digest)
                revision = draft.revisions.create(owner=self.owner, revision=1, snapshot=snapshot,
                                                  request_key=uuid4().hex, payload_digest=digest)
                page = self.client.get(f"{self.route}?negotiation={revision.pk}")
                self.assertEqual(page.status_code, 409)
                self.assertNotContains(page, 'name="history"', status_code=409)

    def test_supplier_precision_retains_quote_unit_and_provenance(self):
        from .test_owner_supplier_quotes import OwnerSupplierQuoteTests as supplier
        request, url = supplier.create_sourcing(self, self.client, self.csrf)
        reply = supplier.add_reply(self, self.client, self.csrf, request)
        fields = supplier.quote_fields(self, self.csrf, request, reply)
        self.assertEqual(self.post(self.client, url, fields).status_code, 302)
        self.revision = BusinessQuoteRevision.objects.exclude(pk=self.revision.pk).get()
        self.review = f"{self.route}?negotiation={self.revision.pk}"
        self.assertIn("supplier_basis", self.revision.snapshot)
        self.assertEqual(self.revision.snapshot["quote_unit"], "m")
        rows = {key+"_unit": "m" for key in ("history", "peer", "retail", "break_even")}
        data = dict(rows, quantity="91.44", break_even="2.90", history="3.10", peer="3.20")
        page = self.preview(**data)
        self.assertEqual(page.context["result"]["first"], D("3.15"))
        rejected = self.preview(**dict(data, peer_unit="yd"))
        self.assertIn("peer_unit", rejected.context["form"].errors)
        self.assertIsNone(rejected.context.get("result"))
