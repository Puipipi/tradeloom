"""Explicit, synthetic owner rounds. No mail, order creation or remote writes."""
from datetime import timedelta
from decimal import Decimal
from html import unescape
import re
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteRevision, TradeOrder, TradeStep
from enterprise_portal.owner_quotes import OwnerQuoteError, create_quote, quote_snapshot_digest, revise_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink
from . import test_owner_quote_negotiation as existing


class QuoteRoundTests(EmailVerifiedTestCase):
    fixture = existing.NegotiationReviewTests
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    verified_client = fixture.verified_client
    payload = fixture.payload
    evidence = fixture.evidence
    post = staticmethod(fixture.post)
    reply_fields = fixture.reply_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)
        self.route = reverse("enterprise-owner-quote-drafts")
        self.draft, self.revision, _ = create_quote(self.owner, self.payload(), uuid4().hex)

    @property
    def url(self):
        return f"{self.route}?negotiation={self.revision.pk}"

    def decision(self, **changes):
        page = self.client.post(self.url, self.evidence(**changes))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["result"], page.context["form"].errors)
        self.assertContains(page, "记录本轮议价")
        self.assertContains(page, 'name="round_token"', count=1)
        token = re.search(r'name="round_token" value="([^"]+)"', page.content.decode())[1]
        return dict(action="negotiation_round", revision_id=str(self.revision.pk), round_token=unescape(token),
                    csrfmiddlewaretoken=self.csrf, round_price="3.15", buyer_price="",
                    round_date=timezone.localdate().isoformat(), round_reason="private-123 <note>", round_confirmed="yes")

    def test_three_rounds_and_current_only_buyer_copy(self):
        original = self.revision
        for number, (price, buyer) in enumerate([("3.15", ""), ("3.08", "2.39"), ("3.00", "2.93")], 2):
            prev = self.revision
            body = self.decision(peer_kind="factory")
            response = self.client.post(self.url, dict(body, round_price=price, buyer_price=buyer))
            self.assertEqual(response.status_code, 302)
            page = self.client.get(response.url)
            self.revision = self.draft.revisions.get(revision=number)
            snapshot = self.revision.snapshot
            self.assertEqual(self.revision.payload_digest, quote_snapshot_digest(snapshot))
            self.assertEqual(snapshot["calculation"]["tiers"][1], original.snapshot["calculation"]["tiers"][1])
            self.assertEqual(snapshot["calculation"]["tiers"][0]["unit_price"], price)
            self.assertEqual(snapshot["negotiation"]["buyer_price"], buyer)
            self.assertEqual(snapshot["negotiation"]["prior_digest"], prev.payload_digest)
            self.assertEqual(snapshot["negotiation"]["reference"]["first_margin"], "20.4126")
            self.assertContains(page, "private-123 &lt;note&gt;")
            self.assertContains(page, "工厂成品对客价")
            copy = re.search(r'<textarea aria-label="给客户的报价文字"[^>]*>(.*?)</textarea>', page.content.decode(), re.S)[1]
            self.assertIn(price + " CNY", copy)
            for value in ("private-123", "合成核对记录", "2.507", "还价", "REF-001", "毛利", "2.39", "2.93"):
                self.assertNotIn(value, copy)
        reread = self.client.get(f"{self.route}?draft={self.draft.pk}&revision=3")
        self.assertContains(reread, "客户还价 2.39")
        self.assertNotContains(reread, 'aria-label="给客户的报价文字"')
        self.assertFalse(ErpNextDraftOperation.objects.exists())
        self.assertFalse(OwnerQuoteErpDraftLink.objects.exists())
        self.assertFalse(TradeOrder.objects.exists())
        self.assertEqual(self.draft.revisions.count(), 4)
        _, edited, _ = revise_quote(self.owner, self.draft.pk, self.payload(), 4, uuid4().hex)
        self.assertNotIn("negotiation", edited.snapshot)

    def test_bound_token_validation_floor_stale_and_replay(self):
        body = self.decision()
        for changes in (dict(round_price="2.50"), dict(round_price="3.017"), dict(round_confirmed=""),
                        dict(round_price=["3", "3.11"]), dict(round_token=body["round_token"] + "x"),
                        dict(round_reason=""), dict(round_date="2099-01-01"), dict(buyer_price="-1"),
                        dict(cost_1="0"), dict(round_price="NaN"), dict(revision_id=str(uuid4()))):
            result = self.client.post(self.url, dict(body, **changes))
            self.assertEqual(result.status_code, 400, changes)
        self.assertEqual(self.client.post(self.url, dict(body, csrfmiddlewaretoken="")).status_code, 403)
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(body, csrfmiddlewaretoken=token)).status_code, 404)
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate()+timedelta(days=8)):
            self.assertEqual(self.client.post(self.url, body).status_code, 409)
        self.assertEqual(self.draft.revisions.count(), 1)
        self.assertEqual(self.client.post(self.url, body).status_code, 302)
        self.assertEqual(self.client.post(self.url, body).status_code, 409)
        self.assertEqual(self.draft.revisions.count(), 2)

    def test_disputed_trade_source_blocks_preview_and_late_save(self):
        body = self.decision()
        order = TradeOrder.objects.create(owner=self.owner, number="test-dispute", customer="synthetic",
                                          currency="CNY", due=timezone.localdate())
        TradeStep.objects.create(order=order, actor=self.owner, kind="draft",
                                 details={"draft": str(self.draft.pk), "cost": "999999"})
        page = self.client.get(f"{self.route}?draft={self.draft.pk}")
        self.assertNotContains(page, "?negotiation=")
        self.assertNotContains(page, 'aria-label="给客户的报价文字"')
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.assertEqual(self.client.post(self.url, body).status_code, 409)
        self.assertEqual(self.draft.revisions.count(), 1)

    def test_no_overlap_is_never_a_recommendation_and_hold_is_recordable(self):
        fields = self.decision(retail_high="2.79")
        self.assertEqual(self.client.post(self.url, dict(fields, round_price="3.13")).status_code, 302)
        note = self.draft.revisions.last().snapshot["negotiation"]
        self.assertEqual(note["comparison"], "没有共同参考区间")
        self.assertNotIn("first", note["reference"])
        self.assertEqual(Decimal(note["difference"]), 0)

    def test_supplier_proof_and_manual_conversion_controls(self):
        supplier = existing.sourcing.OwnerSupplierQuoteTests
        request, url = supplier.create_sourcing(self, self.client, self.csrf)
        reply = supplier.add_reply(self, self.client, self.csrf, request)
        self.assertEqual(self.post(self.client, url, supplier.quote_fields(self, self.csrf, request, reply)).status_code, 302)
        self.revision = BusinessQuoteRevision.objects.exclude(pk=self.revision.pk).get()
        prior = self.revision.snapshot
        fields = self.decision(quantity="91.44", break_even="2.90", history="3.10", peer="3.20",
                               **{k+"_unit":"m" for k in ("history","peer","retail","break_even")})
        self.assertEqual(self.client.post(self.url, fields).status_code, 302)
        current = self.revision.draft.revisions.last().snapshot
        self.assertEqual(current["supplier_basis"], prior["supplier_basis"])
        self.assertEqual(current["origin"], prior["origin"])
        with self.assertRaises(OwnerQuoteError):
            revise_quote(self.owner, self.revision.draft_id, self.payload(), 2, uuid4().hex)

    def test_preview_cannot_be_used_to_change_a_different_draft_or_rewrite_history(self):
        fields = self.decision()
        first = self.revision
        _, self.revision, _ = create_quote(self.owner, self.payload(), uuid4().hex)
        moved = dict(fields, revision_id=str(self.revision.pk))
        self.assertEqual(self.client.post(self.url, moved).status_code, 400)
        self.revision = first
        with patch("django.core.signing.time.time", return_value=4102444800):
            self.assertEqual(self.client.post(self.url, fields).status_code, 400)
        revise_quote(self.owner, self.draft.pk, self.payload(), 1, uuid4().hex)
        self.assertEqual(self.client.post(self.url, fields).status_code, 409)
        self.assertEqual(self.draft.revisions.count(), 2)

    def test_inconsistent_totals_even_with_matching_digest_block_preview(self):
        snapshot = self.revision.snapshot
        snapshot["calculation"]["tiers"][0]["tier_total"] = "1"
        self.revision = self.draft.revisions.create(owner=self.owner, snapshot=snapshot, revision=2,
            request_key=uuid4().hex, payload_digest=quote_snapshot_digest(snapshot))
        self.draft.latest_revision = 2
        self.draft.save()
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.assertNotContains(self.client.get(f"{self.route}?draft={self.draft.pk}"), "?negotiation=")
