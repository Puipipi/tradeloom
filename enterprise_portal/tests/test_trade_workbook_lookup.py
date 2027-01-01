"""Private history lookup using the actual workbook importer, views and source link."""
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import override_settings
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import WorkbookImport
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.storage import open_source
from . import test_owner_supplier_quotes as accounts
from .test_workbooks import initialize_test_store, uploaded


class WorkbookLookupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(accounts.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = accounts.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.target = reverse("enterprise-trade-operations") + "?report=recall"
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = initialize_test_store(home)
        self.enterContext(override_settings(TRADELOOM_DATA_ROOT=home, TRADELOOM_INTAKE_ROOT=self.root))

    def book(self, name, values):
        previous = set(WorkbookImport.objects.filter(owner=self.owner).values_list("pk", flat=True))
        book = Workbook()
        sheet = book.create_sheet("色卡")
        for address, value in values.items():
            sheet[address] = value
        data = BytesIO()
        book.save(data)
        response = self.client.post(reverse("enterprise-workbooks"), dict(
            csrfmiddlewaretoken=self.csrf, workbook=uploaded(name, data.getvalue())))
        self.assertEqual(response.status_code, 302)
        return WorkbookImport.objects.filter(owner=self.owner).exclude(pk__in=previous).get()

    def search(self, value, **fields):
        return self.client.post(self.target, dict(csrfmiddlewaretoken=self.csrf, cell_value=value, **fields))

    def links(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return [unescape(url) for url in re.findall(r'href="([^"]+)"', response.content.decode())
                if "row_start=" in url]

    def test_matching_cells_return_to_the_exact_private_source(self):
        code = "Private-Thread-649"
        name = "Private-Range.xlsx"
        first = self.book(name, {"M21": code, "N21": "Review-A"})
        second = self.book(name, {"AA84": code, "AB84": "Review-B"})
        self.assertContains(self.client.get(self.target), "按单元格查原表")
        response = self.search(code, cell_book="Private-Range")
        links = self.links(response)
        self.assertEqual(len(links), 2)
        for record, row, col, marker in [(first, "21", "13", "Review-A"), (second, "84", "27", "Review-B")]:
            route = reverse("enterprise-workbench-source-detail", args=[record.pk])
            link, = [url for url in links if urlsplit(url).path == route]
            self.assertEqual(parse_qs(urlsplit(link).query), {"sheet": ["2"], "row_start": [row], "col_start": [col]})
            self.assertNotContains(response, marker)
            detail = self.client.get(link)
            self.assertContains(detail, code)
            self.assertContains(detail, marker)
        for url in re.findall(r'(?:href|action)="([^"]+)"', response.content.decode()):
            self.assertNotIn("Private-", url)
        self.assertEqual(self.links(self.search(code, cell_book="Other")), [])
        peer, csrf = self.verified_client(self.other_owner)
        self.assertEqual(self.links(peer.post(self.target, dict(csrfmiddlewaretoken=csrf, cell_value=code))), [])
        self.assertEqual(peer.get(links[0]).status_code, 404)

    def test_shared_source_bytes_keep_each_import_receipt_private(self):
        original = self.book("Private-owner.xlsx", {"B2": "SharedCode"})
        peer, token = self.verified_client(self.other_owner)
        with open_source(original.source_id) as data:
            response = peer.post(reverse("enterprise-workbooks"), dict(
                csrfmiddlewaretoken=token, workbook=uploaded("Private-peer.xlsx", data.read())))
        self.assertEqual(response.status_code, 302)
        other = WorkbookImport.objects.get(owner=self.other_owner, source=original.source)
        for client, csrf, own, foreign in ((peer, token, other, original), (self.client, self.csrf, original, other)):
            page = client.post(self.target, dict(csrfmiddlewaretoken=csrf, cell_value="SharedCode"))
            link, = self.links(page)
            self.assertEqual(urlsplit(link).path, reverse("enterprise-workbench-source-detail", args=[own.pk]))
            self.assertContains(page, own.display_name)
            self.assertNotContains(page, foreign.display_name)
            self.assertNotContains(page, str(foreign.pk))
            self.assertContains(client.get(link), "SharedCode")

    def test_literal_codes_preserve_leading_zeroes_and_skip_formulas(self):
        self.book("Codes.xlsx", {"A1": 603, "A2": "603", "A3": "0603", "A4": "1603",
                                "A5": "=603", "A6": '="OnlyInFormula"', "A7": "Shade_%", "A8": "Shade42",
                                "A9": 4006381333931, "A10": "<b>literal</b>"})
        def rows(value):
            return sorted(parse_qs(urlsplit(u).query)["row_start"][0] for u in self.links(self.search(value)))
        self.assertEqual(rows("603"), ["1", "2"])
        self.assertEqual(rows("0603"), ["3"])
        self.assertEqual(rows("OnlyInFormula"), [])
        self.assertEqual(rows("Shade_%"), ["7"])
        self.assertEqual(rows("4006381333931"), ["9"])
        self.assertEqual(rows("<b>literal</b>"), ["10"])
        self.assertNotContains(self.search("<b>literal</b>"), "<b>literal</b>")

    def test_bounded_batches_and_independent_unavailable_source(self):
        for number in range(4):
            self.book(f"Book-{number}.xlsx", {"A1": "Marker", "B1": number})
        with patch("enterprise_portal.trade_recall.open_source", wraps=open_source) as opened:
            page = self.search("Marker")
            first = self.links(page)
            self.assertEqual((len(first), opened.call_count), (3, 3))
            self.assertContains(page, 'name="cell_page" value="2"')
            second = self.links(self.search("Marker", cell_page="2"))
            self.assertEqual((len(set(first + second)), opened.call_count), (4, 4))
        broken = self.book("Invalid.xlsx", {"D6": "Marker"})
        p = self.root / "objects" / broken.source.storage_key
        raw = p.read_bytes()
        p.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        page = self.search("Marker")
        self.assertContains(page, "原表暂不可用")
        self.assertNotContains(page, str(broken.pk))
        self.assertEqual(len(self.links(page)), 2)
        self.book("Frequent.xlsx", {f"C{n}": "Marker" for n in range(1, 13)})
        frequent = self.search("Marker", cell_book="Frequent")
        self.assertEqual(len(self.links(frequent)), 5)
        self.assertContains(frequent, "仅列前 5 处")

    def test_repeated_titles_allow_bounded_navigation_to_later_exact_codes(self):
        code = "0007-Ab"
        book = self.book("Fair.xlsx", {
            **{f"A{n}": code for n in (1, 11, 21, 31, 41)}, "A2": "SKU", "A12": "SKU",
            "AA53": code, "AB53": "First-detail", "AA74": code, "AB74": "Second-detail",
            "AA75": "0007-AB", "AA76": "7-Ab", "AA77": "0007-Ab-extra",
        })
        for index in range(3):
            self.book(f"Fair-title-{index}.xlsx", {"A2": "SKU", "B2": index})

        def cursor(page, label):
            match = re.search(r'name="cell_cursor" value="([^"]+)">' + label, page.content.decode())
            self.assertIsNotNone(match)
            return unescape(match.group(1))

        options = {"cell_book": "fair", "cell_page": "2"}
        first = self.search(code, **options)
        self.assertEqual(len(self.links(first)), 5)
        after = cursor(first, "下 5 处")
        self.assertContains(first, 'name="cell_page" value="2"')
        self.assertContains(first, 'name="cell_book" value="fair"')
        with patch("enterprise_portal.trade_recall.open_source", wraps=open_source) as opened:
            later = self.search(code, **options, cell_cursor=after)
        self.assertEqual(opened.call_count, 1)
        self.assertNotContains(later, "下 5 处")
        self.assertNotContains(later, "First-detail")
        self.assertEqual(len(self.links(later)), 2)
        for link, row, marker in zip(self.links(later), (53, 74), ("First-detail", "Second-detail")):
            self.assertEqual(urlsplit(link).path, reverse("enterprise-workbench-source-detail", args=[book.pk]))
            self.assertEqual(parse_qs(urlsplit(link).query),
                             {"sheet": ["2"], "row_start": [str(row)], "col_start": ["27"]})
            self.assertNotIn(code, link)
            detail = self.client.get(link)
            self.assertEqual(detail.context["rows"][0][1][:2], [code, marker])
        previous = self.search(code, **options, cell_cursor=cursor(later, "上 5 处"))
        self.assertEqual(self.links(previous), self.links(first))
        self.assertNotContains(previous, "上 5 处")

    def test_continuation_rechecks_receipt_search_and_source_without_fallback(self):
        book = self.book("Same.xlsx", {f"C{n}": "000007" for n in range(1, 13)})
        first = self.search("000007")
        match = re.search(r'name="cell_cursor" value="([^"]+)">下 5 处', first.content.decode())
        self.assertIsNotNone(match)
        token = unescape(match.group(1))
        older = self.search("000007", cell_cursor=token)
        self.assertEqual(len(self.links(older)), 5)
        self.assertFalse(set(self.links(first)) & set(self.links(older)))
        self.assertContains(older, "上 5 处")
        self.assertContains(older, "下 5 处")
        self.assertEqual(self.search("000007", cell_cursor=[token, token]).status_code, 403)
        peer, csrf = self.verified_client(self.other_owner)
        for response in (self.search("7", cell_cursor=token), self.search("000007", cell_book="Same", cell_cursor=token),
                         self.search("000007", cell_cursor=token + "x"),
                         peer.post(self.target, dict(csrfmiddlewaretoken=csrf, cell_value="000007", cell_cursor=token))):
            self.assertEqual(self.links(response), [])
            self.assertNotContains(response, str(book.pk))
            self.assertContains(response, "请重新查找")
        with patch("enterprise_portal.trade_recall.open_source", side_effect=OSError):
            missing = self.search("000007", cell_cursor=token)
        self.assertEqual(self.links(missing), [])
        self.assertContains(missing, "原表暂不可用")
        WorkbookImport.objects.filter(pk=book.pk).update(owner=self.other_owner)
        self.book("Same.xlsx", {"Z22": "000007"})
        changed = self.search("000007", cell_cursor=token)
        self.assertContains(changed, "请重新查找")
        self.assertEqual(self.links(changed), [])
        self.assertEqual(self.client.get(self.links(older)[0]).status_code, 404)

    def test_post_only_and_existing_role_boundaries(self):
        self.book("Hidden.xlsx", {"D5": "Needle"})
        self.assertNotContains(self.client.get(self.target + "&cell_value=Needle"), "Hidden.xlsx")
        self.assertEqual(self.client.post(self.target, {"cell_value": "Needle"}).status_code, 403)
        for fields in ({"words": "x"}, {"swatches": "1"}, {"cell_page": ["1", "2"]},
                       {"file": uploaded("x.xlsx", b"invalid")}):
            self.assertEqual(self.search("Needle", **fields).status_code, 403)
        self.assertEqual(self.search(["Needle", "Other"]).status_code, 403)
        for value in ("", " " * 3, "X" * 121):
            self.assertEqual(self.links(self.search(value)), [])
        blocked = EmailVerifiedClient()
        blocked.force_login(self.registrar)
        self.assertEqual(blocked.post(self.target, {"cell_value": "Needle"}).status_code, 403)
