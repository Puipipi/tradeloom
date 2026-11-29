from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Product, ProductRevision, Task, TaskFile
from workbench.products.versions import sync_revision_from_product


class BatchConfirmationFixtures:
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        owner_group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        cls.grant = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="confirm_product_batch",
        )
        cls.owner = User.objects.create_user("batch-owner")
        cls.reader = User.objects.create_user("batch-owner-read-only")
        cls.registrar = User.objects.create_user("batch-registrar")
        cls.ops = User.objects.create_user("batch-ops")
        for user in (cls.owner, cls.reader, cls.registrar, cls.ops):
            user.groups.add(owner_group)
        cls.registrar.groups.add(Group.objects.create(name="工厂登记员"))
        cls.ops.groups.add(Group.objects.create(name="服务运维员"))
        for user in (cls.owner, cls.registrar, cls.ops):
            user.user_permissions.add(cls.grant)
        now = timezone.now()
        cls.batch = Task.objects.create(
            title="待确认批次", mode="test", status="awaiting_confirmation", created_at=now, updated_at=now,
        )
        cls.other = Task.objects.create(
            title="其他批次", mode="test", status="awaiting_confirmation", created_at=now, updated_at=now,
        )
        cls.empty = Task.objects.create(
            title="空批次", mode="test", status="awaiting_confirmation", created_at=now, updated_at=now,
        )
        cls.existing = cls.product(cls.batch, "THIS-001", now)
        cls.legacy = cls.product(cls.batch, "THIS-002", now)
        cls.foreign = cls.product(cls.other, "OTHER-001", now)
        cls.revision = sync_revision_from_product(cls.existing, actor="fixture")

    @staticmethod
    def product(task, sku, now):
        return Product.objects.create(
            task=task, position=1, sku=sku, name="合成商品", category="成品",
            material="合成材质", size="M", color="蓝", image_filename="product.png",
            image_stored_name="server-storage-sentinel", missing_fields=[], created_at=now, updated_at=now,
        )

    def detail(self, task=None):
        return reverse("enterprise-batch-detail", args=[(task or self.batch).pk])

    def submit(self, task=None):
        return reverse("enterprise-batch-confirm", args=[(task or self.batch).pk])

    def csv(self, task=None):
        return reverse("enterprise-batch-csv", args=[(task or self.batch).pk])


class EnterpriseBatchConfirmationTests(BatchConfirmationFixtures, EmailVerifiedTestCase):
    def test_original_flow_scopes_versions_and_unlocks_csv(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertContains(client.get(reverse("enterprise-workbench-overview")), "去确认")
        detail = client.get(self.detail())
        self.assertContains(detail, "确认全部资料")
        self.assertNotContains(detail, "导出 CSV")
        self.assertEqual(client.get(self.csv()).status_code, 409)
        self.assertEqual(client.get(self.submit()).status_code, 405)
        marker = detail.context["batch_confirmation_marker"]
        self.assertEqual(client.post(self.submit(), {"marker": marker}).status_code, 403)
        form = {"marker": marker, "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        self.assertEqual(client.post(self.submit(self.other), form).url, self.detail(self.other))
        self.other.refresh_from_db()
        self.assertEqual(self.other.status, "awaiting_confirmation")
        response = client.post(self.submit(), form, follow=True)
        self.assertContains(response, "已确认全部资料")
        self.assertContains(response, "导出 CSV")
        self.assertNotContains(response, "确认全部资料</button>")
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, "confirmed")
        self.revision.refresh_from_db()
        self.assertEqual(self.revision.status, "confirmed")
        self.assertEqual(self.revision.reviewer, f"enterprise_user:{self.owner.pk}")
        self.assertEqual(ProductRevision.objects.get(product=self.legacy).version, 1)
        self.assertFalse(ProductRevision.objects.filter(product=self.foreign).exists())
        version_time = self.revision.updated_at
        batch_time = self.batch.updated_at
        self.assertContains(client.post(self.submit(), form, follow=True), "该批次已确认")
        self.batch.refresh_from_db()
        self.revision.refresh_from_db()
        self.assertEqual((self.batch.updated_at, self.revision.updated_at), (batch_time, version_time))
        self.assertEqual(ProductRevision.objects.filter(product__task=self.batch).count(), 2)
        exported = client.get(self.csv())
        self.assertEqual(exported["Content-Disposition"], 'attachment; filename="products.csv"')
        self.assertIn("no-store", exported["Cache-Control"])
        self.assertContains(exported, "THIS-001")
        self.assertContains(exported, "THIS-002")
        self.assertNotContains(exported, "OTHER-001")
        self.assertNotContains(exported, "server-storage-sentinel")

    def test_stale_product_or_revision_requires_review_again(self):
        self.client.force_login(self.owner)
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        Product.objects.filter(pk=self.existing.pk).update(name="已变化的商品")
        self.assertContains(
            self.client.post(self.submit(), {"marker": marker}, follow=True), "批次资料已更新",
        )
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        ProductRevision.objects.filter(pk=self.revision.pk).update(updated_at=timezone.now() + timedelta(seconds=10))
        self.assertContains(
            self.client.post(self.submit(), {"marker": marker}, follow=True), "批次资料已更新",
        )
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, "awaiting_confirmation")
        self.assertFalse(ProductRevision.objects.filter(product=self.legacy).exists())

    def test_missing_empty_invalid_state_and_bad_submission(self):
        self.client.force_login(self.owner)
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        Product.objects.filter(pk=self.existing.pk).update(missing_fields=["图片"])
        self.assertNotContains(self.client.get(self.detail()), "确认全部资料")
        self.assertContains(self.client.post(self.submit(), {"marker": marker}, follow=True), "仍有产品资料待补")
        self.assertContains(self.client.post(self.submit(self.empty), {"marker": marker}, follow=True), "批次中没有产品")
        Task.objects.filter(pk=self.batch.pk).update(status="draft")
        self.assertContains(self.client.post(self.submit(), {"marker": marker}, follow=True), "该批次当前不能确认")
        self.assertEqual(self.client.post(self.submit(), {"marker": "wrong"}).status_code, 400)
        self.assertEqual(self.client.post(self.submit(), {"marker": marker, "product_id": self.foreign.pk}).status_code, 400)
        self.assertEqual(self.client.post(self.submit() + "?next=//example.test", {"marker": marker}).status_code, 404)

    def test_exact_permission_verification_and_revocation(self):
        for user in (self.reader, self.registrar, self.ops):
            self.client.force_login(user)
            self.assertEqual(self.client.post(self.submit(), {"marker": "a" * 64}).status_code, 403)
            self.assertEqual(self.client.get(self.csv()).status_code, 409 if user == self.reader else 403)
        self.client.force_login(self.reader)
        self.assertContains(self.client.get(self.detail()), "THIS-001")
        self.assertNotContains(self.client.get(self.detail()), "确认全部资料")
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertIn(unverified.post(self.submit(), {"marker": "a" * 64}).status_code, (302, 403))
        self.client.force_login(self.owner)
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        self.owner.user_permissions.remove(self.grant)
        self.assertNotContains(self.client.get(self.detail()), "确认全部资料")
        self.assertEqual(self.client.post(self.submit(), {"marker": marker}).status_code, 403)
        self.assertFalse(ProductRevision.objects.filter(product=self.legacy).exists())

    def test_installer_default_owner_and_first_admin_can_confirm(self):
        owner_group = Group.objects.get(name="企业老板")
        owner_group.name = "当前定制老板组"
        owner_group.save()
        call_command("configure_enterprise_groups", verbosity=0)
        default_group = Group.objects.get(name="企业老板")
        ordinary_owner = User.objects.create_user("fresh-verified-company-owner")
        ordinary_owner.groups.add(default_group)
        self.assertFalse(ordinary_owner.is_staff)
        self.assertFalse(ordinary_owner.user_permissions.exists())
        self.client.force_login(ordinary_owner)
        overview = reverse("enterprise-workbench-overview")
        self.assertContains(self.client.get(overview), "去确认")
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        self.assertContains(self.client.post(self.submit(), {"marker": marker}, follow=True), "已确认全部资料")

        first_admin = User.objects.create_user("fresh-verified-first-admin", is_superuser=True, is_staff=True)
        self.client.force_login(first_admin)
        marker = self.client.get(self.detail(self.other)).context["batch_confirmation_marker"]
        self.assertContains(
            self.client.post(self.submit(self.other), {"marker": marker}, follow=True), "已确认全部资料",
        )

    def test_upgrade_grants_only_legacy_default_owner_permissions(self):
        migration = import_module("enterprise_portal.migrations.0012_product_batch_confirmation_permission")
        owner_group = Group.objects.get(name="企业老板")
        owner_group.permissions.set(Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=migration.LEGACY_OWNER_GRANTS,
        ))
        extra = Permission.objects.get(content_type__app_label="enterprise_portal", codename="use_server_operations")
        owner_group.permissions.add(extra)
        with connection.schema_editor(atomic=False) as editor:
            migration.extend_standard_owner_group(apps, editor)
            self.assertNotIn(self.grant, owner_group.permissions.all())
            owner_group.permissions.remove(extra)
            migration.extend_standard_owner_group(apps, editor)
            self.assertIn(self.grant, owner_group.permissions.all())
        owner_group.permissions.remove(self.grant)
        call_command("configure_enterprise_groups", verbosity=0)
        self.assertNotIn(self.grant, owner_group.permissions.all())

    def test_atomic_rollback_if_version_update_fails(self):
        self.client.force_login(self.owner)
        marker = self.client.get(self.detail()).context["batch_confirmation_marker"]
        from enterprise_portal import business
        original = business.confirm_task_record

        def fail_after_confirmation(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("synthetic version confirmation failure")

        with patch.object(business, "confirm_task_record", side_effect=fail_after_confirmation):
            with self.assertRaisesMessage(RuntimeError, "synthetic version confirmation failure"):
                self.client.post(self.submit(), {"marker": marker})
        self.batch.refresh_from_db()
        self.revision.refresh_from_db()
        self.assertEqual(self.batch.status, "awaiting_confirmation")
        self.assertNotEqual(self.revision.status, "confirmed")
        self.assertFalse(ProductRevision.objects.filter(product=self.legacy).exists())


class EnterpriseConcurrentBatchConfirmationTests(BatchConfirmationFixtures, TransactionTestCase):
    def test_two_submissions_confirm_the_batch_once(self):
        self.setUpTestData()
        clients = [EmailVerifiedClient(), EmailVerifiedClient()]
        for client in clients:
            client.force_login(self.owner)
        markers = [client.get(self.detail()).context["batch_confirmation_marker"] for client in clients]
        self.assertTrue(markers[0])
        self.assertEqual(markers[0], markers[1])
        start = Barrier(2)

        def submit(client, marker):
            try:
                start.wait(timeout=10)
                return client.post(self.submit(), {"marker": marker}, follow=True)
            finally:
                connections.close_all()

        from enterprise_portal import business
        with patch.object(business, "confirm_task_record", wraps=business.confirm_task_record) as confirm:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(submit, client, marker) for client, marker in zip(clients, markers)]
                responses = [future.result(timeout=15) for future in futures]
            self.assertEqual(confirm.call_count, 1)
        for response in responses:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(sum("已确认全部资料" in response.content.decode() for response in responses), 1)
        self.assertEqual(sum("该批次已确认" in response.content.decode() for response in responses), 1)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, "confirmed")
        self.assertEqual(ProductRevision.objects.filter(product__task=self.batch, status="confirmed").count(), 2)


class EnterpriseBatchProductDetailTests(BatchConfirmationFixtures, EmailVerifiedTestCase):
    fields = {"sku": "THIS-001", "name": "合成新版商品", "category": "新版分类", "material": "新版材质",
              "size": "L", "color": "红"}

    def setUp(self):
        super().setUp()
        self.edit_grant = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="edit_batch_product_facts",
        )
        self.owner.user_permissions.add(self.edit_grant)
        self.client.force_login(self.owner)

    def product_url(self, action, *, task=None, product=None):
        return reverse(f"enterprise-batch-product-{action}", args=[
            (task or self.batch).pk, (product or self.existing).pk,
        ])

    def edit_marker(self, client=None):
        return next(
            row["edit_marker"]
            for row in (client or self.client).get(self.detail()).context["products"]
            if row["id"] == self.existing.pk
        )

    def save(self, *, marker=None, **changes):
        return self.client.post(self.product_url("edit"), {
            **self.fields, **changes, "marker": marker or self.edit_marker(),
        }, follow=True)

    def attach(self, name, content, directory, *, task=None):
        task = task or self.batch
        stored = f"{task.pk}-{name}"
        (directory / stored).write_bytes(content)
        return TaskFile.objects.create(
            task=task, kind="image", original_name=name, stored_name=stored, created_at=timezone.now(),
        )

    def test_edits_all_six_fields_reopens_confirmed_batch_and_versions(self):
        image = BytesIO()
        Image.new("RGB", (1, 1), color="red").save(image, "PNG")
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=Path(directory)):
            original = self.attach("THIS-001.png", image.getvalue(), Path(directory))
            changed = self.attach("SKU-NEW.png", image.getvalue(), Path(directory))
            Product.objects.filter(pk=self.existing.pk).update(
                image_filename=original.original_name, image_stored_name=original.stored_name,
            )
            review = self.client.get(self.detail()).context["batch_confirmation_marker"]
            self.assertEqual(self.client.post(self.submit(), {"marker": review}).status_code, 302)
            self.batch.refresh_from_db()
            self.assertEqual(self.batch.status, "confirmed")
            self.assertContains(self.client.get(self.detail()), "导出 CSV")
            response = self.save(sku="SKU-NEW")
            self.assertContains(response, "商品资料已保存")
            self.assertNotContains(response, "导出 CSV")
            self.assertContains(response, "确认全部资料")
            self.assertContains(response, 'data-testid="batch-product-photo"')
            self.batch.refresh_from_db()
            self.existing.refresh_from_db()
            self.assertEqual(self.batch.status, "awaiting_confirmation")
            expected = {**self.fields, "sku": "SKU-NEW"}
            self.assertEqual({key: getattr(self.existing, key) for key in expected}, expected)
            self.assertEqual(self.existing.image_stored_name, changed.stored_name)
            self.assertEqual(self.existing.missing_fields, [])
            revision = ProductRevision.objects.filter(product=self.existing).latest("version")
            self.assertEqual(revision.version, 2)
            self.assertEqual(revision.status, "needs_review")
            self.assertEqual(revision.source_refs["actor"], f"enterprise_user:{self.owner.pk}")
            self.assertEqual(revision.source_refs["image"]["task_file_id"], changed.pk)
            self.assertEqual(self.client.get(self.csv()).status_code, 409)
            self.assertContains(
                self.client.post(self.submit(), {"marker": review}, follow=True), "批次资料已更新",
            )

    def test_blank_material_saves_draft_and_absent_sku_photo_is_a_missing_item(self):
        response = self.save(sku="NO-IMAGE", material="")
        self.assertContains(response, "商品资料已保存")
        self.assertNotContains(response, "确认全部资料")
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.material, "")
        self.assertEqual(self.existing.image_stored_name, "")
        self.assertEqual(self.existing.missing_fields, ["材质", "图片"])

    def test_edit_validates_csrf_permissions_required_fields_and_product_scope(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        marker = self.edit_marker(client)
        payload = {**self.fields, "marker": marker}
        self.assertEqual(client.post(self.product_url("edit"), payload).status_code, 403)
        self.assertEqual(self.client.get(self.product_url("edit")).status_code, 405)
        self.assertEqual(self.client.post(self.product_url("edit", task=self.other), payload).status_code, 404)
        self.assertEqual(self.client.post(self.product_url("edit"), {**payload, "image_filename": "new.png"}).status_code, 400)
        self.assertContains(self.save(marker=marker, name=" "), "请填写货号")
        self.assertContains(self.save(marker=marker, category="x" * 121), "请填写货号")
        for user in (self.reader, self.registrar, self.ops):
            user.user_permissions.remove(self.edit_grant)
            if user != self.reader:
                user.user_permissions.add(self.edit_grant)
            self.client.force_login(user)
            self.assertEqual(self.client.post(self.product_url("edit"), payload).status_code, 403)
        self.client.force_login(self.owner)
        self.owner.user_permissions.remove(self.edit_grant)
        self.assertNotContains(self.client.get(self.detail()), "保存修改")
        self.assertEqual(self.client.post(self.product_url("edit"), payload).status_code, 403)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.name, "合成商品")

    def test_revision_and_batch_markers_reject_stale_form(self):
        first = self.edit_marker()
        ProductRevision.objects.filter(pk=self.revision.pk).update(updated_at=timezone.now() + timedelta(seconds=1))
        self.assertContains(self.save(marker=first), "批次或商品资料已更新")
        marker = self.edit_marker()
        self.assertContains(self.save(marker=marker), "商品资料已保存")
        self.assertContains(self.save(marker=marker, color="紫"), "批次或商品资料已更新")
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.color, "红")

    def test_preview_requires_exact_current_same_batch_attachment_and_safe_bytes(self):
        image = BytesIO()
        Image.new("RGB", (1, 1), color="red").save(image, "PNG")
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=Path(directory)):
            directory = Path(directory)
            attachment = self.attach("bound.png", image.getvalue(), directory)
            Product.objects.filter(pk=self.existing.pk).update(
                image_filename=attachment.original_name, image_stored_name=attachment.stored_name,
            )
            url = self.product_url("photo")
            detail = self.client.get(self.detail())
            self.assertContains(detail, f'src="{url}"')
            self.assertNotContains(detail, attachment.stored_name)
            self.client.force_login(self.reader)
            preview = self.client.get(url)
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.content, image.getvalue())
            self.assertEqual(preview["Content-Type"], "image/png")
            self.assertIn("sandbox", preview["Content-Security-Policy"])
            self.assertIn("no-store", preview["Cache-Control"])
            self.assertEqual(self.client.get(self.product_url("photo", task=self.other)).status_code, 404)
            for user in (self.registrar, self.ops):
                self.client.force_login(user)
                self.assertEqual(self.client.get(url).status_code, 403)
            unverified = Client()
            unverified.force_login(self.owner)
            self.assertIn(unverified.get(url).status_code, (302, 403))
            self.client.force_login(self.owner)
            (directory / attachment.stored_name).write_bytes(b"<html>not an image</html>")
            self.assertEqual(self.client.get(url).status_code, 404)
            (directory / attachment.stored_name).unlink()
            self.assertNotContains(self.client.get(self.detail()), f'src="{url}"')
            foreign = self.attach("outside.png", image.getvalue(), directory, task=self.other)
            Product.objects.filter(pk=self.existing.pk).update(
                image_filename=foreign.original_name, image_stored_name=foreign.stored_name,
            )
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertNotContains(self.client.get(self.detail()), f'src="{url}"')

    def test_standard_full_owner_receives_edit_permission_without_direct_grants(self):
        existing = Group.objects.get(name="企业老板")
        existing.name = "合成定制老板组"
        existing.save()
        call_command("configure_enterprise_groups", verbosity=0)
        owner = User.objects.create_user("standard-editable-owner")
        owner.groups.add(Group.objects.get(name="企业老板"))
        self.client.force_login(owner)
        self.assertContains(self.client.get(self.detail()), "保存修改")
        self.assertContains(self.save(), "商品资料已保存")
