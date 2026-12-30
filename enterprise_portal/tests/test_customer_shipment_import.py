"""Synthetic document and owner-scope integration through actual CRM and discovery routes."""
import csv
import hashlib
from io import StringIO
import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.customer_shipments import COLUMNS, ShipmentImportForm
from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, ProspectSearch
from workbench.prospecting import local_model, pages


SITE = "https://desk.example/"
NAME = "Demo Shop"
BILL = dict(kind="bill", reference="BL-8", line="1", source="Document 8, page 3", issued="2024-01-02",
            buyer=NAME, buyer_tax="TX-88", proof="Buyer on signed contract with tax id",
            shipper="Dispatch Ltd", consignee=NAME, recipient_role="buyer", product="Tape",
            quantity="500", unit="m", origin="India", price="8", currency="usd")
PO = dict(BILL, kind="purchase", reference="PO", shipper="", consignee="", recipient_role="",
          supplier="Mill, Inc.", supplier_proof="Vendor contract 95", quantity="10.5", price="2")


def export(*rows, delimiter="csv"):
    buf = StringIO()
    writer = csv.DictWriter(buf, COLUMNS, delimiter="," if delimiter == "csv" else "\t")
    writer.writeheader()
    writer.writerows(rows)
    return dict(document_rows=buf.getvalue(), delimiter=delimiter, import_authorized="on")


class ShipmentTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("import-owner", email="owner@example.test")
        self.client.force_login(self.owner)
        buyer = Customer.objects.create(display_name="合成公司")
        self.path = reverse("enterprise-workbench-customer-detail", args=[buyer.pk]) + "?tab=profile"
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=buyer, details=dict(
            status="lead", website=SITE, name_en=NAME, tax_id="TX-88"))

    def submit(self, status=302, **fields):
        data = dict(operation="import_procurement", revision=self.profile.revision)
        data.update(fields)
        response = self.client.post(self.path, data)
        self.profile.refresh_from_db()
        self.assertEqual(response.status_code, status)
        if status == 302:
            self.assertEqual(response.url, self.path + "#customer-procurement")
        return response

    def review(self, ids):
        for pk in ids:
            self.submit(operation="confirm_procurement", record_id=pk, checked="yes")

    def test_review_and_withdraw(self):
        page = self.client.get(self.path)
        self.assertContains(page, ",".join(COLUMNS))
        self.assertContains(page, "\t".join(COLUMNS))
        batch = export(BILL, dict(BILL, kind="declaration"), PO)
        batch["document_rows"] = "\ufeff" + batch["document_rows"]
        revision = self.profile.revision
        self.submit(**batch)
        rows = self.profile.details["procurement"]
        self.assertEqual([r["batch_line"] for r in rows], [2, 3, 4])
        digest = hashlib.sha256(batch["document_rows"][1:].replace("\r\n", "\n").encode()).hexdigest()
        self.assertEqual({r["batch_sha256"] for r in rows}, {digest})
        self.assertEqual({r["state"] for r in rows}, {"pending"})
        self.assertEqual(rows[0]["supplier"], "")
        self.assertEqual(rows[0]["consignee"], NAME)
        pending = self.client.get(self.path)
        self.assertContains(pending, digest)
        self.assertEqual(pending.context["procurement_groups"], [])
        self.submit(409, revision=revision, **batch)
        self.submit(400, **batch)
        self.review([r["id"] for r in rows])
        active = self.client.get(self.path)
        self.assertEqual(len(active.context["procurement_groups"]), 3)
        self.assertContains(active, "Mill, Inc. × 1")
        self.assertContains(active, "India × 1", count=3)
        self.assertNotContains(active, "Dispatch Ltd ×")
        self.submit(operation="withdraw_procurement", checked="yes", record_id=rows[0]["id"])
        self.assertEqual(self.profile.details["procurement"][0]["state"], "withdrawn")
        self.assertEqual(self.client.get(self.path).context["procurement_count"], 2)
        self.client.force_login(User.objects.create_superuser("import-other"))
        self.assertNotContains(self.client.get(self.path), digest)

    def test_whole_batch_rejected(self):
        for bad in [dict(buyer="Other"), dict(buyer_tax="X"), dict(consignee="Other"), dict(proof=""),
                    dict(role="agent"), dict(role="notify"), dict(role="forwarder"), dict(proof="freight forwarder"),
                    dict(proof="agent"), dict(source="anonymous totals"), dict(source="国家汇总"),
                    dict(shipper=""), dict(consignee="", recipient_role=""), dict(supplier="Mill"),
                    dict(supplier_proof="Contract"), dict(price="=12"), dict(quantity="1e3"),
                    dict(price="0"), dict(currency=""), dict(unit=""), dict(reference="ＢＬ-8", line="01")]:
            with self.subTest(bad=bad):
                if "role" in bad:
                    bad["recipient_role"] = bad.pop("role")
                line = dict(BILL, reference="BL-9")
                line.update(bad)
                self.submit(400, **export(BILL, line))
                self.assertNotIn("procurement", self.profile.details)
        for data in (dict(export(BILL), import_authorized="false"), dict(export(BILL), customer_id="8"),
                     dict(export(BILL), document_rows=export(BILL)["document_rows"] + '"oops'),
                     dict(export(BILL), delimiter="tsv"), export()):
            self.submit(400, **data)
        self.assertNotIn("procurement", self.profile.details)

    def test_manual_forwarder_or_notification_only_is_not_buyer_proof(self):
        manual = dict(BILL, authorized="on", supplier="Agent Mill Ltd", supplier_proof="Signed vendor contract")
        manual.pop("recipient_role")
        for proof in ("freight forwarder only", "Notify Party Only", "agent-only", "仅为通知方"):
            self.submit(400, operation="add_procurement", **dict(manual, proof=proof))
        self.assertNotIn("procurement", self.profile.details)
        self.submit(operation="add_procurement", **manual)
        self.assertEqual(self.profile.details["procurement"][0]["supplier"], "Agent Mill Ltd")
        self.submit(**export(dict(PO, supplier="Agent Mill Ltd")))
        self.assertEqual(self.profile.details["procurement"][1]["supplier"], "Agent Mill Ltd")

    def test_tsv_limits(self):
        rows = [dict(BILL, line=n) for n in range(1, 52)]
        self.submit(400, **export(*rows, delimiter="tsv"))
        self.submit(**export(*rows[:-1], delimiter="tsv"))
        self.assertEqual(len(self.profile.details["procurement"]), 50)
        self.profile.details["procurement"] *= 4
        self.assertFalse(ShipmentImportForm(self.profile, export(PO)).is_valid())

    def test_plan_versions_months_and_partial(self):
        plan = dict(PO, issued="2023-09-15", kind="plan", plan_year="2024", quantity="90")
        self.submit(**export(PO, dict(PO, line=2, issued="2024-02-02", quantity="2", price="4"),
                             dict(PO, line=3, issued="2024-03-02", currency="EUR", price="3"),
                             dict(PO, line=4, unit="M", quantity="7"),
                             plan, dict(plan, reference="next", quantity="55"), BILL))
        self.review([r["id"] for r in self.profile.details["procurement"]])
        page = self.client.get(self.path)
        self.assertEqual({(r["planned"], r["ordered"]) for r in page.context["procurement_comparisons"]},
                         {("90", "23"), ("55", "23")})
        for text in ("相对高月 · 1、3 月", "相对低月 · 2 月", "29–31 天", "2–4 USD/m", "3 EUR/m", "8 USD/m"):
            self.assertContains(page, text)
        self.submit(**export(dict(PO, line=5, price="", quantity="", currency="", unit="")))
        self.review([self.profile.details["procurement"][-1]["id"]])
        partial = self.client.get(self.path)
        self.assertNotContains(partial, "相对高月")
        self.assertContains(partial, "采购数量或单位有缺项")

    def test_public_site_from_empty_contact_to_recheck(self):
        self.submit(**export(BILL))
        discovery = reverse("enterprise-prospect-discovery")

        def read(url, **kwargs):
            self.assertEqual(url, SITE)
            parser = pages.PageParser(url)
            parser.feed('<meta property="og:site_name" content="Demo Shop">'
                        '<p>Retail shop selling ribbon. Public sales sales@desk.example</p>')
            parser.close()
            return parser.document()

        with patch.object(pages, "fetch", side_effect=read) as fetch, patch.object(
                local_model, "assess", return_value=({}, None, "offline")):
            page = self.client.get(self.path)
            fetch.assert_not_called()
            form = re.search(r'<form [^>]*data-testid="procurement-discovery".*?</form>', page.content.decode(), re.S)[0]
            self.assertIn('action="' + discovery + '"', form)
            self.assertIn('value="' + SITE + '"', form)
            self.assertEqual(set(re.findall('name="([^"]+)"', form)),
                             {"csrfmiddlewaretoken", "url", "mode", "product", "market", "usage"})
            self.assertNotIn("TX-88", form)
            self.assertNotIn("BL-8", form)
            result = self.client.post(discovery, dict(usage="direct", mode="retailer", product="ribbon",
                                                      market="UK", url=SITE))
            self.assertEqual(result.status_code, 302)
            search = ProspectSearch.objects.get(owner_key=str(self.owner.pk))
            self.assertEqual(search.site["url"], SITE)
            self.assertEqual(fetch.call_count, 1)
            page = self.client.get(self.path)
            self.assertContains(page, "sales@desk.example")
            self.assertContains(page, 'action="' + result.url + '"')
            self.assertNotContains(page, 'data-testid="procurement-discovery"')
            token = re.search('name="email_version" value="([a-f0-9]+)"', page.content.decode())[1]
            check = dict(action="recheck_email", email_version=token)
            self.assertEqual(self.client.post(result.url, dict(check, buyer_tax="TX-88")).status_code, 400)
            self.assertEqual(self.client.post(result.url, check).status_code, 302)
            self.assertEqual(fetch.call_args.kwargs["allowed_hosts"], ("desk.example",))
            self.assertFalse(fetch.call_args.kwargs["follow_redirects"])
            self.assertEqual(self.client.post(result.url, check).status_code, 409)
            self.profile.details["website"] = SITE + "other"
            self.profile.save()
            page = self.client.get(self.path)
            self.assertNotContains(page, 'name="email_version"')
            self.assertNotContains(page, "sales@desk.example")
            self.assertEqual(fetch.call_count, 2)
