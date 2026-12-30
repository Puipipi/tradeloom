"""A stale mobile document must offer a fresh GET without repeating an action."""
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ArtifactVersion, EventLog, WorkflowTask

from .test_workflow_delivery_review import prepare_delivery_review


HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
FORM = "application/x-www-form-urlencoded"
DENIED = "无权读取业务工作流。"
REVIEW = "交付包已变化或尚不可审核。请返回工作流重新查看。"
COMPLETE = "当前工作流尚不可完成。请返回工作流重新查看。"


class WorkflowDeliveryRecoveryTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root / "media", TRADELOOM_ARTIFACT_ROOT=root / "artifacts"))
        self.owners, _ = Group.objects.get_or_create(name="企业老板")
        self.owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.user = User.objects.create_user("recovery-owner")
        self.user.groups.add(self.owners)
        self.workflow, step = prepare_delivery_review("PRIVATE-BATCH")
        self.detail = reverse("enterprise-workflow-detail", args=[self.workflow])
        self.review = reverse("enterprise-review-workflow-delivery", args=[self.workflow, step])
        self.complete = reverse("enterprise-complete-workflow-delivery", args=[self.workflow])
        self.home = reverse("enterprise-home")
        self.phone = EmailVerifiedClient(enforce_csrf_checks=True)
        self.phone.force_login(self.user)
        self.assertContains(self.phone.get(self.detail), "批准交付包")
        self.token = self.phone.cookies["csrftoken"].value
        self.events = EventLog.objects.filter(task_id=self.workflow)

    def post(self, url, decision=None, *, accept=HTML, content_type=FORM):
        values = {"next": "//invalid.test/PRIVATE-POST"}
        if decision:
            values["decision"] = decision
        headers = {"X-CSRFToken": self.token}
        if accept is not None:
            headers["Accept"] = accept
        body = urlencode(values) if content_type == FORM else "{}"
        return self.phone.post(url + "?next=//invalid.test/PRIVATE-QUERY", body,
                               content_type=content_type, headers=headers)

    def check_page(self, response, status, reason, target):
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("Location", response)
        self.assertNotIn("Refresh", response)
        html = response.content.decode()
        self.assertIn(reason, html)
        self.assertIn('name="viewport" content="width=device-width', html)
        self.assertIn(f'<a href="{target}">', html)
        self.assertEqual(html.count("<a "), 1)
        self.assertNotRegex(html, r"(?i)<(?:form|script|base|iframe)\b|http-equiv|invalid\.test|PRIVATE-|recovery-owner")
        if status == 403:
            self.assertNotIn(self.workflow, html)

    def test_revocation_offers_home_only(self):
        before = self.events.count()
        self.user.groups.remove(self.owners)
        denied = self.phone.get(self.detail + "?next=//invalid.test/PRIVATE-QUERY", headers={"Accept": HTML})
        for route, response in (
            ("detail", denied), ("plain-get", self.phone.get(self.detail)),
            ("review", self.post(self.review, "approve")), ("complete", self.post(self.complete)),
        ):
            with self.subTest(route=route):
                self.check_page(response, 403, DENIED, self.home)
        self.assertNotContains(self.phone.get(self.home), self.detail)
        self.assertEqual(self.events.count(), before)

    def test_conflicts_read_current_state_without_replay(self):
        approved = self.post(self.review, "approve")
        self.assertEqual(approved.status_code, 303)
        self.assertEqual(self.post(self.review, "reject", accept="application/json").content, REVIEW.encode())
        before = self.events.count()
        stale = self.post(self.review, "reject")
        with self.subTest(route="review"):
            self.check_page(stale, 409, REVIEW, self.detail)
        self.assertContains(self.phone.get(self.detail), "已批准")
        version = ArtifactVersion.objects.get(artifact__task_id=self.workflow, artifact__artifact_type="catalog_html")
        path = Path(settings.TRADELOOM_ARTIFACT_ROOT) / version.file_path
        path.write_bytes(path.read_bytes() + b"changed")
        changed = self.post(self.complete)
        with self.subTest(route="complete"):
            self.check_page(changed, 409, COMPLETE, self.detail)
        self.assertNotContains(self.phone.get(self.detail), "工作流已完成")
        self.assertEqual(WorkflowTask.objects.get(pk=self.workflow).current_step, "complete_workflow")
        self.assertEqual(self.events.count(), before)
        self.user.groups.remove(self.owners)
        with self.subTest(route="revoked-after-conflict"):
            self.check_page(self.phone.get(self.detail, headers={"Accept": HTML}), 403, DENIED, self.home)

    def test_non_html_and_csrf_responses_are_unchanged(self):
        self.assertEqual(self.post(self.review, "invalid").status_code, 400)
        missing = self.phone.post(self.complete, "", content_type=FORM, headers={"Accept": HTML})
        self.assertEqual(missing.status_code, 403)
        self.assertNotContains(missing, "返回企业首页", status_code=403)
        for status, reason in ((409, COMPLETE), (403, DENIED)):
            if status == 403:
                self.user.groups.remove(self.owners)
            for accept in (None, "*/*", "text/*", "text/html;q=0,*/*", "application/json",
                           "application/json,text/html;q=0.2"):
                with self.subTest(status=status, accept=accept):
                    response = self.post(self.complete, accept=accept)
                    self.assertEqual((response.status_code, response.content), (status, reason.encode()))
                    self.assertIn("no-store", response["Cache-Control"])
            json_response = self.post(self.complete, content_type="application/json")
            self.assertEqual((json_response.status_code, json_response.content), (status, reason.encode()))
        for accept in ("application/json", "*/*", "text/html;q=0"):
            response = self.phone.get(self.detail, headers={"Accept": accept})
            self.assertEqual((response.status_code, response.content), (403, DENIED.encode()))
