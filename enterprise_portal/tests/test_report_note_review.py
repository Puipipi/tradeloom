"""Typed log previews remain proposals until the existing report form is saved."""
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal.trade_logic import state
from .test_report_retry_review import ReportEditor, ReportSetup


class ReportNoteReviewTests(ReportSetup):
    first = "今天，A款，卷带，甲班，3人时，合格17件，不良0件，投入17码，报废0码"
    second = first.replace("甲班", "乙班").replace("17", "11")
    third = first.replace("甲班", "丙班").replace("17", "9")

    def prepare_reports(self):
        self.front, self.back = super().prepare_reports(two_stages=True)
        return (self.front,)

    def preview(self, text, *, selection=None, owner=False, single=False):
        client, url = (self.client, self.owner_url) if owner else (self.worker, self.url)
        token = ReportEditor(client.get(url)).values["csrfmiddlewaretoken"]
        data = dict(action="read_report", revision=self.start, entry_text=text, csrfmiddlewaretoken=token)
        if selection:
            data["entry_line"] = selection
        elif not single:
            data["entry_mode"] = "lines"
        page = client.post(url, data)
        self.assertContains(page, "尚未保存")
        self.expect_reports()
        plans = page.context["plans"]
        self.assertEqual([(p.done, p.left) for p in plans.values()], [(0, 100), (0, 100)])
        return page

    def test_combined_withdrawals_hold_only_referenced_rows_for_owner_and_worker(self):
        for owner in (False, True):
            for note in ("第一条取消，第二条撤回", "撤回第1条；请撤销第二行。", "第一条和第二条取消",
                         "第１行、第二条已撤销", "取消第一条及第二条", "第1条重复报工。第二条重复录入"):
                with self.subTest(owner=owner, note=note):
                    text = "\r\n".join((self.first, self.second, self.third, note))
                    page = self.preview(text, owner=owner)
                    rows = page.context["entry_rows"]
                    self.assertEqual([r["number"] for r in rows if not r["notes"]], [3])
                    self.assertEqual([r["fields"] for r in rows[:2]], [{}, {}])
                    self.assertContains(page, "预填第 3 行")
                    self.assertNotContains(page, "预填第 1 行")
                    self.assertNotContains(page, "预填第 2 行")

    def test_changed_note_rechecks_old_choice_and_keeps_unrelated_shift(self):
        original = "\n".join((self.first, "", self.second, self.third))
        prior = self.preview(original)
        self.assertContains(prior, "预填第 3 行")
        changed = original + "\n第一条、第二条取消"
        stale = self.preview(changed, selection="3:" + self.second)
        self.assertContains(stale, "该行尚不能带入")
        self.assertFalse(any(stale.context["form"].initial.values()))
        third = self.preview(changed, selection="4:" + self.third)
        self.assertEqual(ReportEditor(third).values["good"], "9")

    def test_negations_questions_and_overtime_do_not_cancel_a_report(self):
        for note in ("不要撤回第1条", "第一条和第二条取消加班", "第一条、第二条取消吗？",
                     "请勿取消第一条和第二条", "第1条取消加班，第二条取消加班"):
            page = self.preview("\n".join((self.first, self.second, note)))
            self.assertEqual([r["number"] for r in page.context["entry_rows"] if not r["notes"]], [1, 2])

    def test_totals_ambiguous_plan_multiple_counts_and_wrong_units_need_review(self):
        total = self.preview("做了三百，坏了八个", single=True)
        self.assertContains(total, "做完的总数不等于合格件数")
        self.assertEqual(total.context["form"].initial["good"], "")
        self.assertEqual(total.context["form"].initial["bad"], "8")
        lines = [self.first.replace("卷带，", ""), self.first.replace("甲班", "甲乙两班"),
                 self.first.replace("17件", "17件，合格18件"), self.first.replace("0码", "0米")]
        raw = "\n".join(lines)
        page = self.preview(raw)
        self.assertContains(page, "未能唯一确定工序")
        self.assertContains(page, "同一项出现多次")
        self.assertContains(page, "单位与本款领料单位")
        self.assertTrue(all(r["notes"] for r in page.context["entry_rows"]))
        for i, line in enumerate(lines, 1):
            refused = self.preview(raw, selection=f"{i}:{line}")
            self.assertFalse(any(refused.context["form"].initial.values()))

    def test_correction_exact_selection_manual_edit_save_replay_and_return(self):
        held = self.preview(self.first + "\n第一条合格改为13件", selection="1:" + self.first)
        self.assertContains(held, "该行尚不能带入")
        rewritten = self.first.replace("17", "13")
        stale = self.preview(rewritten, selection="1:" + self.first)
        self.assertContains(stale, "该行尚不能带入")
        chosen = self.preview(rewritten + "\n" + self.second, selection="1:" + rewritten)
        self.assertContains(chosen, "已预填第 1 行")
        body = ReportEditor(chosen).values
        self.assertEqual((body["plan"], body["good"], body["used"]), (str(self.front.pk), "13", "13"))
        self.assertNotIn("entry_text", body)
        self.assertNotIn("action", body)
        self.assertEqual(self.worker.post(self.url, dict(body, good=101)).status_code, 200)
        self.expect_reports()
        # The worker checks the proposal and changes both numbers before a normal save.
        body.update(good=11, used=11, note="手工核对")
        receipt = self.worker.post(self.url, body)
        self.assertEqual(receipt.status_code, 302)
        dest = parse_qs(urlsplit(receipt.url).query)
        self.assertEqual((dest["order"], dest["tab"]), ([str(self.order.pk)], ["report"]))
        replay = self.worker.post(self.url, body)
        self.assertContains(replay, "本单已更新")
        self.assertContains(replay, "放弃本次填写，重新查看本单任务")
        self.assertContains(replay, f'href="?order={self.order.pk}&amp;tab=report"')
        editor = ReportEditor(replay)
        self.assertIn("required", editor.review)
        self.assertNotIn("checked", editor.review)
        self.assertNotIn("revision", editor.values)
        self.worker.post(self.url, editor.values)
        self.expect_reports(11)
        for page in (self.worker.get(self.url), self.client.get(self.owner_url)):
            self.assertEqual(page.context["order"].pk, self.order.pk)
            plans = page.context["plans"]
            front, back = plans[str(self.front.pk)], plans[str(self.back.pk)]
            self.assertEqual((front.done, front.left, back.next_count), (11, 89, 11))
            self.assertEqual(len(page.context["history"]), 1)
        report = self.order.steps.get(kind="report")
        self.assertEqual(report.actor_id, self.member.pk)
        self.assertEqual((report.details["used"], report.details["note"]), ("11", "手工核对"))
        self.assertNotIn("entry_text", report.details)
        self.assertEqual(state(self.order)["materials"]["M"].issued, 100)

    def test_mixed_materials_two_orders_and_unauthorised_worker(self):
        current = self.order
        current.number = "Typed-A"
        current.save(update_fields=["number"])
        other_plan, = super().prepare_reports(mixed=True)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        other, self.order = self.order, current
        url = reverse("enterprise-trade-tasks") + f"?order={other.pk}&tab=report"
        self.assertEqual({m.details["unit"] for m in state(other)["materials"].values()}, {"码", "克"})
        token = ReportEditor(self.worker.get(url)).values["csrfmiddlewaretoken"]
        data = dict(action="read_report", revision=other.revision, entry_text=self.first,
                    entry_line="1:" + self.first, csrfmiddlewaretoken=token)
        refused = self.worker.post(url, data)
        self.assertContains(refused, "单位与本款领料单位")
        self.assertFalse(any(refused.context["form"].initial.values()))
        proposed = self.preview(self.first, selection="1:" + self.first)
        body = ReportEditor(proposed).values
        self.assertNotEqual(body["plan"], str(other_plan.pk))
        wrong = self.worker.post(url, dict(body, revision=other.revision))
        self.assertIn("plan", wrong.context["form"].errors)
        outsider = EmailVerifiedClient(enforce_csrf_checks=True)
        outsider.force_login(get_user_model().objects.create_user("no-note-assignment"))
        self.assertEqual(outsider.get(self.url).status_code, 403)
        self.assertFalse(other.steps.filter(kind="report").exists())
        self.expect_reports()
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertContains(self.worker.post(self.url, data), "查看我的待办", status_code=404)
        self.assertFalse(current.steps.filter(kind="report").exists())
        self.order = other
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertContains(self.worker.post(url, data), "当前没有可处理的工序", status_code=403)
        self.assertFalse(other.steps.filter(kind="report").exists())
