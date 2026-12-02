from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from openpyxl import Workbook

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
