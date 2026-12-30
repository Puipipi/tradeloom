from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as WorksheetImage
from PIL import Image

from enterprise_portal.models import WorkbookImport
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.api import source_collection
from workbench.intake.storage import INTAKE_MARKER, INTAKE_MARKER_CONTENT, initialize_source_root, open_source, store_source
from workbench.models import IntakeSourceVersion, WorkbookSnapshot


def workbook_bytes(label):
    book = Workbook()
    sheet = book.active
    sheet.title = "进货记录"
    sheet["A1"] = label
    sheet["B1"] = "<script>literal_text</script>"
    sheet["C1"] = "=1+2"
    sheet["M1"] = "UNSHOWN_COLUMN"
    sheet["A21"] = "UNSHOWN_ROW"
    review = book.create_sheet("复核")
    review["A1"] = "第二张表"
    review["M21"] = "SHIFTED_REVIEW_VALUE"
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def uploaded(name, data):
    return SimpleUploadedFile(name, data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def initialize_test_store(data):
    root = data / "private" / "intake"
    root.mkdir(parents=True)
    (root / INTAKE_MARKER).write_text(INTAKE_MARKER_CONTENT, encoding="utf-8", newline="\n")
    return root


class EnterpriseWorkbookTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        self.owner, self.peer, self.factory = [
            User.objects.create_user(username=f"workbook-{role}") for role in ("owner", "peer", "factory")
        ]
        for user in (self.owner, self.peer, self.factory):
            user.groups.add(owners)
        self.factory.groups.add(Group.objects.create(name="工厂登记员"))
        self.url = reverse("enterprise-workbooks")
        self.client.force_login(self.owner)

    @override_settings(TRADELOOM_INTAKE_ROOT=None, TRADELOOM_DATA_ROOT=None)
    def test_missing_storage_has_no_public_fallback(self):
        self.assertContains(self.client.get(self.url), "私有工作簿存储不可用")
        self.assertEqual(self.client.post(self.url, {"workbook": uploaded("x.xlsx", b"fake")}).status_code, 503)
        self.assertEqual(IntakeSourceVersion.objects.count(), 0)

    def test_owner_receipts_reuse_real_desktop_data_and_verify_download(self):
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            root = initialize_test_store(data)
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=root,
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"):
                self.check_owner_receipts(root)

    def test_upload_notice_follows_the_owner_receipt_once_in_each_view(self):
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            (data / "static").mkdir()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"):
                for listing, detail in (
                    ("enterprise-workbooks", "enterprise-workbook-detail"),
                    ("enterprise-workbench-sources", "enterprise-workbench-source-detail"),
                    ("enterprise-workbench-run-reference", "enterprise-workbench-run-reference-detail"),
                ):
                    with self.subTest(listing=listing):
                        self.check_upload_notice(reverse(listing), detail, workbook_bytes(listing))

    def check_upload_notice(self, path, detail, content):
        new, reused = "已新增导入记录", "文件内容完全相同，已复用原导入记录"

        def submit(name, blob, expected):
            response = self.client.post(path, {"workbook": uploaded(name, blob)})
            self.assertEqual(response.status_code, 302)
            page = self.client.get(response.url)
            record = page.context["record"]
            self.assertEqual(record.owner, self.owner)
            self.assertEqual(response.url, reverse(detail, args=[record.pk]))
            self.assertEqual(page.content.count(expected.encode()), 1, expected)
            self.assertNotContains(page, reused if expected == new else new)
            self.assertContains(page, "原&amp;件.xlsx")
            self.assertNotContains(page, "重命名.xlsx")
            self.assertContains(page, f'href="{path}">返回')
            download = reverse("enterprise-workbook-download", args=[record.pk])
            self.assertContains(page, f'href="{download}"')
            self.assertEqual(b"".join(self.client.get(download).streaming_content), blob)
            self.assertNotContains(self.client.get(response.url), expected)
            return record

        first = submit("原&件.xlsx", content, new)
        again = submit("重命名.xlsx", content, reused)
        self.assertEqual((again.pk, again.created_at, again.display_name), (first.pk, first.created_at, "原&件.xlsx"))
        changed = submit("原&件.xlsx", workbook_bytes("changed-" + detail), new)
        self.assertNotEqual(changed.pk, first.pk)
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        response = peer.post(path, {"workbook": uploaded("本人.xlsx", content)})
        self.assertNotEqual(response.url, reverse(detail, args=[first.pk]))
        page = peer.get(response.url)
        self.assertContains(page, new)
        self.assertNotContains(page, "原&amp;件.xlsx")
        self.assertEqual(peer.get(reverse(detail, args=[first.pk])).status_code, 404)

    def test_private_sheet_pictures_are_opt_in_and_paginated(self):
        book = Workbook()
        book.create_sheet("无图")
        for row in range(21, 30):
            png = BytesIO()
            Image.new("RGBA", (300, 200), (20, 80, 140, 128)).save(png, "PNG")
            png.seek(0)
            book.active.add_image(WorksheetImage(png), f"M{row}")
        stream = BytesIO()
        book.save(stream)
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data)):
                response = self.client.post(self.url, {"workbook": uploaded("参考.xlsx", stream.getvalue())})
                self.assertEqual(response.status_code, 302)
                record = WorkbookImport.objects.get(owner=self.owner)
                for route in ("enterprise-workbook-detail", "enterprise-workbench-source-detail",
                              "enterprise-workbench-run-reference-detail"):
                    url = reverse(route, args=[record.pk])
                    self.assertContains(self.client.get(url), "查看本表图片")
                    self.assertNotContains(self.client.get(url), "data:image/")
                    page = self.client.get(url, {"pictures": "1"})
                    self.assertContains(page, "data:image/jpeg;base64,", count=8)
                    self.assertContains(page, "M21")
                    self.assertContains(page, "row_start=21&amp;col_start=13")
                    self.assertNotContains(page, "M29")
                    self.assertNotContains(page, "xl/media/")
                    end = self.client.get(url, {"pictures": "2", "row_start": "33", "col_start": "17"})
                    self.assertContains(end, "M29")
                    self.assertContains(end, "data:image/jpeg;base64,", count=1)
                    self.assertContains(end, "row_start=33&amp;col_start=17&amp;pictures=1")
                    self.assertNotContains(self.client.get(url, {"sheet": "2"}), "查看本表图片")
                    for query in ("pictures=0", "pictures=-1", "pictures=1&pictures=2", "pictures=999999"):
                        self.assertEqual(self.client.get(url + "?" + query).status_code, 400)
                    self.client.force_login(self.peer)
                    self.assertEqual(self.client.get(url, {"pictures": 1}).status_code, 404)
                    self.client.force_login(self.factory)
                    self.assertEqual(self.client.get(url, {"pictures": 1}).status_code, 403)
                    self.client.force_login(self.owner)
                download = self.client.get(reverse("enterprise-workbook-download", args=[record.pk]))
                self.assertEqual(b"".join(download.streaming_content), stream.getvalue())

    def test_reference_photo_search_is_private_bounded_and_uses_verified_pictures(self):
        from urllib.parse import parse_qs, urlsplit
        target = reverse("enterprise-trade-operations") + "?report=recall"
        book = Workbook()
        book.active.title = "空页"
        sheet = book.create_sheet("彩带")
        for row in range(21, 31):
            image = BytesIO()
            Image.new("RGB", (32, 48), (row, 80, 160)).save(image, "PNG")
            image.seek(0)
            sheet.add_image(WorksheetImage(image), f"M{row}")
        data = BytesIO()
        book.save(data)
        with TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=home, TRADELOOM_INTAKE_ROOT=initialize_test_store(home)):
                import_response = self.client.post(self.url, {"workbook": uploaded("春季.xlsx", data.getvalue())})
                self.assertEqual(import_response.status_code, 302)
                private = WorkbookImport.objects.get(owner=self.owner)
                landing = self.client.get(target)
                self.assertContains(landing, "按布样照片找旧图")
                self.assertNotContains(landing, "春季.xlsx")
                request = {"swatches": "1", "book_name": "春季"}
                result = self.client.post(target, request)
                self.assertEqual(result.status_code, 200)
                self.assertIn("no-store", result["Cache-Control"])
                first = result.json()
                self.assertEqual(len(first["pictures"]), 8)
                self.assertEqual(first["name"], "春季.xlsx")
                self.assertEqual(first["sheet"], "彩带")
                link = first["pictures"][0]["url"]
                self.assertEqual(parse_qs(urlsplit(link).query), {
                    "sheet": ["2"], "row_start": ["21"], "col_start": ["13"], "pictures": ["1"]})
                self.assertContains(self.client.get(link), "M21")
                self.assertNotContains(result, "xl/media")
                more = dict(request, cursor=first["next"])
                second = self.client.post(target, more).json()
                self.assertEqual([r["coordinate"] for r in second["pictures"]], ["M29", "M30"])
                self.assertFalse(second["next"])
                self.assertFalse(self.client.post(target, dict(request, book_name="秋季")).json()["pictures"])
                for invalid in ({"cursor": "bad"}, {"swatches": ["1", "1"]}, {"words": "a"},
                                {"sample": uploaded("x.png", b"test")}, {"book_name": "x" * 101}):
                    self.assertEqual(self.client.post(target, {**request, **invalid}).status_code, 403)
                self.client.force_login(self.peer)
                self.assertFalse(self.client.post(target, request).json()["pictures"])
                self.assertEqual(self.client.post(target, more).status_code, 403)
                self.client.force_login(self.factory)
                self.assertEqual(self.client.post(target, request).status_code, 403)
                self.client.force_login(self.owner)
                path = home / "private" / "intake" / "objects" / private.source.storage_key
                path.write_bytes(b"changed")
                failed = self.client.post(target, request).json()
                self.assertEqual(failed["pictures"], [])
                self.assertTrue(failed["unavailable"])
                self.assertFalse(failed["next"])

    def test_private_picture_preview_skips_invalid_media(self):
        from types import SimpleNamespace
        from zipfile import ZipFile
        from enterprise_portal.workbook_pictures import _position, _thumbnail

        buffer = BytesIO()
        Image.new("RGB", (22, 28), "navy").save(buffer, "PNG")
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr("xl/media/1.png", buffer.getvalue())
            archive.writestr("xl/media/broken.png", b"\x89PNG\r\n\x1a\nbroken")
            archive.writestr("xl/media/../private.png", buffer.getvalue())
            for target, warning, mime in (("1.png", "external", "image/png"),
                                          ("1.png", "", "image/jpeg"), ("broken.png", "", "image/png"),
                                          ("absent.png", "", "image/png"), ("../private.png", "", "image/png")):
                ref = SimpleNamespace(target_part="xl/media/" + target, mime_type=mime, warning_code=warning)
                self.assertEqual(_thumbnail(archive, ref), "")
        for coordinate in ("", "A", "XFE1", "A1048577", "A0", "1"):
            self.assertEqual(_position(coordinate), (0, 0))

    def test_region_export_keeps_only_selected_sheet_values_and_pictures(self):
        book = Workbook()
        sheet = book.create_sheet("价格")
        sheet["A1"] = "区域外"
        sheet["M21"] = "=2+3"
        sheet["N21"] = "=1234"
        sheet["N21"].data_type = "s"
        sheet["O21"] = "0000123"
        sheet["P21"] = "较长备注" * 54
        sheet["Q21"] = 15.75
        for anchor in ("A1", "R22"):
            png = BytesIO()
            Image.new("RGB", (50, 30), "green").save(png, "PNG")
            png.seek(0)
            sheet.add_image(WorksheetImage(png), anchor)
        stream = BytesIO()
        book.save(stream)
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data)):
                self.client.post(self.url, {"workbook": uploaded("业务.xlsx", stream.getvalue())})
                record = WorkbookImport.objects.get(owner=self.owner)
                params = {"sheet": 2, "row_start": 21, "col_start": 13}
                for route in ("enterprise-workbench-source-detail", "enterprise-workbench-run-reference-detail",
                              "enterprise-workbook-detail"):
                    url = reverse(route, args=[record.pk])
                    self.assertContains(self.client.get(url, params), "导出本区域")
                    result = self.client.get(url, {**params, "export": "xlsx"})
                    self.assertEqual(result.status_code, 200)
                    self.assertIn("attachment", result["Content-Disposition"])
                    self.assertIn("no-store", result["Cache-Control"])
                    exported = load_workbook(BytesIO(result.content))
                    grid, pics = exported.worksheets
                    self.assertIn("M21:X40", grid["A1"].value)
                    self.assertEqual([c.value for c in grid[4][:6]],
                                     [21, "公式", "=1234", "0000123", "较长备注" * 54, 15.75])
                    self.assertEqual(grid["C4"].data_type, "s")
                    self.assertNotIn("区域外", [c.value for row in grid for c in row])
                    self.assertEqual(len(pics._images), 1)
                    self.assertEqual(pics["A2"].value, "R22")
                    printable = self.client.get(url, {**params, "export": "print"})
                    self.assertContains(printable, "打印或另存 PDF")
                    self.assertContains(printable, "M21:X40")
                    self.assertContains(printable, "较长备注" * 54)
                    self.assertContains(printable, "data:image/jpeg;base64,", count=1)
                    self.assertContains(printable, 'href="?sheet=2&amp;row_start=21&amp;col_start=13"')
                    self.assertNotContains(printable, "区域外")
                    self.assertIn("no-store", printable["Cache-Control"])
                    self.assertEqual(self.client.get(url + "?export=print&pictures=1").status_code, 400)
                    self.assertEqual(self.client.get(url + "?export=xlsx&export=xlsx").status_code, 400)
                    self.assertEqual(self.client.get(url + "?export=html").status_code, 400)
                    self.client.force_login(self.peer)
                    self.assertEqual(self.client.get(url + "?export=xlsx").status_code, 404)
                    self.assertEqual(self.client.get(url + "?export=print").status_code, 404)
                    self.client.force_login(self.factory)
                    self.assertEqual(self.client.get(url + "?export=xlsx").status_code, 403)
                    self.assertEqual(self.client.get(url + "?export=print").status_code, 403)
                    self.client.force_login(self.owner)

    @staticmethod
    def _wps_picture_file(book):
        from zipfile import ZipFile

        stream, png = BytesIO(), BytesIO()
        book.save(stream)
        Image.new("RGB", (30, 16), "purple").save(png, "PNG")
        ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        def picture(key, rid):
            return (f'<etc:cellImage><xdr:pic><xdr:nvPicPr><xdr:cNvPr name="ID_{key}"/></xdr:nvPicPr>'
                    f'<xdr:blipFill><a:blip r:embed="{rid}"/></xdr:blipFill></xdr:pic></etc:cellImage>')
        with ZipFile(stream, "a") as archive:
            archive.writestr("xl/media/item.png", png.getvalue())
            archive.writestr("xl/cellimages.xml", (
                '<etc:cellImages xmlns:etc="http://www.wps.cn/officeDocument/2017/etCustomData" '
                'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
                f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="{ns}">'
                + picture("ONE", "rId1") + picture("TWO", "rId1") + picture("EXTERNAL", "rId2")
                + picture("DUP", "rId1") * 2 + picture("REUSED", "rId3") + '</etc:cellImages>'))
            archive.writestr("xl/_rels/cellimages.xml.rels", (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{ns}/image" Target="media/item.png"/>'
                f'<Relationship Id="rId2" Type="{ns}/image" Target="media/item.png" TargetMode="External"/>'
                + f'<Relationship Id="rId3" Type="{ns}/image" Target="media/item.png"/>' * 2
                + '</Relationships>'))
        return stream.getvalue()

    def test_private_wps_cell_pictures_require_unique_internal_relationships(self):
        book = Workbook()
        for i, key in enumerate(("ONE", "TWO", "EXTERNAL", "DUP", "BROKEN", "REUSED"), 1):
            book.active[f"C{i}"] = f'=DISPIMG("ID_{key}",1)'
        book.active["C2"] = '=_xlfn.DISPIMG( "ID_TWO" , 1 )'
        book.active["C7"] = '=IF(TRUE,DISPIMG("ID_ONE",1),0)'
        book.active["C8"] = 'DISPIMG("ID_TWO",1)'
        book.create_sheet("第二页")["B1"] = '=DISPIMG("ID_TWO",1)'
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data)):
                response = self.client.post(self.url, {"workbook": uploaded("WPS.xlsx", self._wps_picture_file(book))})
                self.assertEqual(response.status_code, 302)
                self.assertContains(self.client.get(response.url), "查看本表图片")
                first = self.client.get(response.url, {"pictures": "1"})
                self.assertContains(first, "data:image/jpeg;base64,", count=2)
                self.assertContains(first, "无法预览", count=4)
                self.assertContains(first, "查看 C2")
                self.assertNotContains(first, "查看 C7")
                self.assertNotContains(first, "查看 C8")
                self.assertNotContains(first, "ID_ONE")
                second = self.client.get(response.url, {"pictures": "1", "sheet": "2"})
                self.assertContains(second, "查看 B1")
                self.assertContains(second, "data:image/jpeg;base64,", count=1)
                self.assertNotContains(second, "查看 C1")

    def test_wps_export_limits_only_pictures_in_the_selected_region(self):
        book = Workbook()
        sheet = book.active
        for number in range(1, 101):
            sheet[f"A{number}"] = '=DISPIMG("ID_ONE",1)'
        sheet["M101"] = '=_xlfn.DISPIMG("ID_TWO",1)'
        sheet["M102"] = '=DISPIMG("ID_EXTERNAL",1)'
        sheet["Z101"] = '=DISPIMG("ID_ONE",1)'
        dense = book.create_sheet("密集区")
        for row in range(1, 18):
            for col in range(1, 9):
                dense.cell(row, col, '=DISPIMG("ID_ONE",1)')
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data)):
                response = self.client.post(self.url, {"workbook": uploaded("区域.xlsx", self._wps_picture_file(book))})
                self.assertEqual(response.status_code, 302)
                url = response.url
                self.assertContains(self.client.get(url, {"pictures": 1}), "前 100 处")
                region = {"row_start": 101, "col_start": 13}
                printable = self.client.get(url, {**region, "export": "print"})
                self.assertContains(printable, "data:image/jpeg;base64,", count=1)
                self.assertContains(printable, "无法预览", count=1)
                self.assertNotContains(printable, "前 100 处")
                self.assertNotContains(printable, "Z101")
                copy = load_workbook(BytesIO(self.client.get(url, {**region, "export": "xlsx"}).content))
                self.assertEqual([row[0] for row in list(copy["图片"].values)[1:]], ["M101", "M102"])
                self.assertEqual(len(copy["图片"]._images), 1)
                self.assertNotIn("前 100 处", copy.active["A2"].value)
                crowded = self.client.get(url, {"sheet": 2, "export": "print"})
                self.assertContains(crowded, "本区域前 100 处")
                self.assertContains(crowded, "data:image/jpeg;base64,", count=16)
                copy = load_workbook(BytesIO(self.client.get(url, {"sheet": 2, "export": "xlsx"}).content))
                self.assertEqual(copy["图片"].max_row, 101)
                self.assertEqual(copy["图片"]["A101"].value, "D13")
                self.assertEqual(len(copy["图片"]._images), 16)
                self.assertIn("本区域前 100 处", copy.active["A2"].value)

    def test_startup_initializes_a_clean_store_and_keeps_existing_files(self):
        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            root = data / "private" / "intake"
            root.mkdir(parents=True)
            unknown = root / "existing-file.xlsx"
            unknown.write_bytes(b"existing data")
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=root,
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"):
                with self.assertRaises(ValidationError):
                    initialize_source_root()
                self.assertEqual(unknown.read_bytes(), b"existing data")
                self.assertFalse((root / INTAKE_MARKER).exists())
                unknown.unlink()
                self.assertEqual(initialize_source_root(), root)
                unknown.write_bytes(b"owned data")
                self.assertEqual(initialize_source_root(), root)
                self.assertEqual(unknown.read_bytes(), b"owned data")

    def test_embedded_sources_share_original_pane_and_owner_workbook_receipts(self):
        self.check_embedded_sources("enterprise-workbench-sources", "enterprise-workbench-source-detail")

    def test_run_reference_keeps_upload_preview_and_peer_boundaries_in_the_pane(self):
        self.check_embedded_sources("enterprise-workbench-run-reference", "enterprise-workbench-run-reference-detail")

    def check_embedded_sources(self, list_route, detail_route):
        path = reverse(list_route)
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.assertEqual(client.get(path).status_code, 302)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(path).status_code, 302)

        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            root = initialize_test_store(data)
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=root,
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"):
                client.force_login(self.owner)
                listing = client.get(path)
                self.assertTemplateUsed(listing, "workbench/intake_sources.html")
                self.assertContains(listing, 'data-business-iframe="true"')
                self.assertContains(listing, 'data-testid="intake-upload"')
                self.assertNotContains(listing, "/api/intake/")
                self.assertEqual(listing["X-Frame-Options"], "DENY")
                self.assertIn("no-store", listing["Cache-Control"])
                content = workbook_bytes("嵌入资料")
                self.assertEqual(client.post(path, {"workbook": uploaded("嵌入资料.xlsx", content)}).status_code, 403)
                response = client.post(path, {
                    "workbook": uploaded("嵌入资料.xlsx", content),
                    "csrfmiddlewaretoken": listing.cookies["csrftoken"].value,
                })
                record = WorkbookImport.objects.get(owner=self.owner)
                detail_path = reverse(detail_route, args=[record.pk])
                self.assertRedirects(response, detail_path)
                detail = client.get(detail_path)
                self.assertContains(detail, "嵌入资料")
                # The entire visible row is the link, including its padded edges.
                self.assertContains(
                    client.get(path),
                    f'<a class="intake-source-item" href="{detail_path}">嵌入资料.xlsx</a>',
                    html=True, count=1,
                )
                self.assertContains(
                    detail,
                    f'<a class="intake-source-item" href="{detail_path}" aria-current="true">嵌入资料.xlsx</a>',
                    html=True, count=1,
                )
                self.assertContains(detail, "公式")
                self.assertContains(detail, f'action="{path}"')
                self.assertNotContains(detail, "UNSHOWN_")
                self.assertContains(client.get(detail_path + "?sheet=2"), "第二张表")
                self.check_shifted_preview(client, detail_path)
                self.assertContains(client.get(self.url), "嵌入资料.xlsx")
                download_path = reverse("enterprise-workbook-download", args=[record.pk])
                self.assertContains(detail, download_path)
                self.assertEqual(b"".join(client.get(download_path).streaming_content), content)

                client.force_login(self.peer)
                self.assertNotContains(client.get(path), "嵌入资料.xlsx")
                self.assertEqual(client.get(detail_path).status_code, 404)
                self.assertEqual(client.get(detail_path, {"row_start": 21, "col_start": 13}).status_code, 404)
                self.assertEqual(client.get(download_path).status_code, 404)
                client.force_login(self.factory)
                self.assertEqual(client.get(path).status_code, 403)
                self.assertEqual(client.get(detail_path).status_code, 403)
                self.assertEqual(client.get(detail_path, {"row_start": 21, "col_start": 13}).status_code, 403)

    def check_shifted_preview(self, client, url):
        shifted = client.get(url, {"sheet": 2, "row_start": 21, "col_start": 13})
        self.assertContains(shifted, "查看区域")
        self.assertContains(shifted, "SHIFTED_REVIEW_VALUE")
        self.assertNotContains(shifted, "<td>第二张表</td>")
        self.assertContains(shifted, '<option value="2" selected>复核</option>', html=True)
        self.assertContains(shifted, '<th scope="col">M</th>', html=True)
        self.assertContains(shifted, '>21</th>')
        self.assertContains(shifted, 'name="row_start" type="number" min="1" max="1048576" value="21"')
        self.assertContains(shifted, 'name="col_start" type="number" min="1" max="16384" value="13"')

        edge = client.get(url, {"row_start": 1_048_576, "col_start": 16_384})
        self.assertContains(edge, '<th scope="col">XFD</th>', html=True)
        self.assertContains(edge, '>1048576</th>')
        self.assertEqual(len(edge.context["rows"]), 1)
        self.assertEqual(len(edge.context["rows"][0][1]), 1)

        for query in (
            "sheet=1&sheet=2", "sheet=01", "row_start=1&row_start=21",
            "col_start=1&col_start=13", "row_start=1&unknown=1",
            "row_start=0", "row_start=1048577", "row_start=1.5",
            "col_start=16385", "col_start=-2", "col_start=",
        ):
            with self.subTest(query=query):
                self.assertEqual(client.get(f"{url}?{query}").status_code, 400)

    def check_owner_receipts(self, root):
        legacy, _ = store_source(uploaded("OLD-DESKTOP-NAME.xlsx", workbook_bytes("旧全局资料")))
        self.assertNotContains(self.client.get(self.url), "OLD-DESKTOP-NAME")
        self.assertEqual(self.client.get(reverse("enterprise-workbook-detail", args=[UUID(legacy.pk)])).status_code, 404)

        data = workbook_bytes("合成原件")

        def upload(name):
            return self.client.post(self.url, {"workbook": uploaded(name, data)})

        first = upload("手机来源.xlsx")
        self.assertEqual(first.status_code, 302)
        url = first["Location"]
        self.assertEqual(upload("重试.xlsx")["Location"], url)
        record = WorkbookImport.objects.get(owner=self.owner)
        self.assertEqual(WorkbookImport.objects.count(), 1)
        self.assertEqual(IntakeSourceVersion.objects.count(), 2)
        self.assertTrue(WorkbookSnapshot.objects.filter(source_id=record.source_id, status="ready").exists())
        desk = source_collection(RequestFactory().get("/api/intake/sources"))
        self.assertIn(record.source_id.encode("ascii"), desk.content)
        with open_source(record.source_id) as handle:
            self.assertEqual(handle.read(), data)

        page = self.client.get(url)
        self.assertContains(page, "合成原件")
        self.assertContains(page, "&lt;script&gt;literal_text&lt;/script&gt;")
        self.assertContains(page, "公式")
        for marker in ("UNSHOWN_", "=1+2", record.source.storage_key, "<script>literal_text</script>"):
            self.assertNotContains(page, marker)
        self.assertContains(self.client.get(url + "?sheet=2"), "第二张表")
        self.check_shifted_preview(self.client, url)
        download = self.client.get(url + "download/")
        self.assertTrue(download["Content-Disposition"].startswith("attachment"))
        self.assertEqual(b"".join(download.streaming_content), data)
        self.assertEqual(self.client.post(self.url, {"workbook": uploaded("坏文件.xlsx", b"bad")}).status_code, 400)
        self.assertEqual(IntakeSourceVersion.objects.count(), 2)

        self.client.force_login(self.peer)
        self.assertNotContains(self.client.get(self.url), "手机来源.xlsx")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(url + "download/").status_code, 404)
        peer = upload("本人同件.xlsx")
        self.assertNotEqual(peer["Location"], url)
        self.assertEqual(WorkbookImport.objects.get(owner=self.peer).source_id, record.source_id)
        self.assertNotContains(self.client.get(peer["Location"]), "手机来源.xlsx")
        self.client.force_login(self.factory)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(upload("工厂尝试.xlsx").status_code, 403)
        self.client.force_login(self.owner)
        path = root / "objects" / record.source.storage_key
        path.write_bytes(b"x" * len(data))
        self.assertEqual(self.client.get(url).status_code, 503)
        self.assertEqual(self.client.get(url + "download/").status_code, 503)

    def test_embedded_workbook_detail_keeps_selected_receipt_page(self):
        from datetime import timedelta

        from enterprise_portal.workbooks import register_upload

        with TemporaryDirectory() as directory:
            data = Path(directory).resolve()
            root = initialize_test_store(data)
            (data / "static").mkdir()
            with override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=root,
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static"):
                receipts = [
                    register_upload(self.owner, uploaded("same.xlsx", workbook_bytes(f"item-{i}")))
                    for i in range(26)
                ]
                # Exercise the UUID tie-break at the page boundary and exclude a newer peer receipt.
                WorkbookImport.objects.filter(pk__in=[row.pk for row in receipts[:2]]).update(
                    created_at=receipts[0].created_at - timedelta(days=1),
                )
                register_upload(self.peer, uploaded("other.xlsx", workbook_bytes("other")))
                boundary, selected = sorted(receipts[:2], key=lambda row: row.pk)
                for route, detail in (
                    ("enterprise-workbench-sources", "enterprise-workbench-source-detail"),
                    ("enterprise-workbench-run-reference", "enterprise-workbench-run-reference-detail"),
                ):
                    with self.subTest(route=route):
                        url = reverse(detail, args=[selected.pk])
                        self.assertContains(self.client.get(reverse(route), {"page": 2}), f'href="{url}"')
                        for receipt, number in ((boundary, 1), (selected, 2)):
                            path = reverse(detail, args=[receipt.pk])
                            response = self.client.get(path, {"sheet": 2})
                            self.assertEqual(response.context["page"].number, number)
                            self.assertContains(response, f'href="{path}" aria-current="true"', count=1)
                            self.assertContains(response, "第二张表")
                        self.assertEqual(self.client.get(url, {"page": 2}).status_code, 400)
                source = reverse("enterprise-workbench-source-detail", args=[selected.pk])
                fields = self.client.get(source, {"tab": "fields", "sheet": 1})
                self.assertEqual(fields.context["page"].number, 2)
                self.assertContains(fields, f'href="{source}" aria-current="true"')
