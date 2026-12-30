"""Returned report drafts require a deliberate additional entry at a current revision."""
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class ReportEditor(HTMLParser):
    """Read the successful controls in the report editor, excluding quick preview."""
    def __init__(self, page):
        super().__init__()
        self.active = False
        self.values = {}
        self.field = None
        self.review = None
        self.feed(page.content.decode())

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.active = a.get("id") == "step-form"
        if not self.active:
            return
        name = a.get("name")
        if tag == "input" and name:
            if a.get("type") == "checkbox" and name == "revision":
                self.review = a
            if a.get("type") not in ("radio", "checkbox") or "checked" in a:
                self.values[name] = a.get("value", "")
        if tag in ("select", "textarea"):
            self.field = name
            if tag == "textarea":
                self.values[name] = ""
        if tag == "option" and self.field and "selected" in a:
            self.values[self.field] = a["value"]

    def handle_data(self, data):
        if self.active and self.field in ("note", "usage_other"):
            self.values[self.field] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.active = False
        if tag in ("select", "textarea"):
            self.field = None


class ReportSetup(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    prepare_reports = flow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        plan, = self.prepare_reports()
        self.member = get_user_model().objects.create_user("report-worker")
        self.worker = EmailVerifiedClient(enforce_csrf_checks=True)
        self.worker.force_login(self.member)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.owner_url = self.step_url("report")
        self.url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.start = self.order.revision
        self.fields = dict(plan=plan.pk, day=flow.day(), operator="甲班", hours=3,
                           good=17, bad=0, waste=0, used=17, note="本次手填")

    def entry(self, client, url, units=17):
        current = ReportEditor(client.get(url)).values
        return dict(self.fields, revision=current["revision"], csrfmiddlewaretoken=current["csrfmiddlewaretoken"],
                    good=units, used=units)

    def expect_reports(self, *quantities):
        self.order.refresh_from_db()
        actual = [int(r.details["good"]) for r in self.order.steps.filter(kind="report").order_by("pk")]
        self.assertEqual(actual, list(quantities))
        self.assertEqual(self.order.revision, self.start + len(actual))

    def interrupted(self):
        data = self.entry(self.worker, self.url)
        receipt = self.worker.post(self.url, data)
        self.assertEqual(receipt.status_code, 302)
        stale = self.worker.post(self.url, data)
        self.assertContains(stale, "本单已更新")
        self.expect_reports(17)
        return stale, receipt

    def confirmed(self, response):
        editor = ReportEditor(response)
        self.assertIsNotNone(editor.review)
        self.assertIn("required", editor.review)
        self.assertNotIn("revision", editor.values)
        return dict(editor.values, revision=editor.review["value"])


class ReportRetryTests(ReportSetup):
    def test_returned_worker_form_cannot_replay_saved_quantity(self):
        stale, receipt = self.interrupted()
        body = ReportEditor(stale).values
        self.assertEqual(body["good"], "17")
        self.assertEqual(body["note"].strip(), self.fields["note"])
        again = self.worker.post(self.url, body)
        self.expect_reports(17)
        self.assertContains(again, "新增报工")
        self.assertNotContains(again, self.order.customer)
        self.assertEqual(ReportEditor(again).values["good"], "17")
        self.assertContains(self.worker.get(receipt.url), "已保存 · 生产日报")
        self.assertNotContains(self.worker.get(receipt.url), "已保存 · 生产日报")
        checked = self.confirmed(again)
        accepted = self.worker.post(self.url, checked)
        self.assertEqual(accepted.status_code, 302)
        self.assertContains(self.worker.get(accepted.url), "已保存 · 生产日报")
        self.expect_reports(17, 17)
        self.assertContains(self.worker.post(self.url, checked), "本单已更新")
        self.expect_reports(17, 17)

    def test_owner_changed_stale_draft_needs_review_even_after_validation_error(self):
        earlier = self.entry(self.client, self.owner_url, 11)
        self.interrupted()
        page = self.client.post(self.owner_url, earlier)
        self.assertEqual(ReportEditor(page).values["good"], "11")
        invalid = self.client.post(self.owner_url, dict(self.confirmed(page), good=-1))
        self.assertTrue(invalid.context["form"].errors)
        self.expect_reports(17)
        fixed = self.client.post(self.owner_url, dict(self.confirmed(invalid), good=11))
        self.assertEqual(fixed.status_code, 302)
        self.expect_reports(17, 11)

    def test_fresh_increment_and_intervening_update_invalidate_review(self):
        stale, _ = self.interrupted()
        confirmed = self.confirmed(stale)
        fresh = self.worker.post(self.url, self.entry(self.worker, self.url, 11))
        self.assertEqual(fresh.status_code, 302)
        self.expect_reports(17, 11)
        retry = self.worker.post(self.url, confirmed)
        self.assertContains(retry, "本单已更新")
        self.assertEqual(ReportEditor(retry).values["good"], "17")
        self.confirmed(retry)
        self.expect_reports(17, 11)

    def test_checked_draft_does_not_reinstate_withdrawn_duty(self):
        stale, _ = self.interrupted()
        confirmed = self.confirmed(stale)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertEqual(self.worker.post(self.url, confirmed).status_code, 403)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)

    def test_mismatched_review_and_duplicate_revision_are_never_confirmations(self):
        stale, _ = self.interrupted()
        data = self.confirmed(stale)
        version = data["revision"]
        for marker in ("", str(self.start), [version, version]):
            denied = self.worker.post(self.url, dict(data, report_review=marker))
            self.confirmed(denied)
            self.expect_reports(17)
        duplicated = self.worker.post(self.url, dict(data, revision=[version, version]))
        self.assertEqual(duplicated.status_code, 403)
        self.expect_reports(17)

    def test_identical_fresh_reports_are_distinct_increments(self):
        for index in (1, 2):
            result = self.worker.post(self.url, self.entry(self.worker, self.url))
            self.assertEqual(result.status_code, 302)
            self.expect_reports(*([17] * index))
