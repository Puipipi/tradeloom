"""PostgreSQL races at the workbook mapping and evidence boundaries."""
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from html import unescape
from queue import Queue
import re
from unittest import skipUnless
from urllib.parse import urljoin
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from enterprise_portal.models import (
    BusinessQuoteDraft, OwnerQuoteSourcing, OwnerSupplierReply, WorkbookCustomerCandidate,
    WorkbookImport, WorkbookPlanSourceCandidate,
)
from enterprise_portal.testing import EmailVerifiedClient
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.models import Customer, CustomerAlias, CustomerEvent
from . import test_owner_supplier_quotes as supplier
from . import test_workbook_quote_return as workbook


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks and pg_blocking_pids")
class WorkbookConcurrencyTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        # Reuse the same synthetic XLSX and verified requests without TestCase's wrapping transaction.
        self.fx = fx = workbook.WorkbookQuoteReturnTests()
        self.addCleanup(fx.doCleanups)
        fx.setUpTestData.__func__(fx)
        fx.setUp()
        self.second = EmailVerifiedClient(enforce_csrf_checks=True)
        self.second.force_login(fx.owner)
        self.assertEqual(self.second.get(fx.listing).status_code, 200)

    def contend(self, commit_change, submit):
        """Release the winner only once PostgreSQL confirms that our other backend is waiting."""
        ready = Queue()

        def worker():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    ready.put(cursor.fetchone()[0])
                return submit()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                commit_change()
                cursor.execute("SELECT pg_backend_pid()")
                winner = cursor.fetchone()[0]
                future = pool.submit(worker)
                waiter = ready.get(timeout=5)
                self.assertNotEqual(winner, waiter)
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [winner, waiter])
                    if cursor.fetchone()[0]:
                        self.wait_observed = {"winner": winner, "waiter": waiter}
                        break
                    if future.done():
                        self.fail(f"request completed without waiting: {future.result().status_code}")
                    time.sleep(0.02)
                else:
                    self.fail("no wait for the expected transaction")
            return future.result(timeout=12)

    def edit(self, url, revision, quantity):
        fields = {**self.fx.selected, "quantity": quantity}
        return self.fx._post(self.second, url, dict(action="save", revision=str(revision),
            commercial_role="sales_or_pricing", price_nature="reference_price",
            **{"field_" + name: fields.get(name, "") for name in FIELD_SCHEMAS["commercial_source"]}))

    def test_competing_save_returns_to_original_mapping_and_cell(self):
        fx = self.fx
        url = fx.region()
        v1 = fx.save(url)
        self.assertEqual(v1.status_code, 302)
        first = WorkbookImport.objects.get().field_mappings.get()
        stale = self.contend(
            lambda: self.assertEqual(fx.save(url, 1, quantity="2:AC54").status_code, 302),
            lambda: self.edit(url, 1, "2:AA55"))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.context["mapping"].revision, 1)
        self.assertTrue(stale.context["historical_mapping"])
        self.assertNotContains(stale, "intake-save-field-mapping", status_code=409)
        self.assertContains(stale, 'name="revision" value="1"', status_code=409)
        self.assertContains(stale, 'name="mapping" value="1"', status_code=409)
        self.assertContains(stale, "本次操作未提交", status_code=409)
        self.assertEqual(dict((k, v) for k, _, _, v in stale.context["field_inputs"])["quantity"], "2:AA54")
        href, = re.findall(r'href="([^"]+)">打开最新映射</a>', stale.content.decode())
        winner = fx.client.get(urljoin(url, unescape(href)))
        fx.check_region(winner)
        self.assertEqual(winner.context["mapping"].revision, 2)
        self.assertEqual(winner.context["mapping"].mapping["fields"]["quantity"]["cells"][0]["coordinate"], "AC54")
        old = fx.client.get(v1.url)
        fx.check_region(old)
        self.assertEqual(old.context["mapping"].mapping_sha256, first.mapping_sha256)
        self.assertEqual(first.workbook.field_mappings.count(), 2)
        self.assertEqual(fx.other.get(v1.url).status_code, 404)

    def test_invalid_draft_is_retained_only_when_the_revision_matches(self):
        fx = self.fx
        url = fx.region()
        first = fx.save(url)
        invalid = self.edit(first.url, 1, "invalid")
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual([v for k, _, _, v in invalid.context["field_inputs"] if k == "quantity"], ["invalid"])
        self.assertEqual(fx.save(url, 1, quantity="2:AC54").status_code, 302)
        stale = self.edit(url, 1, "invalid")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.context["mapping"].revision, 1)
        self.assertEqual([v for k, _, _, v in stale.context["field_inputs"] if k == "quantity"], ["2:AA54"])
        self.assertEqual(WorkbookImport.objects.get().field_mappings.count(), 2)

    def test_stale_explicit_url_shows_saved_fields_only(self):
        fx = self.fx
        url = fx.region()
        first = fx.save(url)
        self.assertEqual(fx.save(url, 1, quantity="2:AC54").status_code, 302)
        stale = self.edit(first.url, 1, "2:AA55")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.context["mapping"].revision, 1)
        self.assertEqual([v for k, _, _, v in stale.context["field_inputs"] if k == "quantity"], ["2:AA54"])
        self.assertTrue(stale.context["historical_mapping"])

    def test_mismatched_url_cannot_save_or_generate_for_another_revision(self):
        fx = self.fx
        url = fx.region()
        first = fx.save(url)
        self.assertEqual(fx.save(url, 1, quantity="2:AC54").status_code, 302)
        generated = fx._post(self.second, first.url, {"action":"candidate", "revision":"2"})
        edited = self.edit(first.url, 2, "2:AA55")
        self.assertEqual((generated.status_code, edited.status_code), (409, 409))
        self.assertEqual(WorkbookImport.objects.get().field_mappings.count(), 2)
        self.assertFalse(WorkbookPlanSourceCandidate.objects.exists())
        for response in (generated, edited):
            self.assertEqual(response.context["mapping"].revision, 1)
            self.assertTrue(response.context["historical_mapping"])

    def test_initial_race_and_same_edit_retry_are_distinct(self):
        fx = self.fx
        url = fx.region()
        result = self.contend(lambda: self.assertEqual(fx.save(url).status_code, 302),
                              lambda: self.edit(url, 0, "2:AA55"))
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.edit(url, 0, "2:AA54").status_code, 302)
        self.assertEqual(WorkbookImport.objects.get().field_mappings.count(), 1)
        self.assertEqual([v for k, _, _, v in result.context["field_inputs"] if k == "quantity"], ["2:AA54"])
        self.assertContains(result, "字段映射已更新", status_code=409)

    def test_waiting_customer_handoff_cannot_send_a_superseded_mapping(self):
        fx = self.fx
        url = fx.region()
        v1 = fx.save(url)
        self.assertEqual(fx._post(fx.client, v1.url, {"action": "candidate", "revision": "1"}).status_code, 302)
        original = WorkbookPlanSourceCandidate.objects.get()
        result = self.contend(
            lambda: self.assertEqual(fx.save(url, 1, quantity="2:AC54").status_code, 302),
            lambda: fx._post(self.second, url, {"action": "send_customer", "revision": "1", "confirm_customer": "yes"}))
        self.assertEqual(result.status_code, 409)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        self.assertFalse(CustomerAlias.objects.exists())
        self.assertEqual(result.context["mapping"].revision, 1)
        self.assertEqual(result.context["mapping"].pk, original.mapping_id)
        self.assertTrue(result.context["historical_mapping"])
        self.assertFalse(result.context["send_customer"])
        self.assertEqual(result.context["candidate"].provenance, original.provenance)
        self.assertEqual(original.provenance["quantity"][0]["coordinate"], "AA54")
        self.assertEqual(original.typed_payload["fields"]["quantity"][0]["value"], "120")
        fx.check_region(fx.client.get(v1.url))

    def test_owner_change_during_mapping_save_rechecks_locked_row(self):
        fx = self.fx
        url = fx.region()
        v1 = fx.save(url)
        record = WorkbookImport.objects.get()
        original = record.field_mappings.get().mapping_sha256
        # Synthetic ownership transition only. No transfer endpoint is implied.
        def change():
            self.assertEqual(WorkbookImport.objects.filter(pk=record.pk, owner=fx.owner).update(owner=fx.peer), 1)
        refused = self.contend(change, lambda: self.edit(v1.url, 1, "2:AC54"))
        self.assertEqual(refused.status_code, 404)
        self.assertEqual(fx.client.get(v1.url).status_code, 404)
        self.assertEqual(fx.client.get(reverse("enterprise-workbook-download", args=[record.pk])).status_code, 404)
        allowed = fx.other.get(v1.url)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.context["mapping"].mapping_sha256, original)
        self.assertEqual(record.field_mappings.count(), 1)
        content = fx.other.get(reverse("enterprise-workbook-download", args=[record.pk]))
        self.assertEqual(b"".join(content.streaming_content), fx.raw)

    def sourcing(self, name):
        fx = self.fx
        _, query, origin = fx.inquiry(name, 120)
        route = reverse(fx.sourcing)
        start = fx.client.get(route, query)
        self.assertEqual(start.context["source_origin"], origin)
        fields = dict(action="create_sourcing", request_key=uuid4().hex, source_token=start.context["source_token"],
                      item_label="Ribbon", customer_label=name, quote_unit="m", specification="38mm", mode="stock",
                      quantity_1="120", quantity_2="", quantity_3="", quantity_4="", quantity_5="")
        return route, query, origin, fields

    def test_alias_reassignment_blocks_stale_sourcing_and_keeps_event(self):
        fx = self.fx
        route, query, origin, fields = self.sourcing("Buyer A")
        event = CustomerEvent.objects.get(pk=query["inquiry"])
        prior_refs = event.source_refs
        alias = event.alias
        target = Customer.objects.create(display_name="Different customer")
        page = reverse("enterprise-workbench-customer-detail", args=[query["customer"]])
        move = dict(operation="reassign_alias", alias_id=alias.pk, expected_customer_id=alias.customer_id,
                    expected_version=alias.updated_at.isoformat(), target_customer_id=target.pk, confirm="yes")
        def change():
            self.assertEqual(fx._post(fx.client, page, move).status_code, 302)
        def submit():
            data = dict(fields, csrfmiddlewaretoken=self.second.cookies["csrftoken"].value)
            return supplier.OwnerSupplierQuoteTests.post(self.second, route, data)
        refused = self.contend(change, submit)
        self.assertEqual(refused.status_code, 409)
        self.assertTrue(refused.context["source_error"])
        self.assertFalse(OwnerQuoteSourcing.objects.exists())
        self.assertEqual(fx._post(fx.client, page, move).status_code, 409)
        alias.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(alias.customer_id, target.pk)
        self.assertEqual((event.customer_id, event.source_refs), (query["customer"], prior_refs))
        self.assertEqual(fx.client.get(reverse(fx.quote), query).status_code, 404)
        self.assertEqual(fx.other.get(route, query).status_code, 404)
        fx.original(origin, fx.raw, 120)
        # The move applies to this alias alone. A separate reviewed inquiry is still usable.
        _, other, second, values = self.sourcing("Buyer B")
        self.assertNotEqual(second["workbook_id"], origin["workbook_id"])
        self.assertEqual(fx.form(route, **values).status_code, 302)
        self.assertEqual(OwnerQuoteSourcing.objects.get().origin, second)
        self.assertEqual(fx.client.get(reverse(fx.quote), other).status_code, 200)

    def test_same_label_and_reference_require_an_explicit_supplier_reply(self):
        fx = self.fx
        route, _, origin, fields = self.sourcing("Buyer A")
        self.assertEqual(fx.form(route, **fields).status_code, 302)
        sourcing = OwnerQuoteSourcing.objects.get()
        detail = reverse("enterprise-owner-quote-sourcing-detail", args=[sourcing.pk])
        helpers = supplier.OwnerSupplierQuoteTests
        replies = []
        for label, price in [("North", "2.80"), ("South", "2.50")]:
            offer = helpers.reply_fields(self, fx.csrf, sourcing, quantity="120", unit="m", supplier="Same name",
                reference="REPEAT", specification="38mm", tax_basis="included", tax_rate="", unit_price=price,
                freight="0", sample_fee="0", source=label)
            self.assertEqual(helpers.post(fx.client, detail, offer).status_code, 302)
            replies.append(OwnerSupplierReply.objects.get(request_key=offer["request_key"]))
        quote = helpers.quote_fields(self, fx.csrf, sourcing, replies[0])
        quote["quantity_1"] = "120"
        for ambiguous in ("", "Same name", [str(row.pk) for row in replies]):
            rejected = helpers.post(fx.client, detail, {**quote, "reply_1": ambiguous})
            self.assertIn(rejected.status_code, (400, 404))
            self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertEqual(fx.other.get(detail).status_code, 404)
        self.assertEqual(helpers.post(fx.client, detail, quote).status_code, 302)
        swapped = {**quote, "reply_1": str(replies[1].pk)}
        self.assertEqual(helpers.post(fx.client, detail, swapped).status_code, 409)
        self.assertEqual(helpers.post(fx.client, detail, quote).status_code, 302)
        basis = BusinessQuoteDraft.objects.get().revisions.get().snapshot["supplier_basis"]
        self.assertEqual(basis["origin"], origin)
        self.assertEqual(basis["sourcing_id"], str(sourcing.pk))
        line, = basis["tiers"]
        self.assertEqual((line["reply_id"], line["reply_digest"]), (str(replies[0].pk), replies[0].payload_digest))
        self.assertEqual(Decimal(line["unit_cost"]), Decimal("2.80"))
        self.assertEqual(replies[1].terms["unit_price"], "2.50")
        fx.original(origin, fx.raw, 120)

    def test_competing_mapping_invalidates_signed_inquiry_without_rebinding(self):
        fx = self.fx
        route, query, origin, fields = self.sourcing("Buyer A")
        url = reverse("enterprise-workbench-source-detail", args=[origin["workbook_id"]])
        fields_url = url + "?tab=fields&type=commercial_source&sheet=2&row=54&column=27&mapping=1"
        record = WorkbookImport.objects.get()
        v1 = record.field_mappings.get()
        self.assertEqual(fx.save(fields_url, 1, quantity="2:AC54").status_code, 302)
        refused = fx.form(route, **fields)
        self.assertEqual(refused.status_code, 409)
        self.assertTrue(refused.context["source_error"])
        self.assertFalse(OwnerQuoteSourcing.objects.exists())
        self.assertEqual(fx.client.get(reverse(fx.quote), query).status_code, 404)
        old = fx.client.get(fields_url)
        fx.check_region(old)
        self.assertEqual(old.context["mapping"].pk, v1.pk)
        self.assertEqual(str(v1.pk), origin["mapping_id"])
        fx.original(origin, fx.raw, 120)
