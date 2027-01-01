import base64
import hashlib
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from pathlib import Path
import tempfile
import uuid

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from PIL import Image

from enterprise_portal import trade_practice
from .delivery_fixtures import copy_order_steps
from enterprise_portal.email_login import VERIFIED, fingerprint
from enterprise_portal.models import TradeOrder, WebsiteNotice
from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal.tests.test_workflow_delivery_review import prepare_delivery_review
from enterprise_portal.trade_logic import state
from workbench.delivery.storage import DELIVERY_FILES
from workbench.models import Artifact, ArtifactVersion, EventLog, OwnerSku, Task, WorkflowTask


class DeliveryVersionPortalTests(TestCase):
    def setUp(self):
        WebsiteNotice.objects.get_or_create(pk=1)
        self.artifact_root = Path(tempfile.mkdtemp(prefix="portal-delivery-test-"))
        self.settings_override = override_settings(TRADELOOM_ARTIFACT_ROOT=self.artifact_root)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

        business = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="view_business_data"
        )
        records = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry"
        )
        owner_group, _ = Group.objects.get_or_create(name="企业老板")
        owner_group.permissions.add(business, records)
        self.owner = self.make_user("delivery-owner", groups=[owner_group])
        self.workflow = self.make_workflow()

    def tearDown(self):
        for path in self.artifact_root.iterdir():
            if path.is_dir():
                import shutil
                shutil.rmtree(path)
            else:
                path.unlink()
        self.artifact_root.rmdir()

    def make_user(self, username, permissions=(), groups=()):
        user = User.objects.create_user(
            username=username, password="test-password", email=f"{username}@example.test"
        )
        if permissions:
            user.user_permissions.add(*permissions)
        if groups:
            user.groups.add(*groups)
        return user

    def log_in_verified(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[VERIFIED] = fingerprint(user)
        session.save()

    def make_workflow(self):
        now = timezone.now()
        batch = Task.objects.create(
            title="合成交付批次",
            mode="test",
            status="completed",
            created_at=now,
            updated_at=now,
        )
        return WorkflowTask.objects.create(
            id=uuid.uuid4().hex,
            batch=batch,
            user_goal="仅用于隔离门户测试",
            task_type="delivery_test",
            status="completed",
        )

    def make_version(self, artifact_type, content, file_path=None):
        artifact = Artifact.objects.create(
            task=self.workflow,
            artifact_type=artifact_type,
            storage_key=f"synthetic-{uuid.uuid4().hex}",
            current_version=1,
            status="approved",
        )
        if file_path is None:
            step_id = uuid.uuid4().hex
            filename = DELIVERY_FILES[artifact_type]
            relative = f"{self.workflow.id}/{step_id}/{filename}"
            path = self.artifact_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            file_path = relative
        return ArtifactVersion.objects.create(
            artifact=artifact,
            version=1,
            file_path=file_path,
            sha256=hashlib.sha256(content).hexdigest(),
            status="approved",
        )

    def test_owner_can_open_home_list_safe_preview_and_download(self):
        content = b"<html><script>document.title='should-not-run'</script><p>synthetic catalog</p></html>"
        version = self.make_version("catalog_html", content)
        json_version = self.make_version("quality_report_json", b'{"synthetic":true}')
        self.log_in_verified(self.owner)

        home = self.client.get("/enterprise/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'href="/enterprise/deliveries/"')

        reference = self.client.get("/enterprise/workbench/panes/run-reference/")
        self.assertContains(reference, "来源资料")
        self.assertContains(reference, "交付核验")
        self.assertContains(reference, "合成交付批次")
        self.assertContains(reference, f"/enterprise/deliveries/{self.workflow.id}/{version.id}/preview")
        self.assertContains(reference, f"/enterprise/deliveries/{self.workflow.id}/{json_version.id}/download")

        listing = self.client.get("/enterprise/deliveries/")
        self.assertEqual(listing.status_code, 200)
        self.assertIn("no-store", listing["Cache-Control"])
        self.assertContains(listing, "合成交付批次")
        self.assertContains(listing, "商品目录 HTML")
        self.assertContains(listing, "安全预览")
        self.assertContains(listing, "quality_report.json")
        self.assertNotContains(listing, 'href="/enterprise/deliveries/%s/%s/preview"' % (self.workflow.id, json_version.id))
        self.assertNotContains(listing, str(self.artifact_root))

        preview = self.client.get(
            f"/enterprise/deliveries/{self.workflow.id}/{version.id}/preview"
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("sandbox", preview["Content-Security-Policy"])
        self.assertEqual(preview["X-Frame-Options"], "DENY")
        self.assertEqual(preview["X-Content-Type-Options"], "nosniff")
        self.assertIn(b"synthetic catalog", preview.content)

        download = self.client.get(
            f"/enterprise/deliveries/{self.workflow.id}/{version.id}/download"
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download["Content-Disposition"])
        self.assertEqual(b"".join(download.streaming_content), content)

        unsupported_preview = self.client.get(
            f"/enterprise/deliveries/{self.workflow.id}/{json_version.id}/preview"
        )
        self.assertEqual(unsupported_preview.status_code, 409)

    def test_standalone_catalog_disambiguates_same_title_versions_on_reopen(self):
        first = self.make_version("catalog_html", b"<p>A</p>")
        self.workflow = self.make_workflow()
        second = self.make_version("catalog_html", b"<p>B</p>")
        ArtifactVersion.objects.filter(pk=first.pk).update(
            created_at=second.created_at,
            source_product_versions=[{
                "product_id": "product-A", "revision_id": "rev-A", "version": 3,
                "snapshot": {"internal": "not-for-display"},
            }],
        )
        self.log_in_verified(self.owner)
        url = reverse("enterprise-delivery-versions")
        self.assertEqual(self.client.get(url).status_code, 200)
        for version, content in ((first, b"<p>A</p>"), (second, b"<p>B</p>")):
            workflow = version.artifact.task_id
            detail = reverse("enterprise-workflow-detail", args=[workflow])
            self.assertEqual(self.client.get(detail).status_code, 200)
            listing = self.client.get(url)
            self.assertNotContains(listing, "not-for-display")
            cards = listing.content.decode().split('<li class="delivery-version-card">')[1:]
            matches = [part.split("</li>", 1)[0] for part in cards if f">{version.pk}<" in part]
            self.assertEqual(len(matches), 1, "Missing unique visible delivery version number")
            card = matches[0]
            self.assertIn(version.sha256, card)
            self.assertIn(f'href="{detail}"', card)
            self.assertEqual("product-A/rev-A v3" in card, version == first)
            for action, label in (("preview", "安全预览已批准版本"), ("download", "下载已批准版本")):
                route = reverse(f"enterprise-delivery-{action}", args=[workflow, version.pk])
                self.assertIn(f'href="{route}"', card)
                self.assertIn(label, card)
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                payload = b"".join(response.streaming_content) if response.streaming else response.content
                self.assertEqual(payload, content)

        operations, _ = Group.objects.get_or_create(name="服务运维员")
        self.owner.groups.add(operations)
        detail = reverse("enterprise-workflow-detail", args=[first.artifact.task_id])
        download = reverse("enterprise-delivery-download", args=[first.artifact.task_id, first.pk])
        limited = self.client.get(url)
        self.assertNotContains(limited, f'href="{detail}"')
        self.assertContains(limited, f'href="{download}"')
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.owner.groups.clear()
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(download).status_code, 403)

    def test_completed_workflow_reopens_exact_approved_catalog_for_recipient(self):
        media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=Path(media)))
        workflow, step = prepare_delivery_review("接力后重开的交付目录")
        detail = reverse("enterprise-workflow-detail", args=[workflow])
        review = reverse("enterprise-review-workflow-delivery", args=[workflow, step])
        complete = reverse("enterprise-complete-workflow-delivery", args=[workflow])
        listing = reverse("enterprise-delivery-versions")
        receive = reverse("enterprise-workflow-handoff-receive")
        self.log_in_verified(self.owner)
        recipient = EmailVerifiedClient()
        recipient.force_login(self.owner)
        peer = self.make_user("peer-owner", groups=self.owner.groups.all())
        other = EmailVerifiedClient()
        other.force_login(peer)
        private = OwnerSku.objects.create(owner=peer, sku="PEER-ONLY-247")
        products = reverse("enterprise-workbench-products")
        self.assertContains(other.get(products), private.sku)

        # The sender hands off a pending review, then approves and completes it before receipt.
        self.assertContains(self.client.get(detail), review)
        start = reverse("enterprise-workflow-handoff-start", args=[workflow])
        handoff = {"code": self.client.post(start).context["code"]}
        self.assertEqual(self.client.post(review, {"decision": "approve"}).status_code, 303)
        self.assertContains(self.client.get(detail), complete)
        events = EventLog.objects.filter(task_id=workflow)
        reviewed = events.get(event_type="delivery_bundle_reviewed").payload_summary["refs"]
        versions = list(ArtifactVersion.objects.filter(artifact__task_id=workflow, status="approved"))
        self.assertEqual(len(versions), 5)
        self.assertCountEqual(reviewed["artifact_version_ids"], [v.pk for v in versions])
        before = self.client.get(listing)
        self.assertEqual(self.client.post(complete).status_code, 303)
        completed = events.get(event_type="workflow_delivery_completed").payload_summary["refs"]
        self.assertCountEqual(completed["artifact_version_ids"], reviewed["artifact_version_ids"])
        history = list(events.order_by("pk").values_list("pk", "payload_summary"))

        self.assertEqual(other.post(receive, handoff).status_code, 400)
        received = recipient.post(receive, handoff, follow=True)
        self.assertRedirects(received, detail)
        self.assertEqual(recipient.post(receive, handoff).status_code, 400)
        self.assertNotContains(recipient.get(products), private.sku)
        for page in (received, recipient.get(detail)):
            self.assertContains(page, "已批准")
            self.assertContains(page, "工作流已完成")
            self.assertNotContains(page, review)
            self.assertNotContains(page, complete)
            self.assertNotContains(page, 'class="workflow-delivery-decisions"')
            self.assertNotContains(page, private.sku)

        reopened = recipient.get(listing)
        self.assertNotContains(reopened, private.sku)
        catalog, = (v for v in versions if v.artifact.artifact_type == "catalog_html")
        preview = reverse("enterprise-delivery-preview", args=[workflow, catalog.pk])
        download = reverse("enterprise-delivery-download", args=[workflow, catalog.pk])
        for version in versions:
            url = reverse("enterprise-delivery-download", args=[workflow, version.pk])
            self.assertContains(before, f'href="{url}"', count=1)
            approved_link = f'href="{url}">下载已批准版本</a>'
            self.assertEqual(reopened.content.decode().count(approved_link), 1,
                             "Missing approved download for a reviewed version")
            self.assertContains(reopened, f">{version.pk}<", count=1)
            self.assertContains(reopened, version.sha256)
            response = recipient.get(url)
            self.assertEqual(response.status_code, 200)
            content = b"".join(response.streaming_content)
            self.assertEqual(hashlib.sha256(content).hexdigest(), version.sha256)
            self.assertNotIn(private.sku.encode(), content)
            if version == catalog:
                self.assertContains(reopened, f'href="{preview}"')
                self.assertEqual(recipient.get(preview).content, content)

        self.assertContains(reopened, f'href="{detail}"', count=5)
        recipient.logout()
        recipient.force_login(self.make_user("no-delivery-access"))
        for route in (listing, detail, preview, download):
            self.assertEqual(recipient.get(route).status_code, 403)
        self.assertEqual(list(events.order_by("pk").values_list("pk", "payload_summary")), history)
        state = WorkflowTask.objects.get(pk=workflow)
        self.assertEqual((state.status, state.current_step), ("completed", "completed"))

    def test_approved_document_read_does_not_release_unpaid_order(self):
        # Start with a real bill-of-lading copy and an outstanding final payment.
        demo = trade_practice._Example()
        with patch.object(trade_practice, "_Example", return_value=demo):
            trade_practice.calculation({"qty": "120", "vendor": "2", "margin": "20"}, stage="copy")
        order = TradeOrder.objects.create(owner=self.owner, number="DOC-1", customer="模拟",
                                          currency="CNY", due=demo.due)
        copy_order_steps(order, demo.steps.all(), self.owner)
        self.assertEqual(order.steps.get(kind="report").details["plan"], str(order.steps.get(kind="plan").pk))
        self.assertTrue(state(order)["copy_record"])
        self.assertGreater(state(order)["balance"], 0)
        self.assertFalse(state(order)["can_release"])
        self.assertFalse(state(order)["released"])
        before = list(order.steps.values_list("pk", "kind", "details"))
        version = self.make_version("catalog_html", b"<p>catalog</p>")
        self.log_in_verified(self.owner)
        listing = reverse("enterprise-delivery-versions")
        page = self.client.get(listing)
        self.assertContains(page, "下载已批准版本")
        for action in ("preview", "download"):
            route = reverse(f"enterprise-delivery-{action}", args=[self.workflow.pk, version.pk])
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200)
            data = b"".join(response.streaming_content) if response.streaming else response.content
            self.assertEqual(hashlib.sha256(data).hexdigest(), version.sha256)
        release = reverse("enterprise-trade-shipping") + f"?order={order.pk}&tab=release"
        denied = self.client.post(release, {"revision": order.revision, "channel": "电放",
                                            "proof": "模拟", "confirm": "on"})
        self.assertContains(denied, "放单")
        self.assertFalse(state(order)["released"])
        self.assertEqual(list(order.steps.values_list("pk", "kind", "details")), before)
        self.assertFalse(EventLog.objects.filter(task=self.workflow).exists())
        for response in (page, self.client.get(listing)):
            self.assertTrue("仅表示本版本通过内部审核" in response.content.decode(),
                            "No explicit handoff boundary")
            self.assertContains(response, "预览和下载不会登记对外交接、客户签收、收款、派单或放单")
            self.assertNotContains(response, release)

    def test_standalone_provenance_follows_workflow_access_on_refresh(self):
        version = self.make_version("catalog_html", b"<p>approved</p>")
        ArtifactVersion.objects.filter(pk=version.pk).update(
            source_product_versions=[{"product_id": "P01", "revision_id": "private-rev", "version": 7}]
        )
        self.log_in_verified(self.owner)
        url = reverse("enterprise-delivery-versions")
        file_url = reverse("enterprise-delivery-download", args=[self.workflow.pk, version.pk])
        detail = reverse("enterprise-workflow-detail", args=[self.workflow.pk])
        self.assertContains(self.client.get(url), "P01/private-rev v7")
        ops, _ = Group.objects.get_or_create(name="服务运维员")
        self.owner.groups.add(ops)
        limited = self.client.get(url)
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.assertContains(limited, f'href="{file_url}"')
        self.assertContains(limited, f">{version.pk}<")
        self.assertEqual(b"".join(self.client.get(file_url).streaming_content), b"<p>approved</p>")
        self.assertFalse("private-rev" in limited.content.decode(), "Restricted provenance remained visible")
        for text in ("工作流编号", "来源版本", "P01", f'href="{detail}"'):
            self.assertNotContains(limited, text)
        self.owner.groups.remove(ops)
        self.assertContains(self.client.get(url), "P01/private-rev v7")

    def test_standalone_omits_unstructured_source_and_status_metadata(self):
        version = self.make_version("catalog_html", b"<p>legacy</p>")
        ArtifactVersion.objects.filter(pk=version.pk).update(
            status="private-debug-state",
            source_product_versions=[
                {"product_id": "normal", "revision_id": "r1", "version": 1, "snapshot": "secret-extra"},
                {"product_id": {"note": "secret-dict"}, "revision_id": "r2", "version": 2},
                {"product_id": "hidden", "revision_id": "secret-list", "version": ["secret-value"]},
                {"product_id": "hidden", "revision_id": "secret-bool", "version": True},
            ],
        )
        self.log_in_verified(self.owner)
        url = reverse("enterprise-delivery-versions")
        page = self.client.get(url)
        self.assertContains(page, "normal/r1 v1")
        self.assertFalse("secret-" in page.content.decode(), "Malformed metadata was rendered")
        self.assertNotContains(page, "private-debug-state")
        self.assertContains(page, "未知状态")
        self.assertNotContains(page, "下载已批准版本")
        ArtifactVersion.objects.filter(pk=version.pk).update(source_product_versions=42)
        self.assertContains(self.client.get(url), f">{version.pk}<")

    def test_standalone_denied_return_is_fixed_and_does_not_load_versions(self):
        version = self.make_version("catalog_html", b"<p>private</p>")
        self.log_in_verified(self.owner)
        url = reverse("enterprise-delivery-versions")
        self.assertContains(self.client.get(url), version.sha256)
        factory, _ = Group.objects.get_or_create(name="工厂登记员")
        self.owner.groups.add(factory)
        with patch("enterprise_portal.delivery_versions._registered_versions") as registered:
            denied = self.client.get(url, {"versions_page": "2", "next": "//invalid.test/private"})
            registered.assert_not_called()
        self.assertEqual(denied.status_code, 403)
        self.assertIn("no-store", denied["Cache-Control"])
        home = reverse("enterprise-home")
        self.assertTrue(f'href="{home}"' in denied.content.decode(), "Missing fixed return")
        self.assertTemplateUsed(denied, "enterprise_portal/portal_access_denied.html")
        self.assertContains(denied, "<a ", count=1, status_code=403)
        self.assertEqual(self.client.get(home).status_code, 200)
        for text in (version.pk, version.sha256, self.workflow.pk, self.workflow.batch.title,
                     "invalid.test", "versions_page", "<form"):
            self.assertNotContains(denied, text, status_code=403)
        for pane in ("enterprise-workbench-files", "enterprise-workbench-deliverables"):
            response = self.client.get(reverse(pane))
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.content.decode(), "无权读取交付版本。")
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_embedded_files_use_original_browser_and_owner_scoped_urls(self):
        path = "/enterprise/workbench/panes/files/"
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(path).status_code, 302)

        version = self.make_version("catalog_html", b"<p>Synthetic version</p>")
        json_version = self.make_version("quality_report_json", b'{"synthetic":true}')
        missing = self.make_version("catalog_markdown", b"missing", file_path="missing.md")
        self.log_in_verified(self.owner)
        listing = self.client.get(path)

        self.assertTemplateUsed(listing, "workbench/file_browser.html")
        self.assertContains(listing, 'data-browser-mode="deliverables" data-enterprise-files')
        self.assertContains(listing, 'data-file-external-preview target="_blank" rel="noopener"')
        self.assertNotContains(listing, "<iframe")
        self.assertNotContains(listing, "data-intake")
        self.assertNotContains(listing, "data-deliverables-section")
        self.assertNotContains(listing, str(self.artifact_root))
        self.assertNotContains(listing, missing.id)
        self.assertEqual(listing["X-Frame-Options"], "DENY")
        self.assertIn("no-store", listing["Cache-Control"])
        entries = {row["id"]: row for row in listing.context["file_browser_rows"]}
        base = f"/enterprise/deliveries/{self.workflow.id}/{version.id}"
        self.assertEqual(entries[version.id]["preview_url"], f"{base}/preview")
        self.assertEqual(entries[version.id]["download_url"], f"{base}/download")
        self.assertIsNone(entries[json_version.id]["preview_url"])
        self.assertEqual(self.client.get(path, {"file": "missing.md"}).status_code, 400)
        self.assertEqual(self.client.post(path).status_code, 405)

    def test_deliverables_main_uses_original_versions_section(self):
        path = reverse("enterprise-workbench-deliverables")
        self.assertEqual(self.client.get(path).status_code, 302)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(path).status_code, 302)

        content = b"<p>Synthetic delivery</p>"
        version = self.make_version("catalog_html", content)
        self.log_in_verified(self.owner)
        overview = self.client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, f'href="{path}">检查交付版本</a>')
        files = reverse("enterprise-workbench-files")
        self.assertNotContains(overview, f'href="{files}">检查交付版本</a>')
        listing = self.client.get(path)
        self.assertTemplateUsed(listing, "workbench/deliverable_versions.html")
        self.assertTemplateNotUsed(listing, "workbench/file_browser.html")
        self.assertContains(listing, "data-deliverables-section")
        self.assertContains(listing, "1 个交付物 · 1 个版本记录")
        self.assertContains(listing, "合成交付批次")
        self.assertContains(listing, "已批准")
        self.assertContains(listing, version.sha256)
        self.assertNotContains(listing, "data-file-list-pane")
        self.assertNotContains(listing, "data-intake")
        self.assertEqual(listing["X-Frame-Options"], "DENY")
        self.assertIn("no-store", listing["Cache-Control"])
        base = f"/enterprise/deliveries/{self.workflow.id}/{version.id}"
        self.assertContains(listing, f'href="{base}/preview" rel="noopener" target="_blank"')
        self.assertContains(listing, f'href="{base}/download"')
        preview = self.client.get(f"{base}/preview")
        self.assertContains(preview, content.decode())
        self.assertIn("sandbox; default-src 'none'", preview["Content-Security-Policy"])
        self.assertEqual(b"".join(self.client.get(f"{base}/download").streaming_content), content)

    def test_older_deliveries_remain_available_if_recent_files_are_missing(self):
        self.log_in_verified(self.owner)
        old = self.make_version("catalog_html", b"<p>Old catalog</p>")
        missing = self.make_version("catalog_markdown", b"", file_path="missing.md")
        # Consecutive inserts may share a clock tick on Windows.
        ArtifactVersion.objects.filter(pk=old.pk).update(created_at=missing.created_at - timedelta(days=1))
        paths = ("enterprise-delivery-versions", "enterprise-workbench-files", "enterprise-workbench-deliverables")
        with patch("enterprise_portal.delivery_versions._LIST_LIMIT", 1):
            for route in paths:
                url = reverse(route)
                first = self.client.get(url)
                self.assertContains(first, "本页有 1 份文件暂时无法读取")
                self.assertContains(first, 'href="?versions_page=2"')
                self.assertNotContains(first, missing.id)
                self.assertNotContains(first, old.id)
                last = self.client.get(url, {"versions_page": "2"})
                self.assertContains(last, old.id)
                self.assertContains(last, 'href="?versions_page=1"')
                self.assertEqual(self.client.get(url, {"versions_page": ["1", "2"]}).status_code, 400)
                self.assertEqual(self.client.get(url, {"path": "other"}).status_code, 400)

    def test_same_timestamp_has_a_stable_page_boundary_in_each_listing(self):
        self.log_in_verified(self.owner)
        versions = [self.make_version("catalog_html", b"<p>Catalog</p>") for _ in range(2)]
        ArtifactVersion.objects.filter(pk__in=[v.pk for v in versions]).update(created_at=timezone.now())
        a, b = sorted(v.pk for v in versions)
        with patch("enterprise_portal.delivery_versions._LIST_LIMIT", 1):
            for route in ("enterprise-delivery-versions", "enterprise-workbench-files", "enterprise-workbench-deliverables"):
                with self.subTest(route=route):
                    url = reverse(route)
                    first = self.client.get(url)
                    last = self.client.get(url, {"versions_page": "2"})
                    self.assertContains(first, a)
                    self.assertNotContains(first, b)
                    self.assertContains(last, b)
                    self.assertNotContains(last, a)

    def test_deliverables_main_preserves_empty_state_for_missing_files(self):
        missing = self.make_version("catalog_markdown", b"missing", file_path="missing.md")
        self.log_in_verified(self.owner)
        listing = self.client.get("/enterprise/workbench/panes/deliverables/")

        self.assertContains(listing, "data-deliverables-section")
        self.assertContains(listing, "0 个交付物 · 0 个版本记录")
        self.assertContains(listing, "本页已登记的文件暂时不可用")
        self.assertNotContains(listing, "尚未生成交付物")
        self.assertNotContains(listing, 'data-testid="artifacts-table"')
        self.assertNotContains(listing, missing.id)

    def test_delivery_links_follow_workflow_access_in_the_same_session(self):
        version = self.make_version("catalog_html", b"<p>synthetic</p>")
        pane = reverse("enterprise-workbench-deliverables")
        detail = reverse("enterprise-workflow-detail", args=[self.workflow.pk])
        download = reverse("enterprise-delivery-download", args=[self.workflow.pk, version.pk])
        self.log_in_verified(self.owner)
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertContains(self.client.get(pane), f'href="{detail}"')

        operations, _ = Group.objects.get_or_create(name="服务运维员")
        self.owner.groups.add(operations)
        self.assertEqual(self.client.get(detail).status_code, 403)
        listing = self.client.get(pane)
        self.assertContains(listing, self.workflow.batch.title)
        self.assertContains(listing, f'href="{download}"')
        self.assertEqual(b"".join(self.client.get(download).streaming_content), b"<p>synthetic</p>")
        self.assertFalse(f'href="{detail}"' in listing.content.decode(), "Delivery pane still links to HTTP 403")
        self.assertNotContains(listing, "/workflow-tasks/")

        self.owner.groups.remove(operations)
        self.assertContains(self.client.get(pane), f'href="{detail}"')
        self.owner.groups.clear()
        self.assertEqual(self.client.get(pane).status_code, 403)
        self.assertEqual(self.client.get(download).status_code, 403)

    def test_factory_member_and_permission_revocation_are_denied(self):
        business = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="view_business_data"
        )
        records = Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry"
        )
        factory, _ = Group.objects.get_or_create(name="工厂登记员")
        factory.permissions.add(business, records)
        worker = self.make_user("delivery-factory", groups=[factory])
        self.log_in_verified(worker)
        self.assertEqual(self.client.get("/enterprise/workbench/panes/files/").status_code, 403)
        self.assertEqual(self.client.get("/enterprise/workbench/panes/deliverables/").status_code, 403)

        home = self.client.get("/enterprise/")
        self.assertNotContains(home, 'href="/enterprise/deliveries/"')
        overview = self.client.get(reverse("enterprise-workbench-overview"))
        self.assertNotContains(overview, "检查交付版本")
        self.assertEqual(self.client.get("/enterprise/deliveries/").status_code, 403)
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{self.workflow.id}/{'f' * 32}/preview"
            ).status_code,
            403,
        )

        self.log_in_verified(self.owner)
        self.owner.groups.clear()
        self.assertEqual(self.client.get("/enterprise/deliveries/").status_code, 403)
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{self.workflow.id}/{'e' * 32}/download"
            ).status_code,
            403,
        )

    def test_unverified_session_mismatched_ids_and_path_traversal_are_rejected(self):
        version = self.make_version("catalog_markdown", b"# synthetic")
        self.client.force_login(self.owner)
        response = self.client.get("/enterprise/deliveries/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

        self.log_in_verified(self.owner)
        other_workflow = uuid.uuid4().hex
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{other_workflow}/{version.id}/preview"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{self.workflow.id}/not-a-version/download"
            ).status_code,
            404,
        )

        outside = self.artifact_root.parent / "outside-delivery-test.txt"
        outside.write_bytes(b"outside")
        malicious = self.make_version("catalog_markdown", b"outside", "../outside-delivery-test.txt")
        listing = self.client.get("/enterprise/deliveries/")
        self.assertNotContains(listing, malicious.id)
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{self.workflow.id}/{malicious.id}/preview"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                f"/enterprise/deliveries/{self.workflow.id}/{malicious.id}/download"
            ).status_code,
            404,
        )
        outside.unlink()

    def test_markdown_preview_has_safe_reading_and_original_source(self):
        image = BytesIO()
        Image.new("RGB", (1, 1)).save(image, "PNG")
        image_data = base64.b64encode(image.getvalue()).decode("ascii")
        content = (
            "# Product Catalog\n\n"
            "| SKU | Size |\n| --- | --- |\n| 123 | Small |\n\n"
            "<script>alert('unsafe')</script>\n\n"
            "[External](https://example.test/link) ![Remote](https://example.test/image.png)\n\n"
            "![Invalid](data:image/png;base64,abcd)\n\n"
            f"![Product](data:image/png;base64,{image_data})\n"
        ).encode("utf-8")
        version = self.make_version("catalog_markdown", content)
        self.log_in_verified(self.owner)
        route = f"/enterprise/deliveries/{self.workflow.id}/{version.id}"

        preview = self.client.get(f"{route}/preview")
        self.assertEqual(preview["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(preview["Content-Disposition"], 'inline; filename="catalog.md"')
        self.assertEqual(preview["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertEqual(
            preview["Content-Security-Policy"],
            "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'",
        )
        self.assertContains(preview, '<details name="markdown-view" open>')
        self.assertContains(preview, '<details name="markdown-view">')
        self.assertContains(preview, "<summary>阅读</summary>", html=True)
        self.assertContains(preview, "<summary>源码</summary>", html=True)
        self.assertContains(preview, "<h1>Product Catalog</h1>", html=True)
        self.assertContains(preview, "<th>SKU</th>", html=True)
        self.assertContains(preview, "<td>Small</td>", html=True)
        self.assertContains(preview, f"<pre><code>{escape(content.decode('utf-8'))}</code></pre>")
        self.assertContains(preview, f'<img src="data:image/png;base64,{image_data}" alt="Product">', html=True)
        self.assertNotContains(preview, "<script")
        self.assertNotContains(preview, 'href="https://')
        self.assertNotContains(preview, 'src="https://')
        self.assertNotContains(preview, 'src="data:image/png;base64,abcd"')

        download = self.client.get(f"{route}/download")
        self.assertEqual(download["Content-Disposition"], 'attachment; filename="catalog.md"')
        self.assertEqual(b"".join(download.streaming_content), content)

    def test_preview_and_download_return_only_the_bytes_read_for_verification(self):
        content = b"<p>Approved sample</p>"
        version = self.make_version("catalog_html", content)
        path = self.artifact_root / version.file_path
        original = Path.read_bytes
        self.log_in_verified(self.owner)
        for action in ("preview", "download"):
            path.write_bytes(content)
            reads = []

            def read_then_update(file):
                value = original(file)
                if file == path:
                    reads.append(file)
                    file.write_bytes(b"replacement")
                return value

            url = f"/enterprise/deliveries/{self.workflow.id}/{version.id}/{action}"
            with patch.object(Path, "read_bytes", read_then_update):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                actual = b"".join(response.streaming_content) if response.streaming else response.content
            self.assertEqual(actual, content)
            self.assertEqual(reads, [path])
            self.assertEqual(self.client.get(url).status_code, 409)

    def test_corrupt_hash_is_rejected_when_content_is_read(self):
        version = self.make_version("catalog_markdown", b"# original")
        self.log_in_verified(self.owner)
        path = self.artifact_root / version.file_path
        path.write_bytes(b"# changed")

        listing = self.client.get("/enterprise/deliveries/")
        # The index is metadata-only; it reports a registered row without
        # claiming its bytes are intact. Content reads revalidate the digest.
        self.assertContains(listing, version.id)
        preview = self.client.get(
            f"/enterprise/deliveries/{self.workflow.id}/{version.id}/preview"
        )
        self.assertEqual(preview.status_code, 409)
        download = self.client.get(
            f"/enterprise/deliveries/{self.workflow.id}/{version.id}/download"
        )
        self.assertEqual(download.status_code, 409)
