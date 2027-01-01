"""Correct only the mistaken control using the actual returned sourcing form."""
from datetime import timedelta
from html.parser import HTMLParser
from unittest.mock import patch

from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, OwnerSupplierReply
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as existing


class FormFields(HTMLParser):
    def __init__(self, page, action):
        super().__init__()
        self.fields, self.current, self.control = None, None, None
        self.action = action
        self.feed(page.content.decode())

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.current = {}
        if self.current is None:
            return
        name = a.get("name")
        if tag == "input" and name:
            if a.get("type") == "checkbox":
                self.current.setdefault(name, [])
                if "checked" in a:
                    self.current[name].append(a["value"])
            else:
                self.current[name] = a.get("value", "")
        elif tag in ("select", "textarea") and name:
            self.control = name
            if tag == "textarea":
                self.current[name] = ""
        elif tag == "option" and self.control and (self.control not in self.current or "selected" in a):
            self.current[self.control] = a["value"]

    def handle_data(self, data):
        if self.control == "source":
            self.current["source"] += data

    def handle_endtag(self, tag):
        if tag in ("select", "textarea"):
            self.control = None
        if tag == "form":
            if self.current.get("action") == self.action:
                self.fields = self.current
            self.current = None


class SupplierSourcingRetryTests(EmailVerifiedTestCase):
    def test_optional_duration_does_not_submit_or_default_an_expiry(self):
        client, csrf = self.verified_client()
        _, url = self.create_sourcing(client, csrf)
        page = client.get(url)
        self.assertContains(page, 'data-today="' + timezone.localdate().isoformat() + '"')
        self.assertContains(page, 'id="reply-duration" hidden', count=1)
        self.assertContains(page, 'id="reply-days"', count=1)
        self.assertContains(page, 'reply-duration.js', count=1)
        fields = FormFields(page, "add_reply").fields
        self.assertEqual(fields["valid_until"], "")
        self.assertEqual(fields["source_date"], timezone.localdate().isoformat())
        self.assertNotIn("reply-days", fields)

    setUpTestData = classmethod(existing.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = existing.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(existing.OwnerSupplierQuoteTests.post)
    create_sourcing = existing.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = existing.OwnerSupplierQuoteTests.reply_fields
    add_reply = existing.OwnerSupplierQuoteTests.add_reply
    quote_fields = existing.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.record, self.url = self.create_sourcing(self.client, self.csrf, second="182.88")

    def retry(self, submitted, status=400):
        page = self.post(self.client, self.url, submitted)
        self.assertEqual(page.status_code, status)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        fields = FormFields(page, submitted["action"]).fields
        self.assertTrue(fields)
        return page, fields

    def check_editable(self, fields, submitted):
        self.assertEqual([k for k, v in submitted.items()
                          if k != "csrfmiddlewaretoken" and fields.get(k) != v], [])

    def test_add_reply_correct_only_freight_and_preserve_subset_and_evidence(self):
        data = self.reply_fields(self.csrf, self.record, quantity="182.88", freight="2O",
            supplier='Sample "A" & B', source="Test\n</textarea><b>private</b>",
            source_date=(timezone.localdate() - timedelta(days=2)).isoformat(),
            sample_fee="0", sample_fee_included_in_quote="no", sample_status="passed", delivery_status="possible")
        page, fields = self.retry(data)
        self.assertFalse(self.record.replies.exists())
        self.assertNotContains(page, "<b>private</b>", status_code=400)
        self.check_editable(fields, data)
        fields["freight"] = "20"
        for _ in range(2):
            self.assertEqual(self.post(self.client, self.url, fields).status_code, 302)
        saved = self.record.replies.get()
        self.assertEqual(saved.terms["applies_to"], ["182.88"])
        self.assertEqual(saved.terms["source"], data["source"])
        self.assertEqual(saved.terms["freight"], "20")
        self.assertFalse(saved.terms["sample_fee_included_in_quote"])

    def test_empty_subset_stays_empty_and_conflicting_terms_require_review(self):
        data = self.reply_fields(self.csrf, self.record, applies_to=[], mode="dye",
            specification="Conflicting", sample_status="failed", delivery_status="impossible")
        _, fields = self.retry(data)
        self.check_editable(fields, data)
        fields["applies_to"] = ["91.44", "182.88"]
        _, again = self.retry(fields)
        self.check_editable(again, fields)
        self.assertFalse(self.record.replies.exists())

    def quote(self):
        a = self.add_reply(self.client, self.csrf, self.record, reference="ALT-A",
                           applies_to=["91.44", "182.88"])
        b = self.add_reply(self.client, self.csrf, self.record, reference="ALT-B",
                           applies_to=["182.88"], unit="m")
        data = self.quote_fields(self.csrf, self.record, a)
        data.update(reply_2=str(b.pk), quantity_2="182.88", margin_2="101",
                    price_precision="3", budget_yards_per_metre="1.1")
        return data

    def test_quote_correct_margin_preserves_selected_alternatives_and_budget(self):
        data = self.quote()
        page, fields = self.retry(data)
        self.check_editable(fields, data)
        self.assertEqual(FormFields(page, "add_reply").fields["valid_until"], "")
        fields["margin_2"] = "25"
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        for _ in range(2):
            self.assertEqual(self.post(self.client, self.url, fields).status_code, 302)
        snap = BusinessQuoteDraft.objects.get().revisions.get().snapshot
        basis = snap["supplier_basis"]["tiers"]
        self.assertEqual([row["terms"]["reference"] for row in basis], ["ALT-A", "ALT-B"])
        self.assertEqual(basis[0]["budget_yards_per_metre"], "1.1")
        self.assertNotIn("budget_yards_per_metre", basis[1])

    def test_invalid_selection_does_not_bind_to_another_tier_owner_or_expired_offer(self):
        data = self.quote()
        other, _ = self.create_sourcing(self.client, self.csrf)
        wrong = self.add_reply(self.client, self.csrf, other, reference="OTHER-RECORD")
        peer, token = self.verified_client(self.other_owner)
        foreign, foreign_url = self.create_sourcing(peer, token, owner=self.other_owner)
        peer_data = self.reply_fields(token, foreign, reference="OTHER-OWNER")
        self.assertEqual(self.post(peer, foreign_url, peer_data).status_code, 302)
        foreign_reply = OwnerSupplierReply.objects.get(owner=self.other_owner)
        for reply_id, status in ((str(wrong.pk), 404), (str(foreign_reply.pk), 404), (data["reply_2"], 400)):
            with self.subTest(status=status):
                page, fields = self.retry({**data, "reply_1": reply_id}, status)
                self.assertEqual(fields["reply_1"], "")
                self.assertEqual(fields["reply_2"], data["reply_2"])
                self.assertEqual(fields["margin_1"], data["margin_1"])
                for label in ("OTHER-RECORD", "OTHER-OWNER", str(wrong.pk), str(foreign_reply.pk)):
                    self.assertNotContains(page, label, status_code=status)
        self.assertEqual(self.post(peer, self.url, {**data, "csrfmiddlewaretoken": token}).status_code, 404)
        with patch("django.utils.timezone.localdate", return_value=timezone.localdate() + timedelta(days=15)):
            _, fields = self.retry({**data, "valid_until": (timezone.localdate() + timedelta(days=1)).isoformat()}, 409)
            self.assertEqual([fields["reply_1"], fields["reply_2"]], ["", ""])
            self.assertEqual(fields["margin_1"], "20")
            self.assertNotIn("budget_yards_per_metre", fields)

    def test_coverage_date_and_hidden_quantity_mismatch_cannot_replace_choices(self):
        data = self.quote()
        _, fields = self.retry({**data, "quote_currency": "USD"})
        self.assertEqual(fields["quote_currency"], "USD")
        self.assertEqual([fields["reply_1"], fields["reply_2"]], ["", ""])
        late = {**data, "valid_until": (timezone.localdate() + timedelta(days=15)).isoformat()}
        _, fields = self.retry(late, 409)
        self.assertEqual(fields["valid_until"], late["valid_until"])
        self.assertEqual([fields["reply_1"], fields["reply_2"]], ["", ""])
        _, fields = self.retry({**data, "quantity_1": "182.88", "quantity_2": "91.44"})
        self.assertEqual([fields["quantity_1"], fields["quantity_2"]], ["91.44", "182.88"])
        self.assertEqual([fields["reply_1"], fields["reply_2"], fields["margin_1"], fields["margin_2"]], [""] * 4)

    def test_used_keys_and_malformed_submissions_are_not_presented_as_retries(self):
        data = self.reply_fields(self.csrf, self.record)
        _, malformed = self.retry({**data, "freight": ["2", "3"]})
        self.assertEqual(malformed["source"], "")
        self.assertEqual(self.post(self.client, self.url, data).status_code, 302)
        _, conflict = self.retry({**data, "source": "Different reply"}, 409)
        self.assertEqual(conflict["source"], "")
        self.assertNotEqual(conflict["request_key"], data["request_key"])
        self.assertEqual(self.record.replies.count(), 1)
        quote = {**self.quote(), "margin_2": "25"}
        self.assertEqual(self.post(self.client, self.url, quote).status_code, 302)
        page = self.post(self.client, self.url, {**quote, "margin_2": "26"})
        self.assertEqual(page.status_code, 409)
        fields = FormFields(page, "create_customer_quote").fields
        self.assertEqual(fields["margin_2"], "")
        self.assertNotEqual(fields["request_key"], quote["request_key"])
        self.assertEqual(BusinessQuoteDraft.objects.get().revisions.count(), 1)
