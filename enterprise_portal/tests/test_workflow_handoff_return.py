"""Return navigation after a role changes while the receiver form is open."""
from urllib.parse import urlencode

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse

from enterprise_portal.models import WorkflowHandoff
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class WorkflowHandoffReturnTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.group, _ = Group.objects.get_or_create(name="企业老板")
        self.group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner = User.objects.create_user("handoff-receiver")
        self.owner.groups.add(self.group)
        self.phone = EmailVerifiedClient(enforce_csrf_checks=True)
        self.phone.force_login(self.owner)
        self.receive = reverse("enterprise-workflow-handoff-receive")
        self.home = reverse("enterprise-home")
        page = self.phone.get(self.receive)
        self.assertContains(page, f'<form method="post" action="{self.receive}">')
        self.token = self.phone.cookies["csrftoken"].value
        self.owner.groups.remove(self.group)

    def submit(self, accept=None, *, content_type="application/x-www-form-urlencoded", csrf=True):
        headers = {"Accept": accept} if accept is not None else {}
        if csrf:
            headers["X-CSRFToken"] = self.token
        body = urlencode({"code": "private-form-value"}) if content_type.startswith("application/x-") else "{}"
        return self.phone.post(self.receive, body, content_type=content_type, headers=headers)

    def test_revoked_form_has_only_the_existing_safe_home_return(self):
        response = self.submit("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
        self.assertEqual(response.status_code, 403)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTemplateUsed(response, "enterprise_portal/portal_access_denied.html")
        self.assertContains(response, f'<a href="{self.home}">返回企业首页</a>', count=1, status_code=403)
        self.assertNotContains(response, "<form", status_code=403)
        self.assertNotContains(response, "private-form-value", status_code=403)
        self.assertEqual(response.content, self.phone.get(self.receive).content)
        self.assertNotContains(self.phone.get(self.home), self.receive)
        self.assertFalse(WorkflowHandoff.objects.exists())

    def test_other_submission_formats_keep_the_original_denial(self):
        for accept in (None, "*/*", "text/*", "text/plain", "application/json", "text/html;q=0,*/*",
                       "application/json,text/html;q=0.2", "application/xml,text/html;q=0.5"):
            with self.subTest(accept=accept):
                response = self.submit(accept)
                self.assertEqual(response.status_code, 403)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertEqual(response.content, "无权读取业务工作流。".encode())
        response = self.submit("text/html", content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.content, "无权读取业务工作流。".encode())

    def test_missing_csrf_is_still_handled_before_the_receiver(self):
        response = self.submit("text/html", csrf=False)
        self.assertEqual(response.status_code, 403)
        self.assertTemplateNotUsed(response, "enterprise_portal/portal_access_denied.html")
        self.assertNotContains(response, "private-form-value", status_code=403)
        self.assertFalse(WorkflowHandoff.objects.exists())
