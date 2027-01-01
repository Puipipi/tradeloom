"""A resumed report must identify one order, one plan and one quantity."""
from urllib.parse import parse_qs, urlencode, urlsplit

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient
from .test_report_retry_review import ReportEditor, ReportSetup


class MobileReportIdentityTests(ReportSetup):
    def setUp(self):
        super().setUp()
        self.tasks = reverse("enterprise-trade-tasks")
        self.first = self.order
        self.first.number = "RESUME-A"
        self.first.save(update_fields=["number"])
        plan, = self.prepare_reports()
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.second, self.order = self.order, self.first
        self.second_url = f"{self.tasks}?order={self.second.pk}&tab=report"
        self.second_plan = plan.pk
        self.assertNotEqual(self.first.pk, self.second.pk)
        self.assertEqual(self.first.revision, self.second.revision)

    def submit(self, url, data, *, client=None):
        return (client or self.worker).post(
            url, urlencode(data, doseq=True), content_type="application/x-www-form-urlencoded",
            headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        )

    def check_ambiguous(self, response, *, owner=False):
        self.assertEqual(response.status_code, 400)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("Location", response)
        body = response.content.decode()
        self.assertIn('name="viewport" content="width=device-width', body)
        self.assertIn("请重新选择单据", body)
        self.assertIn("上次提交可能已保存", body)
        target = self.ops if owner else self.tasks
        self.assertIn(f'<a class="tl-home" href="{target}">', body)
        self.assertEqual(body.count("<a "), 1)
        for value in ("<form", "PRIVATE", "已保存 ·", str(self.first.pk), str(self.second.pk), self.fields["note"]):
            self.assertNotIn(value, body)
        self.assertEqual((self.client if owner else self.worker).get(target).status_code, 200)

    def test_mixed_order_save_cannot_choose_last_order(self):
        data = dict(self.entry(self.worker, self.second_url), plan=self.second_plan)
        url = f"{self.tasks}?order={self.first.pk}&order={self.second.pk}&tab=report"
        response = self.submit(url, data)
        self.assertFalse(self.second.steps.filter(kind="report").exists())
        self.expect_reports()
        self.check_ambiguous(response)

    def test_default_report_duty_rejects_more_than_one_order(self):
        data = self.entry(self.worker, self.url)
        response = self.submit(f"{self.tasks}?order={self.second.pk}&order={self.first.pk}", data)
        self.expect_reports()
        self.check_ambiguous(response)

    def test_ambiguous_confirmed_retry_never_adds_an_increment(self):
        stale, _ = self.interrupted()
        response = self.submit(self.url + f"&order={self.first.pk}", self.confirmed(stale))
        self.expect_reports(17)
        self.check_ambiguous(response)
        self.assertNotIn("revision", ReportEditor(stale).values)

    def test_mixed_tab_cannot_save_on_owner_route(self):
        data = self.entry(self.client, self.owner_url)
        response = self.submit(self.owner_url.replace("tab=report", "tab=stock&tab=report"), data, client=self.client)
        self.expect_reports()
        self.check_ambiguous(response, owner=True)

    def test_report_first_or_repeated_is_also_ambiguous(self):
        owner_page = self.client.get(self.owner_url + "&tab=stock")
        response = self.submit(self.url + "&tab=report", self.entry(self.worker, self.url))
        self.expect_reports()
        self.check_ambiguous(owner_page, owner=True)
        self.check_ambiguous(response)

    def test_single_changed_order_does_not_accept_the_original_plan(self):
        original = self.entry(self.worker, self.url)
        rejected = self.submit(self.second_url, original)
        self.assertEqual(rejected.status_code, 200)
        self.assertIn("plan", rejected.context["form"].errors)
        self.assertNotIn("Location", rejected)
        self.expect_reports()
        self.assertFalse(self.second.steps.filter(kind="report").exists())

    def test_member_only_keeps_stock_on_first_order_and_reporting_on_second(self):
        self.step("assign", member=self.member.username, duty="stock", method="分配")
        original = self.entry(self.worker, self.url)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.start += 2
        denied = self.submit(self.url, original)
        self.assertContains(denied, "查看我的待办", status_code=403)
        self.assertNotContains(denied, self.fields["note"], status_code=403)
        self.assertEqual(self.worker.get(self.url.replace("tab=report", "tab=stock")).status_code, 200)
        current = dict(self.entry(self.worker, self.second_url, 11), plan=self.second_plan)
        follow = self.submit(self.second_url, current)
        self.assertEqual(follow.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(follow.url).query)["order"], [str(self.second.pk)])
        self.assertContains(self.worker.get(follow.url), "已保存 · 生产日报", count=1)
        self.assertContains(self.submit(self.second_url, current), "本单已更新")
        self.expect_reports()
        report = self.second.steps.get(kind="report")
        self.assertEqual((report.actor_id, int(report.details["good"])), (self.member.pk, 11))

    def test_missing_csrf_still_precedes_ambiguous_target(self):
        data = self.entry(self.worker, self.url)
        del data["csrfmiddlewaretoken"]
        response = self.submit(self.url + f"&order={self.second.pk}", data)
        self.assertNotContains(response, "请重新选择单据", status_code=403)
        self.expect_reports()
        self.assertFalse(self.second.steps.filter(kind="report").exists())

    def test_repeated_plan_cannot_select_one_of_two_orders(self):
        data = self.entry(self.worker, self.url)
        response = self.submit(self.url, dict(data, plan=[self.second_plan, data["plan"]]))
        self.expect_reports()
        self.assertContains(response, "用料归属或日报字段重复")
        self.assertNotIn("Location", response)

    def test_repeated_quantity_cannot_change_a_checked_retry(self):
        stale, _ = self.interrupted()
        data = self.confirmed(stale)
        response = self.submit(self.url, dict(data, good=[11, 17]))
        self.expect_reports(17)
        self.assertContains(response, "用料归属或日报字段重复")
        self.assertNotIn("revision", ReportEditor(response).values)

    def test_ambiguous_preview_does_not_rebind_text_to_another_order(self):
        data = self.entry(self.worker, self.url)
        line = "今天，A款，卷带，甲班，3人时，合格17件，不良0件，投入17码，报废0码"
        preview = dict(action="read_report", revision=data["revision"], csrfmiddlewaretoken=data["csrfmiddlewaretoken"],
                       entry_text=line)
        mixed = self.submit(self.url + f"&order={self.second.pk}&next=//example.invalid/PRIVATE", preview)
        self.check_ambiguous(mixed)
        self.assertNotContains(mixed, line, status_code=400)
        fresh = self.submit(self.url, preview)
        self.assertContains(fresh, "尚未保存")
        self.assertEqual(str(fresh.context["form"].initial["plan"]), str(self.fields["plan"]))
        self.expect_reports()

    def test_ambiguous_return_does_not_choose_an_order_or_consume_receipt(self):
        saved = self.submit(self.url, self.entry(self.worker, self.url))
        self.assertEqual(saved.status_code, 302)
        for extra in (f"&order={self.second.pk}", "&order=", "&tab=stock"):
            self.check_ambiguous(self.worker.get(saved.url + extra))
        self.assertContains(self.worker.get(saved.url), "已保存 · 生产日报", count=1)
        self.assertNotContains(self.worker.get(saved.url), "已保存 · 生产日报")
        self.expect_reports(17)

    def test_receipt_is_for_the_same_order_revision_member_and_session(self):
        original = self.entry(self.worker, self.url)
        saved = self.submit(self.url, original)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(saved.url).query)["order"], [str(self.first.pk)])
        self.expect_reports(17)
        owner_url = f"{self.ops}?order={self.second.pk}&tab=report"
        other = dict(self.entry(self.client, owner_url, 11), plan=self.second_plan)
        self.assertEqual(self.submit(owner_url, other, client=self.client).status_code, 302)
        self.second.refresh_from_db()
        self.assertEqual(self.first.revision, self.second.revision)
        changed = saved.url.replace(str(self.first.pk), str(self.second.pk))
        other_page = self.worker.get(changed)
        self.assertNotContains(other_page, "已保存 · 生产日报")
        self.assertNotContains(other_page, self.fields["note"])
        self.assertEqual(self.second.steps.get(kind="report").actor_id, self.owner.pk)
        separate = EmailVerifiedClient()
        separate.force_login(self.member)
        self.assertNotContains(separate.get(saved.url), "已保存 · 生产日报")
        foreign, _ = self.verified_client(self.other_owner)
        self.assertNotContains(foreign.get(self.owner_url), self.first.number, status_code=404)
        self.assertContains(self.worker.get(saved.url), "已保存 · 生产日报", count=1)
        self.assertNotContains(self.worker.get(saved.url), "已保存 · 生产日报")
        self.assertContains(self.submit(self.url, original), "本单已更新")
        self.expect_reports(17)

    def test_lost_response_withdraw_restore_and_explicit_increment(self):
        original = self.entry(self.worker, self.url)
        saved = self.submit(self.url, original)
        self.expect_reports(17)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        denied = self.submit(self.url, original)
        self.assertContains(denied, f'href="{self.tasks}"', status_code=404)
        self.assertNotContains(denied, self.first.number, status_code=404)
        tasks = self.worker.get(self.tasks)
        self.assertContains(tasks, self.second.number)
        self.assertNotContains(tasks, self.first.number)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.assertNotContains(self.worker.get(saved.url), "已保存 · 生产日报")
        stale = self.submit(self.url, original)
        self.assertContains(stale, "本单已更新")
        self.assertNotIn("revision", ReportEditor(stale).values)
        self.assertContains(self.submit(self.url, ReportEditor(stale).values), "新增报工")
        self.assertEqual(self.first.steps.filter(kind="report").count(), 1)
        self.start += 2  # Withdrawal and reassignment each advanced the order once.
        self.expect_reports(17)
        confirmed = dict(self.confirmed(stale), good=11, used=11)
        follow = self.submit(self.url, confirmed)
        self.assertEqual(follow.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(follow.url).query)["order"], [str(self.first.pk)])
        self.assertContains(self.submit(self.url, confirmed), "本单已更新")
        self.expect_reports(17, 11)
        self.assertFalse(self.second.steps.filter(kind="report").exists())
