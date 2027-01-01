"""A rendered registration form represents one attempted save, independent of its text."""
import re

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.management.commands.configure_enterprise_groups import Command
from enterprise_portal.models import EnterpriseEntry
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Task


class EntrySubmissionTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        Command().handle()
        cls.owner = get_user_model().objects.create_user("synthetic-entry-owner")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        now = timezone.now()
        cls.task = Task.objects.create(title="登记批次", mode="qa", status="ready",
                                       created_at=now, updated_at=now)

    def setUp(self):
        super().setUp()
        self.worker = get_user_model().objects.create_user("synthetic-factory-manager")
        rights = Group.objects.create(name="工厂管理组")
        rights.permissions.set(Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=["add_enterpriseentry", "view_enterpriseentry"]))
        self.a = Group.objects.create(name="工厂:甲")
        self.b = Group.objects.create(name="工厂:乙")
        self.worker.groups.set([rights, self.a])
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.worker)
        self.home = reverse("enterprise-home")
        self.create = reverse("enterprise-create-entry")
        self.pane = reverse("enterprise-workbench-overview")
        self.rows = EnterpriseEntry.objects.filter(created_by=self.worker)

    def form(self, path):
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', page.content.decode()))

    def test_replaying_a_form_is_distinct_from_entering_the_same_text_again(self):
        for source, target in ((self.home, self.create), (self.pane, self.pane)):
            with self.subTest(source=source):
                body = source + " 甲班完成 100 件"
                data = dict(self.form(source), body=body, factory_group=self.a.pk)
                for _ in range(2):
                    response = self.client.post(target, data)
                    self.assertRedirects(response, source, fetch_redirect_response=False)
                self.assertEqual(self.rows.filter(body=body).count(), 1)
                self.assertEqual(self.client.post(target, dict(data, body="更正 98 件")).status_code, 409)
                self.assertEqual(self.client.post(target, dict(data, factory_group="")).status_code, 409)
                self.assertFalse(self.rows.filter(body="更正 98 件").exists())
                self.assertFalse(self.rows.filter(factory_group=None).exists())
                fresh = dict(self.form(source), body=body, factory_group=self.a.pk)
                self.assertEqual(self.client.post(target, fresh).status_code, 302)
                self.assertEqual(self.rows.filter(body=body).count(), 2)

    def test_business_overview_returns_to_history_with_one_scoped_confirmation(self):
        from enterprise_portal.policy import ui_policy_snapshot

        self.client.force_login(self.owner)
        body = "核对样例 28 件"
        data = dict(self.form(self.pane), body=body, factory_group="", task_id="")
        message = "登记已保存"
        self.assertNotContains(self.client.get(self.pane + "?save_receipt=" + "a" * 32), message)
        for _ in range(2):
            saved = self.client.post(self.pane, data)
            self.assertEqual(saved.status_code, 302)
            self.assertRegex(saved.url, "^" + self.pane + r"\?save_receipt=[0-9a-f]{32}#record-log$")
            self.assertNotIn(data["submission_id"], saved.url)
            self.assertEqual(EnterpriseEntry.objects.filter(created_by=self.owner, body=body).count(), 1)
            target = saved.url.split("#")[0]
            peer = self.client_class()
            peer.force_login(self.worker)
            self.assertNotContains(peer.get(target), body)
            self.assertNotContains(peer.get(target), message)
            snapshot = self.client.get(target, HTTP_X_TRADELOOM_PANEL=ui_policy_snapshot(self.owner)["ui_revision"])
            self.assertEqual(snapshot.status_code, 200)
            self.assertNotIn(message, snapshot.json()["html"])
            result = self.client.get(target)
            self.assertContains(result, message, count=1)
            self.assertContains(result, 'id="record-log" tabindex="-1"')
            self.assertContains(result, body, count=1)
            self.assertNotContains(self.client.get(target), message)
        self.assertEqual(self.client.post(self.pane, dict(data, body="错误重放")).status_code, 409)
        self.assertEqual(self.client.post(self.pane, dict(data, body=" ")).status_code, 400)
        self.assertNotContains(self.client.get(self.pane), message)
        browser = self.client.post(self.create, dict(self.form(self.home), body="浏览器登记"))
        self.assertRedirects(browser, self.home, fetch_redirect_response=False)

    def test_permission_and_factory_checks_still_apply_on_replay(self):
        data = dict(self.form(self.home), body="甲班 A", factory_group=self.a.pk)
        self.assertEqual(self.client.post(self.create, dict(data, body=" ")).status_code, 400)
        self.assertEqual(self.client.post(self.create, data).status_code, 302)
        self.worker.groups.remove(self.a)
        self.worker.groups.add(self.b)
        self.assertEqual(self.client.post(self.create, data).status_code, 403)
        self.assertEqual(self.client.post(self.create, dict(data, factory_group=self.b.pk)).status_code, 409)
        self.assertEqual(self.rows.get().factory_group_id, self.a.pk)
        self.assertNotContains(self.client.get(self.home), "甲班 A")
        self.worker.groups.clear()
        self.assertEqual(self.client.post(self.create, data).status_code, 403)

    def test_submission_is_per_writer_and_unique_in_storage(self):
        data = dict(self.form(self.home), body="今日登记")
        key = data["submission_id"]
        for invalid in ("", "invalid", [key, key]):
            self.assertEqual(self.client.post(self.create, dict(data, submission_id=invalid)).status_code, 400)
        self.assertEqual(self.client.post(self.create, data).status_code, 302)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.rows.create(created_by=self.worker, body="重复", submission_id=key)
        self.client.force_login(self.owner)
        other = dict(self.form(self.home), submission_id=key, body="独立记录", task_id=self.task.pk)
        self.assertEqual(self.client.post(self.create, other).status_code, 302)
        self.assertEqual(self.client.post(self.create, dict(other, task_id="")).status_code, 409)
        self.assertEqual(EnterpriseEntry.objects.filter(submission_id=key).count(), 2)
        self.assertNotContains(self.client.get(reverse("enterprise-records-api")), "submission_id")
