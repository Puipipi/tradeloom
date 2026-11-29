import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse
from PIL import Image

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Product, ProductRevision, Task, TaskFile
from workbench.services import WorkbenchService

HEADERS = "sku,name,category,material,size,color,image_filename"
ROW = "织贸-1,合成样品,辅料,棉,12 cm,红色,unused.png"


def csv_upload(content=None):
    if content is None:
        content = ("\ufeff" + HEADERS + "\r\n" + ROW + "\r\n").encode()
    return SimpleUploadedFile("商品资料.csv", content, content_type="text/csv")


def png_upload(name="织贸-1.png"):
    content = io.BytesIO()
    Image.new("RGB", (2, 2), color="red").save(content, format="PNG")
    return SimpleUploadedFile(name, content.getvalue(), content_type="image/png")


class EnterpriseProductImportTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        factory_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        )
        owner_group.permissions.add(*grants)
        factory_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="import-owner", email="owner@example.test")
        cls.other_owner = User.objects.create_user(username="another-owner", email="other@example.test")
        cls.factory = User.objects.create_user(username="import-factory", email="factory@example.test")
        cls.reader = User.objects.create_user(username="import-reader", email="reader@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.factory.groups.add(factory_group)
        cls.reader.user_permissions.add(grants.get(codename="view_business_data"))

    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory(prefix="tl-import-media-")
        self.addCleanup(scratch.cleanup)
        self.media = Path(scratch.name)
        settings = self.settings(MEDIA_ROOT=self.media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.products_url = reverse("enterprise-workbench-products")
        self.client.force_login(self.owner)

    def token_for(self, client):
        page = client.get(self.products_url)
        self.assertContains(page, 'data-testid="enterprise-product-import"')
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertContains(page, f'action="{self.products_url}"')
        return page.context["product_import_token"]

    def submit(self, token, *, client=None, csv_file=None, **fields):
        data = {"title": "企业样品批次", "import_token": token, "products_csv": csv_file or csv_upload()}
        return (client or self.client).post(self.products_url, data | fields)

    def assert_empty(self):
        for table in (Task, TaskFile, Product, ProductRevision):
            self.assertFalse(table.objects.exists())
        self.assertEqual(list(self.media.iterdir()), [])

    def test_owner_imports_bom_and_unicode_with_private_image_and_replay(self):
        token = self.token_for(self.client)
        file = png_upload()
        expected_image = file.read()
        file.seek(0)
        response = self.submit(token, images=[file])
        task = Task.objects.get()
        batch_url = reverse("enterprise-batch-detail", args=[task.pk])
        self.assertRedirects(response, batch_url)
        self.assertEqual(task.status, "awaiting_confirmation")
        self.assertEqual(task.title, "企业样品批次")
        product = Product.objects.get()
        self.assertEqual((product.sku, product.name, product.image_filename, product.missing_fields),
                         ("织贸-1", "合成样品", "织贸-1.png", []))
        revision = ProductRevision.objects.get()
        self.assertEqual((revision.product_id, revision.version), (product.pk, 1))
        self.assertEqual(TaskFile.objects.count(), 2)
        self.assertEqual(len(list(self.media.iterdir())), 2)
        self.assertRedirects(self.submit(token, images=[png_upload()]), batch_url)
        self.assertEqual(Task.objects.count(), 1)
        self.assertEqual(len(list(self.media.iterdir())), 2)

        batch = self.client.get(batch_url)
        image_url = reverse("enterprise-batch-product-photo", args=[task.pk, product.pk])
        self.assertContains(batch, f'src="{image_url}"')
        self.assertContains(batch, f'href="{self.products_url}"')
        image = self.client.get(image_url)
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertEqual(image.content, expected_image)
        self.assertIn("private", image["Cache-Control"])
        self.assertContains(self.client.get(self.products_url, {"q": "织贸-1"}), "合成样品")
        for attachment in TaskFile.objects.all():
            self.assertEqual(self.client.get("/uploads/" + attachment.stored_name).status_code, 404)
            self.assertEqual(self.client.get("/media/" + attachment.stored_name).status_code, 404)
        for user in (self.factory, self.reader):
            self.client.force_login(user)
            self.assertEqual(self.client.get(image_url).status_code, 403)

    def test_optional_image_and_new_form_allow_a_new_batch_for_same_sku(self):
        first = self.submit(self.token_for(self.client))
        second = self.submit(self.token_for(self.client))
        self.assertEqual((first.status_code, second.status_code), (302, 302))
        self.assertNotEqual(first["Location"], second["Location"])
        self.assertEqual(Task.objects.count(), 2)
        self.assertEqual(TaskFile.objects.filter(kind="image").count(), 0)
        self.assertTrue(all(product.missing_fields == ["图片"] for product in Product.objects.all()))

    def test_post_rechecks_verified_owner_and_csrf(self):
        token = self.token_for(self.client)
        self.assertEqual(self.client.put(self.products_url).status_code, 405)
        self.assertEqual(self.client.post(reverse("enterprise-products")).status_code, 405)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(self.products_url), 'data-testid="enterprise-product-import"')
        self.assertEqual(self.submit(token).status_code, 403)
        self.client.force_login(self.factory)
        self.assertNotContains(self.client.get(self.products_url), 'data-testid="enterprise-product-import"', status_code=403)
        self.assertEqual(self.submit(token).status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(self.submit(token, client=unverified).status_code, 403)
        self.client.force_login(self.other_owner)
        self.assertContains(self.submit(token), "导入表单已失效", status_code=400)
        strict = EmailVerifiedClient(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        fresh = self.token_for(strict)
        self.assertEqual(self.submit(fresh, client=strict).status_code, 403)
        self.assert_empty()
        success = self.submit(fresh, client=strict, csrfmiddlewaretoken=strict.cookies["csrftoken"].value)
        self.assertEqual(success.status_code, 302)

    def test_bad_input_shows_form_error_and_writes_no_batch_records_or_files(self):
        token = self.token_for(self.client)
        malformed = [
            (csv_upload(b"\xff"), {}, "UTF-8"),
            (csv_upload((HEADERS + "\n" + ROW + "\n" + ROW).encode()), {}, "SKU 与前面的商品重复"),
            (csv_upload((HEADERS + "\n" + ROW + ",EXTRA\n").encode()), {}, "列数与表头不一致"),
            (csv_upload((HEADERS + "\n" + "x" * 121 + ",a,b,c,d,e,\n").encode()), {}, "货号过长"),
            (csv_upload(b" " * (1024 * 1024 + 1)), {}, "不超过 1 MB"),
            (csv_upload(), {"title": "x" * 121}, "批次标题"),
            (csv_upload(), {"images": [png_upload("unmatched.png")]}, "SKU 完全一致"),
            (csv_upload(), {"images": [png_upload(), png_upload()]}, "SKU 完全一致"),
            (csv_upload(), {"images": [SimpleUploadedFile("织贸-1.png", b"Not PNG")]}, "图片格式无效"),
        ]
        for csv_file, fields, message in malformed:
            with self.subTest(message=message):
                response = self.submit(token, csv_file=csv_file, **fields)
                self.assertContains(response, 'data-testid="product-import-error"', status_code=400)
                self.assertContains(response, message, status_code=400)
                self.assert_empty()
                token = response.context["product_import_token"]
        self.assertEqual(self.submit(token).status_code, 302)

    def test_database_or_disk_failure_removes_written_files_and_allows_retry(self):
        token = self.token_for(self.client)
        with patch("workbench.services.sync_revision_from_product", side_effect=IntegrityError("synthetic")):
            with self.assertRaises(IntegrityError):
                self.submit(token, images=[png_upload()])
        self.assert_empty()

        store = WorkbenchService._store_file
        def fail_after_image(*args):
            record = store(*args)
            if record.kind == "image":
                raise OSError("synthetic")
            return record

        with patch.object(WorkbenchService, "_store_file", autospec=True, side_effect=fail_after_image):
            with self.assertRaises(OSError):
                self.submit(token, images=[png_upload()])
        self.assert_empty()
        self.assertEqual(self.submit(token, images=[png_upload()]).status_code, 302)
