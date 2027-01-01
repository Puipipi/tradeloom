"""Mobile report recovery uses the current assignment, never a previous grant."""
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth.models import Group
from django.urls import reverse

from enterprise_portal import trade_views
from enterprise_portal.email_login import VERIFIED
from .test_report_retry_review import ReportEditor, ReportSetup


HTML = "text/html,application/xhtml+xml,*/*;q=0.8"
FORM = "application/x-www-form-urlencoded"


class MobileReportReturnTests(ReportSetup):
    def submit(self, data, *, accept=HTML):
        return self.worker.post(self.url + "&next=//invalid.test/PRIVATE", urlencode(data),
                                content_type=FORM, headers={"Accept": accept})

    def check_denied(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, "enterprise_portal/portal_access_denied.html")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("Location", response)
        self.assertNotIn("Refresh", response)
        body = response.content.decode()
        self.assertIn('name="viewport" content="width=device-width', body)
        self.assertEqual(body.count("<a "), 1)
        home = reverse("enterprise-home")
        self.assertIn(f'<a href="{home}">返回企业首页</a>', body)
        self.assertNotRegex(body, r"(?i)<(?:form|script|iframe|base)\b|http-equiv|invalid\.test|PRIVATE")
        for value in (self.order.number, self.order.customer, str(self.order.pk), self.fields["note"]):
            self.assertNotIn(value, body)
        self.assertEqual(self.worker.get(home).status_code, 200)

    def test_checked_stale_report_loses_role_before_submission(self):
        data = self.entry(self.worker, self.url)
        self.assertEqual(self.submit(data).status_code, 302)
        stale = self.submit(data)
        self.assertContains(stale, "本单已更新")
        self.assertEqual(ReportEditor(stale).values["note"].strip(), self.fields["note"])
        tasks = reverse("enterprise-trade-tasks")
        self.assertContains(stale, f'href="{tasks}"')
        self.assertNotContains(self.worker.get(tasks), self.order.customer)
        self.expect_reports(17)
        checked = self.confirmed(stale)
        self.member.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        denied = self.submit(checked)
        self.expect_reports(17)
        self.check_denied(denied)
        self.assertEqual(self.worker.get(self.url).status_code, 403)

    def test_recheck_at_save_does_not_accept_withdrawn_assignment(self):
        data = self.entry(self.worker, self.url)
        save = trade_views.save_step

        def withdraw_then_save(request, order, tab, limited, **kwargs):
            self.assertTrue(limited)
            self.assertEqual(tab, "report")
            deleted, _ = order.assignments.filter(member=self.member, duty=tab).delete()
            self.assertEqual(deleted, 1)
            return save(request, order, tab, limited, **kwargs)

        with patch.object(trade_views, "save_step", side_effect=withdraw_then_save) as intercepted:
            denied = self.submit(data)
        intercepted.assert_called_once()
        self.expect_reports()
        self.check_denied(denied)
        self.assertContains(self.worker.get(self.url), "当前没有可处理的工序", status_code=403)

    def test_api_csrf_and_expired_session_denials_keep_original_responses(self):
        data = self.entry(self.worker, self.url)
        self.member.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        for accept in ("application/json", "*/*", "text/html;q=0", "application/json,text/html;q=0.2"):
            response = self.submit(data, accept=accept)
            self.assertEqual(response.status_code, 403)
            self.assertTemplateNotUsed(response, "enterprise_portal/portal_access_denied.html")
        token = data.pop("csrfmiddlewaretoken")
        response = self.worker.post(self.url, "{}", content_type="application/json",
                                    headers={"Accept": HTML, "X-CSRFToken": token})
        self.assertEqual(response.status_code, 403)
        self.assertTemplateNotUsed(response, "enterprise_portal/portal_access_denied.html")
        denied = self.submit(data)
        self.assertEqual(denied.status_code, 403)
        self.assertTemplateNotUsed(denied, "enterprise_portal/portal_access_denied.html")
        self.member.groups.clear()
        session = self.worker.session
        del session[VERIFIED]
        session.save()
        expired = self.submit(dict(data, csrfmiddlewaretoken=token))
        self.assertEqual(expired.status_code, 403)
        self.assertNotIn("_auth_user_id", self.worker.session)
        self.assertNotContains(expired, self.fields["note"], status_code=403)
        self.expect_reports()
