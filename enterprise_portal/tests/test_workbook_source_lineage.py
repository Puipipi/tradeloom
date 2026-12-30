"""Synthetic owner-scoped receipt -> field mapping -> internal review -> exact original."""
from hashlib import sha256
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

from django.contrib.auth.models import Group, Permission, User
from django.test import Client, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from enterprise_portal.models import WorkbookCustomerCandidate, WorkbookFieldMapping, WorkbookImport
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.models import Customer, CustomerAlias, CustomerEvent, IntakeCandidate, IntakeSourceVersion

from .test_workbooks import initialize_test_store, uploaded


def quote_bytes(version):
    book = Workbook()
    book.active.title = "Terms"
    book.create_sheet("Prices")
    for sheet, cells in zip(book, (
        {"A4": "Buyer", "B4": "Quote-" + version, "G4": 999, "H4": "USD",
         "Z27": "Revised-" + version, "AA27": "Buyer 2", "AB27": 888, "AC27": "GBP"},
        {"A4": "Supplier", "B4": "Other", "G4": 18.5, "H4": "CNY",
         "Z27": "Other price", "AA27": "Note-" + version, "AB27": 27.25, "AC27": "EUR"},
    )):
        for address, value in cells.items():
            sheet[address] = value
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


INITIAL = dict(party_text="1:A4", document_reference="1:B4", unit_price="2:G4", currency="2:H4")
REMAPPED = dict(party_text="1:AA27", document_reference="1:Z27", unit_price="2:AB27",
                currency="2:AC27", notes="2:AA27\n1:AA27")


class WorkbookSourceLineageTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root / "static").mkdir()
        overrides = override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root),
                                      MEDIA_ROOT=root / "media", STATIC_ROOT=root / "static")
        overrides.enable()
        self.addCleanup(overrides.disable)
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
                              codename__in=("view_business_data", "view_all_enterpriseentry")))
        self.path = reverse("enterprise-workbench-sources")
        self.owner, self.peer = [User.objects.create_user("lineage-" + name) for name in ("owner", "peer")]
        self.client, self.other = [EmailVerifiedClient(enforce_csrf_checks=True) for _ in range(2)]
        for user, client in ((self.owner, self.client), (self.peer, self.other)):
            user.groups.add(group)
            user.user_permissions.add(*Permission.objects.filter(content_type__app_label="workbench",
                                      codename__in=("add_customerevent", "add_customeralias", "change_customeralias")))
            client.force_login(user)
            self.assertEqual(client.get(self.path).status_code, 200)

    def post(self, client, url, **data):
        return client.post(url, {**data, "csrfmiddlewaretoken": client.cookies["csrftoken"].value})

    def upload(self, client, raw, name="same.xlsx", reuse=False):
        response = self.post(client, self.path, workbook=uploaded(name, raw))
        self.assertEqual(response.status_code, 302)
        page = client.get(response.url)
        self.assertContains(page, "已复用原导入记录" if reuse else "已新增导入记录", count=1)
        record = page.context["record"]
        self.assertEqual(record.source.sha256, sha256(raw).hexdigest())
        self.assertEqual(response.url, reverse("enterprise-workbench-source-detail", args=[record.pk]))
        return response.url, record

    def link(self, page, label):
        links = re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>' + re.escape(label) + r'</a>', page.content.decode())
        self.assertEqual(len(links), 1, label)
        return urljoin(page.request["PATH_INFO"], unescape(links[0]))

    def save(self, client, url, refs, previous=0, role="sales_or_pricing"):
        fields = {"field_" + key: refs.get(key, "") for key in FIELD_SCHEMAS["commercial_source"]}
        return self.post(client, url + "?tab=fields&type=commercial_source", action="save", revision=str(previous),
                         commercial_role=role, price_nature="purchase_cost" if role == "procurement" else "sales_price",
                         **fields)

    def generate(self, client, url, refs, previous=0, role="sales_or_pricing"):
        response = self.save(client, url, refs, previous, role)
        self.assertEqual(response.status_code, 302)
        candidate = self.post(client, response.url, action="candidate", revision=str(previous + 1))
        self.assertEqual(candidate.status_code, 302)
        self.assertURLEqual(candidate.url, response.url)
        return response.url

    def send(self, client, url, revision=1, confirm="yes"):
        return self.post(client, url, action="send_customer", revision=str(revision), confirm_customer=confirm)

    def trace(self, client, mapped, record, raw, refs, revision, *, queued=True):
        page = client.get(mapped)
        self.assertEqual(page.status_code, 200)
        origin = page.context["candidate"]
        mapping = origin.mapping
        self.assertEqual((mapping.workbook_id, mapping.revision), (record.pk, revision))
        self.assertEqual(mapping.snapshot.source_id, record.source_id)
        if queued:
            queue = self.link(page, "处理这条商业候选")
            review = client.get(queue)
            self.assertEqual(review.status_code, 200)
            self.assertNotContains(review, record.display_name)
            self.assertContains(review, origin.typed_payload["fields"]["document_reference"][0]["value"])
            self.assertEqual(origin.typed_payload["semantics"]["commercial_role"], "sales_or_pricing")
            back = self.link(review, "返回工作簿来源")
            self.assertURLEqual(back, mapped)
            page = client.get(back)
            self.assertEqual(page.context["candidate"].pk, origin.pk)
            sent = WorkbookCustomerCandidate.objects.get(source=origin).candidate
            self.assertEqual(sent.mapping_revision.snapshot_id, mapping.snapshot_id)
            self.assertEqual(sent.source_sha256, sha256(raw).hexdigest())
            self.assertEqual((sent.typed_payload, sent.provenance), (origin.typed_payload, origin.provenance))
        preview = client.get(self.link(page, "返回来源预览"))
        self.assertEqual(preview.context["record"].pk, record.pk)
        download = self.link(preview, "下载原件")
        self.assertEqual(download, reverse("enterprise-workbook-download", args=[record.pk]))
        data = b"".join(client.get(download).streaming_content)
        self.assertEqual(data, raw)
        original = load_workbook(BytesIO(data))
        self.assertEqual(set(origin.provenance), set(refs))
        for key, addresses in refs.items():
            points, values = origin.provenance[key], origin.typed_payload["fields"][key]
            self.assertEqual(len(points), len(addresses.split()))
            self.assertEqual(len(values), len(points))
            for ref, point, value in zip(addresses.split(), points, values):
                index, cell = ref.split(":")
                sheet = original.worksheets[int(index) - 1]
                self.assertEqual((point["source_id"], point["source_sha256"], point["snapshot_id"]),
                                 (record.source_id, sha256(data).hexdigest(), mapping.snapshot_id))
                self.assertEqual((point["sheet_index"], point["sheet_title"], point["coordinate"]),
                                 (int(index), sheet.title, cell))
                self.assertEqual((value["state"], value["value"]), ("present", str(sheet[cell].value)))
                self.assertContains(page, f'{sheet.title}（第 {index} 张） <span class="mono">{cell}</span>')
        original.close()
        return queue if queued else None

    def test_quote_versions_owner_receipts_and_column_remap(self):
        first, changed = quote_bytes("A"), quote_bytes("B")
        a, ra = self.upload(self.client, first)
        duplicate, repeated = self.upload(self.client, first, "renamed.xlsx", reuse=True)
        self.assertEqual((duplicate, repeated.pk, repeated.created_at, repeated.display_name),
                         (a, ra.pk, ra.created_at, "same.xlsx"))
        b, rb = self.upload(self.client, changed)
        p, rp = self.upload(self.other, first, "peer.xlsx")
        self.assertEqual(len({a, b, p}), 3)
        self.assertEqual((WorkbookImport.objects.count(), IntakeSourceVersion.objects.count()), (3, 2))
        self.assertEqual(rp.source_id, ra.source_id)
        self.assertNotEqual(rb.source_id, ra.source_id)
        ma, mb = [self.generate(self.client, url, INITIAL) for url in (a, b)]
        mp = self.generate(self.other, p, {**INITIAL, "party_text": "2:A4"}, role="procurement")
        self.assertContains(self.other.get(mp), 'data-testid="workbook-procurement-not-customer"')
        self.assertEqual(self.send(self.other, mp).status_code, 422)
        self.trace(self.other, mp, rp, first, {**INITIAL, "party_text": "2:A4"}, 1, queued=False)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        for url in (ma, mb, ma):
            self.assertEqual(self.send(self.client, url).status_code, 302)
        self.assertEqual(WorkbookCustomerCandidate.objects.count(), 2)
        qa = self.trace(self.client, ma, ra, first, INITIAL, 1)
        qb = self.trace(self.client, mb, rb, changed, INITIAL, 1)
        for url in (a, ma, qa, qb, reverse("enterprise-workbook-download", args=[ra.pk])):
            self.assertEqual(self.other.get(url).status_code, 404)
        self.assertEqual(self.send(self.other, ma).status_code, 404)

        updated = self.generate(self.client, a, REMAPPED, previous=1)
        self.assertEqual(self.send(self.client, ma).status_code, 409)
        self.assertEqual(self.client.get(qa).status_code, 404)
        self.assertEqual(self.client.get(qb).status_code, 200)
        self.assertTrue(self.client.get(ma).context["historical_mapping"])
        self.trace(self.client, ma, ra, first, INITIAL, 1, queued=False)
        self.assertEqual(self.send(self.client, updated, revision=2).status_code, 302)
        revised = self.trace(self.client, updated, ra, first, REMAPPED, 2)
        self.assertNotIn(revised, (qa, qb))
        self.assertEqual(self.trace(self.client, mb, rb, changed, INITIAL, 1), qb)
        self.assertEqual(self.upload(self.client, first, "again.xlsx", reuse=True)[0], a)
        self.assertEqual(self.trace(self.client, updated, ra, first, REMAPPED, 2), revised)
        self.assertEqual((WorkbookCustomerCandidate.objects.count(), IntakeCandidate.objects.count()), (3, 3))
        peer_quote = self.generate(self.other, p, INITIAL, previous=1)
        self.assertEqual(self.send(self.other, peer_quote, revision=2).status_code, 302)
        peer_queue = self.trace(self.other, peer_quote, rp, first, INITIAL, 2)
        self.assertEqual(self.client.get(peer_queue).status_code, 404)
        self.assertEqual(self.other.get(revised).status_code, 404)
        self.assertEqual(self.trace(self.client, updated, ra, first, REMAPPED, 2), revised)
        self.assertEqual([model.objects.count() for model in (Customer, CustomerAlias, CustomerEvent)], [0, 0, 0])

    def test_invalid_input_and_withdrawn_access(self):
        self.assertEqual(self.post(self.client, self.path, workbook=uploaded("bad.xlsx", b"bad")).status_code, 400)
        self.assertFalse(WorkbookImport.objects.exists())
        url, record = self.upload(self.client, quote_bytes("A"))
        unverified = Client()
        unverified.force_login(self.owner)
        for client in (Client(), unverified):
            for path in (url, reverse("enterprise-workbook-download", args=[record.pk])):
                self.assertEqual(client.get(path).status_code, 302)
        for point in ("0:A4", "3:A4", "2:B99", "1:A4\n1:a4"):
            self.assertEqual(self.save(self.client, url, {**INITIAL, "party_text": point}).status_code, 422)
        self.assertFalse(WorkbookFieldMapping.objects.exists())
        mapped = self.generate(self.client, url, REMAPPED)
        self.assertEqual(self.client.post(mapped, {"action": "send_customer", "revision": "1",
                                                  "confirm_customer": "yes"}).status_code, 403)
        self.assertEqual(self.send(self.client, mapped, confirm="no").status_code, 400)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        self.assertEqual(self.send(self.client, mapped).status_code, 302)
        queue = self.link(self.client.get(mapped), "处理这条商业候选")
        self.owner.user_permissions.clear()
        self.assertEqual(self.client.get(queue).status_code, 403)
        self.assertEqual(self.send(self.client, mapped).status_code, 403)
        self.assertNotContains(self.client.get(mapped), "处理这条商业候选")
        self.owner.groups.clear()
        for path in (self.path, url, mapped, reverse("enterprise-workbook-download", args=[record.pk])):
            denied = self.client.get(path)
            self.assertEqual(denied.status_code, 403)
            for marker in ("same.xlsx", "Revised-A", "27.25", "Buyer 2"):
                self.assertNotIn(marker.encode(), denied.content)
        self.assertEqual(self.save(self.client, url, INITIAL, previous=1).status_code, 403)
        self.assertEqual((WorkbookFieldMapping.objects.count(), WorkbookCustomerCandidate.objects.count()), (1, 1))

    def test_fields_return_to_the_displayed_original_region(self):
        url, record = self.upload(self.client, quote_bytes("A"))
        mapped = self.generate(self.client, url, REMAPPED)
        page = self.client.get(mapped + "&sheet=2&row=27&column=28")
        self.assertContains(page, 'data-intake-map-cell="2:AB27"')
        original = self.client.get(self.link(page, "返回来源预览"))
        self.assertEqual(original.context["record"].pk, record.pk)
        self.assertEqual((original.context["sheet"].sheet_index, original.context["columns"][0],
                          original.context["rows"][0][0], original.context["rows"][0][1][0]), (2, "AB", 27, "27.25"))

    def test_field_entry_preserves_original_region(self):
        url, _ = self.upload(self.client, quote_bytes("A"))
        original = self.client.get(url, {"sheet": 2, "row_start": 27, "col_start": 28})
        self.assertEqual(original.context["rows"][0][1][0], "27.25")
        page = self.client.get(self.link(original, "字段核对"))
        self.assertEqual((page.context["sheet"].sheet_index, page.context["field_rows"][0][1][0]), (2, ("AB27", "27.25")))
        edge = self.client.get(url, {"sheet": 2, "row_start": 1048576, "col_start": 16384})
        edge_fields = self.client.get(self.link(edge, "字段核对"))
        self.assertEqual(edge_fields.context["field_rows"], [(1048576, [("XFD1048576", None)])])
        self.assertURLEqual(self.link(edge_fields, "返回来源预览"), url + "?sheet=2&row_start=1048576&col_start=16384")
