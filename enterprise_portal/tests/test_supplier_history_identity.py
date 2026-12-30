"""A repeated supplier label is evidence of text equality only."""
from datetime import timedelta
from decimal import Decimal
from html import escape
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, OwnerSupplierReply, TradeContact
from enterprise_portal.owner_supplier_quotes import add_supplier_reply
from enterprise_portal.supplier_history import history
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.customers.service import reassign_alias
from workbench.models import Customer, CustomerAlias
from . import test_owner_supplier_quotes as fixtures


class SupplierHistoryIdentityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client
    create_sourcing = fixtures.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = fixtures.OwnerSupplierQuoteTests.reply_fields
    quote_fields = fixtures.OwnerSupplierQuoteTests.quote_fields
    post = staticmethod(fixtures.OwnerSupplierQuoteTests.post)

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.directory = reverse("enterprise-trade-operations") + "?directory=suppliers"
        self.at = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)

    def request_terms(self, **kwargs):
        return self.create_sourcing(self.client, self.csrf, **kwargs)

    def reply(self, request, evidence, price, **changes):
        args = dict(supplier="Twin", reference="REPEAT", source=evidence, unit_price=price, unit="m",
                    min_quantity="1", moq_per_color="1", freight="0", sample_fee="0",
                    tax_basis="included", tax_rate="")
        args.update(changes)
        data = self.reply_fields(self.csrf, request, **args)
        self.at += timedelta(seconds=1)
        with patch.object(timezone, "now", return_value=self.at):
            return add_supplier_reply(request.owner, request.pk, data, data["applies_to"])[0]

    def page(self, url):
        page = self.client.get(url + "?history=1")
        self.assertEqual(page.status_code, 200)
        return page

    def test_same_text_across_independent_requests_is_explicitly_a_label_sample(self):
        past, old_url = self.request_terms()
        selected, url = self.request_terms()
        label = 'Twin & <North>'
        old = self.reply(past, "independent A", "1.8288", supplier=label, unit="yd",
                         source_date=(timezone.localdate() - timedelta(days=4)).isoformat())
        new = self.reply(selected, "independent B", "2.50", supplier=label)
        page = self.page(url)
        group, = page.context["groups"]
        trend, = group["trends"]
        self.assertEqual((trend["name"], trend["count"]), (label, 2))
        self.assertEqual((trend["low"], trend["high"]), ("2.000000", "2.500000"))
        self.assertEqual((trend["first"]["source"], trend["last"]["source"]), (old.sourcing_id, new.sourcing_id))
        self.assertContains(page, "原价 1.8288 CNY/yd")
        self.assertContains(page, "原价 2.50 CNY/m")
        self.assertContains(page, "REPEAT · 查看原询价", count=2)
        for link in (url, old_url):
            self.assertContains(page, f'href="{link}">REPEAT · 查看原询价</a>', count=1)
        self.assertContains(page, "<polyline", count=1)
        self.assertNotContains(page, label)
        self.assertNotContains(page, "independent A")
        self.observed = dict(replies=trend["count"], sources=trend.get("source_count"),
                             factory_wording="各厂纵轴" in page.content.decode(),
                             warning="同名可能是不同厂家" in page.content.decode())
        self.assertEqual(self.observed, dict(replies=2, sources=2, factory_wording=False, warning=True))
        self.assertContains(page, escape(label) + " · 同名回复 2 条 · 来自 2 份询价")
        self.assertContains(page, 'aria-label="' + escape(label) + ' · 同名回复的单位成本对比"')
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_history_positions_match_each_original_inquiry_even_after_sorting(self):
        past, old_url = self.request_terms()
        selected, url = self.request_terms()
        prior = self.reply(past, "Old first", "3.10")
        older = self.reply(past, "Old second", "2.90")
        blocked = self.reply(selected, "Minimum too high", "1.80", min_quantity="120")
        expensive = self.reply(selected, "Current A", "2.80")
        cheaper = self.reply(selected, "Current B", "2.20")
        page = self.page(url)
        group, = page.context["groups"]
        self.assertEqual([r["terms"]["unit_price"] for r in group["offered"]], ["2.20", "2.80"])
        self.assertEqual(group["trends"][0]["count"], 4)
        expected = [(cheaper, 3), (expensive, 2), (blocked, 1), (older, 2), (prior, 1)]
        rows = group["offered"] + group["others"]
        self.observed = dict(numbers=[r.get("reply_number") for r in rows],
                             exact_replies=all(r.get("reply_id") == item.pk for r, (item, _) in zip(rows, expected)))
        self.assertEqual(self.observed, dict(numbers=[3, 2, 1, 2, 1], exact_replies=True))
        for row, (reply, number) in zip(rows, expected):
            target = url if reply.sourcing_id == selected.pk else old_url
            self.assertEqual(row["source"], reply.sourcing_id)
            actual = self.client.get(target).context["replies"][number - 1]
            self.assertEqual((actual.pk, actual.terms), (row["reply_id"], row["terms"]))
            self.assertContains(page, f'href="{target}">REPEAT · 查看原询价</a> · 回复 {number}', count=1)
            self.assertContains(page, f'aria-label="查看原询价，核对回复 {number}，报价编号 REPEAT"')

    def test_one_inquiry_can_have_multiple_namesake_replies_and_a_frozen_quote(self):
        selected, url = self.request_terms()
        chosen = self.reply(selected, "Quote A", "2.80")
        fields = self.quote_fields(self.csrf, selected, chosen)
        self.assertEqual(self.post(self.client, url, fields).status_code, 302)
        revision = BusinessQuoteDraft.objects.get().revisions.get()
        frozen = revision.snapshot
        other = self.reply(selected, "Quote B", "2.50")
        page = self.page(url)
        self.assertEqual(self.post(self.client, url, {**fields, "reply_1": str(other.pk)}).status_code, 409)
        revision.refresh_from_db()
        self.assertEqual(revision.snapshot, frozen)
        basis = frozen["supplier_basis"]
        line, = basis["tiers"]
        self.assertEqual((basis["sourcing_id"], line["reply_id"], line["reply_digest"]),
                         (str(selected.pk), str(chosen.pk), chosen.payload_digest))
        self.assertEqual((line["terms"]["unit_price"], line["terms"]["unit"]), ("2.80", "m"))
        self.assertEqual(Decimal(line["unit_cost"]), Decimal("2.80"))
        self.assertEqual(OwnerSupplierReply.objects.count(), 2)
        trend, = page.context["groups"][0]["trends"]
        self.observed = dict(frozen_price=line["terms"]["unit_price"], replies=trend["count"],
                             sources=trend.get("source_count"))
        self.assertEqual(self.observed, dict(frozen_price="2.80", replies=2, sources=1))
        self.assertContains(page, "Twin · 同名回复 2 条 · 来自 1 份询价")

    def test_directory_rename_and_reuse_do_not_rewrite_owner_history(self):
        outgoing = dict(label="Twin", specialty="Ribbon", source="Directory A", status="合作中",
                        csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.directory, outgoing).status_code, 302)
        card = TradeContact.objects.get(owner=self.owner, kind="suppliers")
        past, old_url = self.request_terms()
        old = self.reply(past, "Prior evidence", "2.80")
        edit = self.directory + f"&edit={card.pk}"
        rename = dict(outgoing, label="Twin Revised", version=str(card.version))
        self.assertEqual(self.client.post(edit, rename).status_code, 302)
        self.assertContains(self.client.post(edit, {**rename, "label":"Stale"}), "资料已更新")
        card.refresh_from_db()
        self.assertEqual((card.label, card.version), ("Twin Revised", 2))
        self.assertEqual(self.client.post(self.directory, {**outgoing, "source":"Directory B"}).status_code, 302)
        replacement = TradeContact.objects.get(owner=self.owner, label="Twin")
        self.assertNotEqual(card.pk, replacement.pk)
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(edit).status_code, 404)
        self.assertEqual(peer.post(self.directory, {**outgoing, "csrfmiddlewaretoken":token}).status_code, 302)
        foreign, foreign_url = self.create_sourcing(peer, token, owner=self.other_owner)
        self.reply(foreign, "Peer", "7.70")
        selected, url = self.request_terms()
        self.reply(selected, "New contact", "2.50")
        self.reply(selected, "Renamed text", "2.20", supplier=card.label)
        self.assertEqual(peer.get(old_url + "?history=1").status_code, 404)
        self.assertEqual(self.client.get(foreign_url + "?history=1").status_code, 404)
        page = self.page(url)
        group, = page.context["groups"]
        self.assertEqual([(t["name"], t["count"]) for t in group["trends"]], [("Twin", 2)])
        self.assertEqual([r["terms"]["supplier"] for r in group["offered"]], ["Twin Revised", "Twin"])
        self.assertEqual([r["source"] for r in group["others"]], [past.pk])
        self.assertNotContains(page, "7.70")
        self.assertNotContains(page, foreign_url)
        self.assertEqual(OwnerSupplierReply.objects.get(pk=old.pk).terms, old.terms)
        self.assertEqual(old.terms["supplier"], "Twin")
        self.observed = dict(card_version=card.version, reused_label=True, scoped_rows=3, peer_denied=True)

    def test_customer_alias_decisions_are_not_supplier_bindings(self):
        first, second = [Customer.objects.create(display_name=name) for name in ("Buyer A", "Buyer B")]
        alias = CustomerAlias.objects.create(customer=first, raw_text="Twin", normalized_text="twin",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        selected, url = self.request_terms()
        self.reply(selected, "North", "2.50")
        self.reply(selected, "South", "2.20")
        before = self.page(url).context["groups"]
        reassign_alias(alias.pk, second.pk, "Synthetic customer reassignment")
        alias.refresh_from_db()
        self.assertEqual(alias.customer_id, second.pk)
        self.assertEqual(alias.decision_history.get().from_customer_id, first.pk)
        self.assertEqual(self.page(url).context["groups"], before)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_like_for_like_controls_and_explicit_reply_only(self):
        selected, url = self.request_terms()
        eligible = self.reply(selected, "Chosen", "2.50")
        self.reply(selected, "Different name", "2.11", supplier="twin")
        self.reply(selected, "Different currency", "3.30", currency="USD")
        other_qty, _ = self.request_terms(quantity="120")
        self.reply(other_qty, "Another size", "4.40", quantity="120")
        other_mode, _ = self.request_terms(mode="dye")
        self.reply(other_mode, "Different terms", "5.50", mode="dye")
        group, usd = self.page(url).context["groups"]
        self.assertEqual([group["currency"], usd["currency"]], ["CNY", "USD"])
        self.assertEqual([g["trends"] for g in (group, usd)], [[], []])
        self.assertEqual([r["terms"]["supplier"] for r in group["offered"]], ["twin", "Twin"])
        self.assertEqual(len(usd["offered"]), 1)
        self.assertFalse(group["others"] or usd["others"])
        fields = self.quote_fields(self.csrf, selected, eligible)
        self.assertEqual(self.post(self.client, url, {**fields, "reply_1":"Twin"}).status_code, 404)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_reply_number_precedes_the_200_history_limit(self):
        past, _ = self.request_terms()
        selected, _ = self.request_terms()
        # Minimal over-limit fixture. The oldest response still counts on its original page.
        for i in range(201):
            if i == 100:
                # History is newest-first, but both screens break timestamp ties by ascending UUID.
                self.at -= timedelta(seconds=1)
            self.reply(past, f"Source {i+1}", "2.50")
        original = list(past.replies.filter(owner=self.owner))
        self.assertEqual(original[99].created_at, original[100].created_at)
        with self.assertNumQueries(2):
            result = history(self.owner, selected)
        self.assertTrue(result["truncated"])
        group, = result["groups"]
        self.assertEqual((len(group["others"]), group["trends"][0]["count"]), (200, 200))
        numbers = [r.get("reply_number") for r in group["others"]]
        self.observed = dict(newest=numbers[0], oldest=numbers[-1], distinct=len(set(numbers)))
        self.assertEqual(self.observed, dict(newest=201, oldest=2, distinct=200))
        self.assertCountEqual(numbers, range(2, 202))
        for row in group["others"]:
            self.assertEqual(original[row["reply_number"] - 1].pk, row["reply_id"])
