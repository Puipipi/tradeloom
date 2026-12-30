"""Workbook -> reviewed inquiry -> quotation revisions and supplier history. Synthetic data only."""
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urljoin
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from enterprise_portal.models import (
    BusinessQuoteDraft, OwnerCustomerEvidenceReview, OwnerQuoteSourcing, OwnerSupplierReply,
    WorkbookCustomerCandidate, WorkbookImport,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS
from . import test_customer_evidence_private as evidence
from . import test_owner_supplier_quotes as suppliers
from .test_workbooks import initialize_test_store, uploaded


class WorkbookQuoteReturnTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(evidence.PrivateCustomerEvidenceReviewTests.setUpTestData.__func__)
    _owned_inquiry = evidence.PrivateCustomerEvidenceReviewTests._owned_inquiry
    _post = staticmethod(evidence.PrivateCustomerEvidenceReviewTests._post)
    quote = "enterprise-owner-quote-drafts"
    sourcing = "enterprise-owner-quote-sourcing"
    selected = dict(party_text="1:B2", document_reference="1:A4", item_description="2:Y54",
                    unit="2:Z54", quantity="2:AA54", unit_price="2:AD54", currency="2:AE54", notes="1:E4")

    def setUp(self):
        super().setUp()
        data = Path(self.enterContext(TemporaryDirectory())).resolve()
        (data / "static").mkdir()
        self.enterContext(override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
                                           MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"))
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.other = EmailVerifiedClient()
        self.other.force_login(self.peer)
        self.listing = reverse("enterprise-workbench-sources")
        self.assertEqual(self.client.get(self.listing).status_code, 200)
        self.csrf = self.client.cookies["csrftoken"].value
        self.raw = self.book("Buyer A", 120)

    @staticmethod
    def book(buyer, quantity):
        book = Workbook()
        cover = book.active
        cover.title = "Cover"
        cover.merge_cells("B2:D2")
        cover["B2"], cover["A4"], cover["E4"], cover["AA54"] = buyer, "REPEAT", "Internal", 999
        sheet = book.create_sheet("Quote")
        sheet.merge_cells("AA54:AB54")
        for address, value in {"Y52":"Item", "Z52":"Unit", "AA52":"Quantity", "Y54":"Ribbon",
                               "Z54":"m", "AA54":quantity, "AC54":quantity+1, "AD54":19.99,
                               "AE54":"CNY", "AA55":0, "AA56":"REPEAT"}.items():
            sheet[address] = value
        stream = BytesIO()
        book.save(stream)
        return stream.getvalue()

    def _workbook(self, *args, **kwargs):
        return self.raw

    def form(self, route, **fields):
        return self.client.post(route, urlencode(dict(csrfmiddlewaretoken=self.csrf, **fields), doseq=True),
                                content_type="application/x-www-form-urlencoded")

    def inquiry(self, buyer, quantity):
        self.raw = self.book(buyer, quantity)
        customer, candidate, event = self._owned_inquiry(selections=self.selected)
        detail = reverse("enterprise-workbench-customer-detail", args=[customer.pk])
        result = self._post(self.client, detail, dict(operation="save_customer_review", event_id=event.pk,
            reviewed_fields=["party_text", "item_description", "quantity", "unit"], unsupported_fields=[],
            assessment="quote_ready", note="Checked the synthetic source cells."))
        self.assertEqual(result.status_code, 302)
        review = OwnerCustomerEvidenceReview.objects.get(event=event)
        query = dict(customer=customer.pk, inquiry=event.pk, review=review.pk)
        page = self.client.get(reverse(self.quote), query)
        self.assertEqual(page.status_code, 200)
        seed = page.context["new_initial"]
        self.assertEqual([seed[k] for k in ("customer_label", "item_label", "quote_unit", "quantity_1")],
                         [buyer, "Ribbon", "m", str(quantity)])
        self.assertFalse(seed.get("cost_1"))
        origin = page.context["inquiry_origin"]
        handoff = WorkbookCustomerCandidate.objects.get(candidate=candidate)
        mapping = handoff.source.mapping
        self.assertEqual(origin["mapping_id"], str(mapping.pk))
        self.assertEqual(origin["workbook_id"], str(mapping.workbook_id))
        self.assertEqual(origin["source_sha256"], sha256(self.raw).hexdigest())
        self.assertEqual(set(origin["field_sources"]), {"party_text", "item_description", "quantity", "unit"})
        for field, refs in origin["field_sources"].items():
            self.assertEqual(len(refs), 1)
            ref = refs[0]
            self.assertEqual(f'{ref["sheet_index"]}:{ref["coordinate"]}', self.selected[field])
            self.assertEqual((ref["source_sha256"], ref["snapshot_id"], ref["source_id"]),
                             (origin["source_sha256"], str(mapping.snapshot_id), str(mapping.workbook.source_id)))
        return page, query, origin

    def original(self, origin, expected, quantity):
        link = reverse("enterprise-workbook-download", args=[origin["workbook_id"]])
        self.assertEqual(self.other.get(link).status_code, 404)
        raw = b"".join(self.client.get(link).streaming_content)
        self.assertEqual(raw, expected)
        self.assertEqual(sha256(raw).hexdigest(), origin["source_sha256"])
        book = load_workbook(BytesIO(raw))
        self.assertIn("AA54:AB54", book["Quote"].merged_cells)
        self.assertEqual(book["Quote"]["AA54"].value, quantity)
        self.assertIsNone(book["Quote"]["AB54"].value)
        self.assertEqual(book["Quote"]["AD54"].value, 19.99)
        book.close()

    def test_same_label_orders_keep_reviewed_cells_and_prior_quote_amounts(self):
        orders = []
        for buyer, qty in (("Buyer A", 120), ("Buyer B", 240)):
            start, _, origin = self.inquiry(buyer, qty)
            now = timezone.localdate()
            expiry = (now + timedelta(days=7)).isoformat()
            fields = dict(customer_label=buyer, item_label="Ribbon", quote_unit="m", quote_currency="CNY",
                          quote_date=now.isoformat(), valid_until=expiry, basis_evidence="Manual synthetic cost",
                          basis_date=now.isoformat(), basis_valid_until=expiry, basis_currency="CNY", price_precision="2",
                          quantity_1=str(qty), cost_1="4.00", margin_1="20",
                          **{f"{k}_{i}": "" for i in range(2, 6) for k in ("quantity", "cost", "margin")})
            create = dict(action="create", request_key=start.context["new_request_key"],
                          source_token=start.context["source_token"], **fields)
            created = self.form(reverse(self.quote), **create)
            self.assertEqual(created.status_code, 302)
            self.assertEqual(self.form(reverse(self.quote), **create).url, created.url)
            draft = BusinessQuoteDraft.objects.get(owner=self.owner, create_request_key=create["request_key"])
            original = draft.revisions.get(revision=1).snapshot
            fields["margin_1"] = "25"
            updated = self.form(reverse(self.quote), action="revise", draft_id=draft.pk, expected_revision=1,
                                request_key=uuid4().hex, **fields)
            self.assertEqual(updated.status_code, 302)
            self.assertEqual(draft.revisions.get(revision=1).snapshot, original)
            for number, url, price in ((1, created.url, "5.00"), (2, updated.url, "5.34")):
                version = draft.revisions.get(revision=number)
                self.assertEqual(version.snapshot["origin"], origin)
                tier = version.snapshot["calculation"]["tiers"][0]
                self.assertEqual((tier["quantity"], tier["unit_cost"], tier["unit_price"]),
                                 (str(qty), "4.00", price))
                self.assertEqual(Decimal(tier["tier_total"]), qty * Decimal(price))
                page = self.client.get(url)
                self.assertContains(page, "单元格 AA54")
                self.assertContains(page, origin["workbook_id"])
                self.assertEqual(page.context["selected_revision"].pk, version.pk)
                self.assertEqual(self.other.get(url).status_code, 404)
            orders.append((origin, self.raw, qty))
        self.assertEqual(WorkbookImport.objects.filter(display_name="synthetic-inquiry.xlsx").count(), 2)
        self.assertEqual(len({row[0]["workbook_id"] for row in orders}), 2)
        for order in orders:
            self.original(*order)

    def test_supplier_history_returns_to_selected_inquiry_and_frozen_reply(self):
        inquiries, originals = [], {}
        for buyer, price in (("Buyer A", "2.80"), ("Buyer B", "2.50")):
            _, query, origin = self.inquiry(buyer, 120)
            originals[origin["workbook_id"]] = self.raw
            start = self.client.get(reverse(self.sourcing), query)
            self.assertEqual(start.context["source_origin"], origin)
            self.assertEqual(self.other.get(reverse(self.sourcing), query).status_code, 404)
            key = uuid4().hex
            created = self.form(reverse(self.sourcing), action="create_sourcing", request_key=key,
                source_token=start.context["source_token"], item_label="Ribbon", customer_label=buyer,
                quote_unit="m", specification="38mm", mode="stock", quantity_1="120",
                quantity_2="", quantity_3="", quantity_4="", quantity_5="")
            self.assertEqual(created.status_code, 302)
            rfq = OwnerQuoteSourcing.objects.get(owner=self.owner, request_key=key)
            self.assertEqual(rfq.origin, origin)
            route = reverse("enterprise-owner-quote-sourcing-detail", args=[rfq.pk])
            terms = suppliers.OwnerSupplierQuoteTests.reply_fields(self, self.csrf, rfq, quantity="120", unit="m",
                supplier="Supplier", reference="REPEAT", specification="38mm", tax_basis="included",
                tax_rate="", unit_price=price, freight="0", sample_fee="0", source="Synthetic terms " + price)
            self.assertEqual(suppliers.OwnerSupplierQuoteTests.post(self.client, route, terms).status_code, 302)
            reply = OwnerSupplierReply.objects.get(sourcing=rfq)
            inquiries.append((rfq, reply, route))
        current, selected, route = inquiries[-1]
        history = self.client.get(route + "?history=1")
        self.assertContains(history, "REPEAT · 查看原询价", count=2)
        self.assertEqual(len(originals), 2)
        returns = re.findall(r'原价 ([0-9.]+) CNY/m.*?href="([^"]+)">REPEAT · 查看原询价</a>',
                             history.content.decode(), re.S)
        self.assertCountEqual(returns, [(reply.terms["unit_price"], path) for _, reply, path in inquiries])
        for rfq, reply, path in inquiries:
            self.assertEqual(self.client.get(path).context["selected"].pk, rfq.pk)
            self.assertEqual(self.other.get(path).status_code, 404)
            self.assertEqual(reply.sourcing.origin, rfq.origin)
            self.original(rfq.origin, originals[rfq.origin["workbook_id"]], 120)
        fields = suppliers.OwnerSupplierQuoteTests.quote_fields(self, self.csrf, current, selected)
        fields["quantity_1"] = "120"
        submit = suppliers.OwnerSupplierQuoteTests.post
        self.assertEqual(submit(self.client, route, {**fields, "reply_1": str(inquiries[0][1].pk)}).status_code, 404)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertEqual(submit(self.client, route, fields).status_code, 302)
        snapshot = BusinessQuoteDraft.objects.get().revisions.get(revision=1).snapshot
        self.assertEqual(snapshot["origin"]["source"], origin)
        basis = snapshot["supplier_basis"]
        self.assertEqual((basis["origin"], basis["sourcing_id"]), (origin, str(current.pk)))
        self.assertEqual(basis["tiers"][0]["reply_id"], str(selected.pk))
        self.assertEqual(Decimal(basis["tiers"][0]["unit_cost"]), Decimal("2.50"))
        self.assertEqual(OwnerSupplierReply.objects.get(pk=inquiries[0][1].pk).terms["unit_price"], "2.80")
        amended = {**terms, "request_key": uuid4().hex, "source": "Updated terms", "unit_price": "2.30"}
        incomplete = {**amended, "freight": ""}
        self.assertEqual(submit(self.client, route, incomplete).status_code, 400)
        self.assertEqual(OwnerSupplierReply.objects.filter(sourcing=current).count(), 1)
        self.assertEqual(submit(self.client, route, amended).status_code, 302)
        self.assertEqual(submit(self.client, route, amended).status_code, 302)
        self.assertEqual(OwnerSupplierReply.objects.filter(sourcing=current).count(), 2)
        self.assertEqual(OwnerSupplierReply.objects.get(pk=selected.pk).terms["unit_price"], "2.50")
        self.assertEqual(BusinessQuoteDraft.objects.get().revisions.get(revision=1).snapshot, snapshot)
        self.original(basis["origin"], self.raw, 120)

    def region(self):
        result = self._post(self.client, self.listing, {"workbook":uploaded("same.xlsx", self.raw)})
        self.assertEqual(result.status_code, 302)
        return result.url + "?tab=fields&type=commercial_source&sheet=2&row=54&column=27"

    def save(self, url, revision=0, **changes):
        fields = {**self.selected, **changes}
        return self._post(self.client, url, dict(action="save", revision=str(revision),
            commercial_role="sales_or_pricing", price_nature="reference_price",
            **{"field_" + name:fields.get(name, "") for name in FIELD_SCHEMAS["commercial_source"]}))

    def check_region(self, page):
        self.assertEqual(page.status_code, 200)
        self.assertEqual((page.context["sheet"].sheet_index, page.context["field_rows"][0][1][0]),
                         (2, ("AA54", "120")))
        link, = re.findall(r'href="([^"]+)">返回来源预览</a>', page.content.decode())
        source = self.client.get(unescape(link))
        self.assertEqual(source.context["record"].pk, page.context["record"].pk)
        self.assertEqual(source.context["rows"][0][1][0], "120")

    def test_save_generate_send_keep_the_selected_sheet_and_cell(self):
        url = self.region()
        self.check_region(self.client.get(url))
        saved = self.save(url)
        self.assertEqual(saved.status_code, 302)
        self.check_region(self.client.get(saved.url))
        for action in ({"action":"candidate"}, {"action":"send_customer", "confirm_customer":"yes"}):
            result = self._post(self.client, saved.url, {**action, "revision":"1"})
            self.assertEqual(result.status_code, 302)
            self.check_region(self.client.get(result.url))
        self.assertEqual(WorkbookCustomerCandidate.objects.count(), 1)

    def test_historical_mapping_return_does_not_reset_the_region(self):
        url = self.region()
        self.assertEqual(self.save(url).status_code, 302)
        self.assertEqual(self.save(url, 1, quantity="2:AC54").status_code, 302)
        latest = self.client.get(url + "&mapping=2")
        link, = re.findall(r'href="([^"]+)"[^>]*>映射 v1</a>', latest.content.decode())
        historical = self.client.get(urljoin(url, unescape(link)))
        self.assertTrue(historical.context["historical_mapping"])
        self.assertEqual(historical.context["mapping"].mapping["fields"]["quantity"]["cells"][0]["coordinate"], "AA54")
        self.check_region(historical)
        back, = re.findall(r'href="([^"]+)">打开最新映射</a>', historical.content.decode())
        reopened = self.client.get(urljoin(url, unescape(back)))
        self.check_region(reopened)
        self.assertEqual(reopened.context["mapping"].revision, 2)

    def test_nonexistent_sheet_never_commits_a_mapping(self):
        invalid = self.region().replace("sheet=2", "sheet=3")
        self.assertEqual(self.client.get(invalid).status_code, 404)
        response = self.save(invalid)
        self.assertEqual((response.status_code, WorkbookImport.objects.get().field_mappings.count()), (404, 0))
        valid = invalid.replace("sheet=3", "sheet=2")
        self.assertEqual(self.save(valid).status_code, 302)
        self.assertEqual(self._post(self.client, invalid, {"action":"candidate", "revision":"1"}).status_code, 404)
        self.assertIsNone(self.client.get(valid).context["candidate"])
        self.assertEqual(self._post(self.client, valid, {"action":"candidate", "revision":"1"}).status_code, 302)
        self.assertEqual(self._post(self.client, invalid, {"action":"send_customer", "confirm_customer":"yes",
                                                          "revision":"1"}).status_code, 404)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())

    def test_merged_interior_is_not_an_inferred_amount(self):
        url = self.region()
        self.assertEqual(self.save(url, quantity="2:AB54").status_code, 422)
        record = WorkbookImport.objects.get()
        self.assertFalse(record.field_mappings.exists())
        self.assertEqual(self.save(url, quantity="2:AA55").status_code, 302)
        self.assertEqual(self._post(self.client, url, {"action":"candidate", "revision":"1"}).status_code, 302)
        candidate = self.client.get(url).context["candidate"]
        self.assertEqual(candidate.typed_payload["fields"]["quantity"][0]["value"], "0")
        self.assertEqual(candidate.provenance["quantity"][0]["coordinate"], "AA55")
