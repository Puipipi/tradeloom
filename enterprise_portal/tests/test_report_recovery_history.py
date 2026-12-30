"""Review an interrupted report from the worker's own saved operation, not the current draft."""
from datetime import date
from html import unescape
import re
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit, parse_qs, urljoin

from django.urls import reverse
from django.utils.html import strip_tags

from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from .test_report_retry_review import ReportEditor, ReportSetup
from . import test_shift_sample_revision as shift
from .test_task_handover import Links


class ReportRecoveryHistoryTests(ReportSetup):
    prepare_reports = shift.ShiftCardTests.prepare_reports

    def setUp(self):
        self.today = self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()
        self.step("report", plan=self.front.pk, day=flow.day(), operator="甲班", hours=2,
                  good=17, bad=0, used=17, waste=0, note="PRIVATE-PRIOR")
        self.today.return_value = date(2028, 2, 29)
        self.prior = self.order.revision
        self.tasks = reverse("enterprise-trade-tasks")

    def send(self, body, url=None):
        return self.worker.post(url or self.url, urlencode(body, doseq=True),
                                content_type="application/x-www-form-urlencoded",
                                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    def observe(self, key, page, front, back, history):
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["order"].pk, self.order.pk)
        self.assertNotContains(page, "PRIVATE-")
        self.assertEqual([r.actor_id for r in page.context["history"]], [self.member.pk]*history)
        plans = page.context["plans"]
        a, b = (plans[str(p.pk)] for p in (self.front, self.back))
        self.assertEqual((a.done, a.left, b.done, b.left), (front, 100-front, back, 100-back))
        self.assertContains(page, f"{front} / {100-front}")
        self.assertContains(page, "本版核对点：核对蓝色 38 毫米")
        return page

    def counts(self, values):
        self.order.refresh_from_db()
        self.assertEqual([(int(r.details["plan"]), int(r.details["good"]), int(r.details["used"]))
                          for r in self.order.steps.filter(kind="report").order_by("pk")], values)
        snapshot = state(self.order)
        mat = snapshot["materials"]["M"]
        self.assertEqual((mat.shortage, mat.issued, mat.available), (0, 100, 0))
        self.assertTrue(snapshot["approved"])
        self.assertEqual(self.order.revision, self.prior + len(values) - 1)

    def preview(self):
        start = self.observe("initial", self.worker.get(self.url), 17, 0, 0)
        first = "今天，A款，卷带，甲班，3人时，合格17件，不良0件，投入17码，报废0码"
        second = first.replace("甲班", "乙班").replace("17", "9")
        third = first.replace("甲班", "丙班").replace("17", "11")
        raw = "\r\n".join((first, second, third, "第一条取消，第二条撤回"))
        body = dict(action="read_report", revision=self.prior, entry_text=raw,
                    csrfmiddlewaretoken=ReportEditor(start).values["csrfmiddlewaretoken"])
        rejected = self.observe("cancelled", self.send(dict(body, entry_line="1:"+first)), 17, 0, 0)
        self.assertContains(rejected, "该行尚不能带入")
        self.assertFalse(ReportEditor(rejected).values.get("good"))
        self.assertEqual([r["number"] for r in rejected.context["entry_rows"] if not r["notes"]], [3])
        chosen = self.observe("pending", self.send(dict(body, entry_line="3:"+third)), 17, 0, 0)
        self.assertContains(chosen, "尚未保存")
        self.assertContains(chosen, "已预填第 3 行")
        data = ReportEditor(chosen).values
        self.assertEqual((data["plan"], data["good"], data["used"]), (str(self.front.pk), "11", "11"))
        self.assertNotIn("entry_text", data)
        self.counts([(self.front.pk, 17, 17)])
        return data

    def summaries(self, page):
        history = page.content.decode().split("<h2>已记录 · ", 1)[1].split("</section>", 1)[0]
        return [" ".join(unescape(strip_tags(x)).split()) for x in re.findall(r"<summary>(.*?)</summary>", history, re.S)]

    def test_lost_redirect_retry_later_shift_and_old_page_keep_the_committed_count(self):
        draft = self.preview()
        response = self.send(draft)
        self.assertEqual(response.status_code, 302)
        # Server received the POST. Drop the reply without opening the receipt or consuming its URL.
        lost = response.url
        expected = [(self.front.pk, 17, 17), (self.front.pk, 11, 11)]
        self.counts(expected)
        retry = self.observe("retry", self.send(draft), 28, 0, 1)
        self.assertContains(retry, "本次未保存")
        self.assertContains(retry, 'href="#report-history"')
        self.assertNotContains(retry, "已保存 · 生产日报")
        editor = ReportEditor(retry)
        self.assertIn("required", editor.review)
        self.assertNotIn("checked", editor.review)
        self.assertNotIn("revision", editor.values)
        self.assertEqual(editor.values["good"], "11")
        self.observe("unchecked", self.send(editor.values), 28, 0, 1)
        self.counts(expected)
        old_review = dict(editor.values, revision=editor.review["value"])
        self.today.return_value = date(2028, 3, 1)
        self.step("report", plan=self.front.pk, day=flow.day(), operator="丁班", hours=2,
                  good=5, bad=0, used=5, waste=0, note="PRIVATE-NEXT")
        expected.append((self.front.pk, 5, 5))
        later = self.observe("later", self.send(old_review), 33, 0, 1)
        self.assertContains(later, "本单已更新")
        self.assertNotIn("checked", ReportEditor(later).review)
        stale = self.observe("old-page", self.send(draft), 33, 0, 1)
        self.assertNotContains(stale, "已保存 · 生产日报")
        delayed = self.observe("delayed", self.worker.get(lost), 33, 0, 1)
        self.assertNotContains(delayed, "已保存 · 生产日报")
        self.assertFalse(ReportEditor(delayed).values.get("good"))
        return_link, = [a["href"] for a in Links(stale).links
                        if a.get("href") == f"?order={self.order.pk}&tab=report" and "aria-current" not in a]
        self.assertEqual(urljoin(self.tasks, return_link), self.url)
        back = self.observe("returned", self.worker.get(urljoin(self.tasks, return_link)), 33, 0, 1)
        self.counts(expected)
        office = self.client.get(self.owner_url)
        self.assertEqual([int(r.details["good"]) for r in office.context["history"]], [5, 11, 17])
        self.assertContains(office, "33 / 67")
        self.assertContains(office, "PRIVATE-NEXT")
        for page in (retry, stale, delayed, back):
            summary, = self.summaries(page)
            self.assertIn("A · 1 卷带 / 机台", summary)
            self.assertIn("合格 11 件", summary)
            self.assertEqual(dict(page.context["history"][0].pairs)["工序"], "A · 1 卷带 / 机台")

        self.assertEqual(len(self.summaries(office)), 3)
        for label, good in zip(self.summaries(office), (5, 11, 17)):
            self.assertIn(f"A · 1 卷带 / 机台 合格 {good} 件 · 不良 0 件", label)

    def test_distinct_equal_counts_show_each_saved_operation_and_not_the_resubmitted_edit(self):
        first = self.entry(self.worker, self.url, 11)
        self.assertEqual(self.send(first).status_code, 302)
        second = dict(self.entry(self.worker, self.url, 11), plan=self.back.pk, used=0)
        receipt = self.send(second)
        self.assertEqual(receipt.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(receipt.url).query)["order"], [str(self.order.pk)])
        ok = self.observe("success", self.worker.get(receipt.url), 28, 11, 2)
        self.assertContains(ok, "已保存 · 生产日报")
        consumed = self.observe("consumed", self.worker.get(receipt.url), 28, 11, 2)
        self.assertNotContains(consumed, "已保存 · 生产日报")
        edited = self.observe("edited", self.send(dict(first, good=7, used=7)), 28, 11, 2)
        self.assertEqual(ReportEditor(edited).values["good"], "7")
        self.counts([(self.front.pk, 17, 17), (self.front.pk, 11, 11), (self.back.pk, 11, 0)])
        for page in (ok, consumed, edited):
            later, earlier = self.summaries(page)
            self.assertIn("A · 2 贴标 / 标台", later)
            self.assertIn("A · 1 卷带 / 机台", earlier)
            self.assertEqual([dict(r.pairs)["工序"] for r in page.context["history"]],
                             ["A · 2 贴标 / 标台", "A · 1 卷带 / 机台"])
            self.assertTrue(all("合格 11 件" in x and "合格 7 件" not in x for x in (later, earlier)))

    def test_no_submission_after_withdrawal_and_other_order_still_works(self):
        data = self.entry(self.worker, self.url, 11)
        self.assertEqual(self.send(data).status_code, 302)
        review = self.observe("pre-withdraw", self.send(data), 28, 0, 1)
        checked = self.confirmed(review)
        old = self.order
        old.refresh_from_db()
        peer_plan, = flow.TradeHandoffTests.prepare_reports(self)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        peer = self.order
        self.order = old
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        revision = old.revision
        for denied in (self.worker.get(self.url), self.send(checked), self.send(data)):
            self.assertEqual(denied.status_code, 404)
            self.assertEqual([a["href"] for a in Links(denied).links], [self.tasks])
            for value in ("<form", "PRIVATE-", "SHIFT-A", "已保存 · 生产日报"):
                self.assertNotContains(denied, value, status_code=404)
        listing = self.worker.get(self.tasks)
        self.assertNotContains(listing, "SHIFT-A")
        link, = [a["href"] for a in Links(listing).links if a.get("class") == "order"]
        self.assertEqual(link, f"?order={peer.pk}")
        target = urljoin(self.tasks, link)
        fresh = dict(self.entry(self.worker, target, 7), plan=peer_plan.pk)
        self.assertEqual(self.send(fresh, target).status_code, 302)
        self.assertContains(self.worker.get(target), "7 / 93")
        old.refresh_from_db()
        self.assertEqual(old.revision, revision)
        self.assertEqual([int(r.details["good"]) for r in old.steps.filter(kind="report")], [17, 11])
        self.assertEqual(int(peer.steps.get(kind="report").details["good"]), 7)

    def test_retry_when_original_never_arrived_and_a_different_shift_wrote(self):
        body = self.entry(self.worker, self.url, 11)
        # Do not send it. The owner records the same count independently.
        self.step("report", plan=self.front.pk, day=flow.day(), operator="甲班", hours=1,
                  good=11, bad=0, used=11, waste=0, note="PRIVATE-OTHER")
        page = self.observe("not-sent", self.send(body), 28, 0, 0)
        self.assertContains(page, "本页没有可核对的日报")
        self.assertNotContains(page, 'href="#report-history"')
        self.assertNotContains(page, "已保存 · 生产日报")
        self.assertNotIn("checked", ReportEditor(page).review)
        self.counts([(self.front.pk, 17, 17), (self.front.pk, 11, 11)])
        self.assertFalse(self.order.steps.filter(kind="report", actor=self.member).exists())

    def test_material_return_between_entry_and_save_needs_fresh_review(self):
        body = self.entry(self.worker, self.url, 11)
        stock = dict(material="M", day=flow.day(), bad=0, location="仓", note="实点")
        self.step("stock", movement="余料退库", amount=83, **stock)
        stale = self.observe("returned-stock", self.send(body), 17, 0, 0)
        mat = state(self.order)["materials"]["M"]
        self.assertEqual((mat.issued, mat.available, mat.shortage), (17, 83, 0))
        plan = stale.context["plans"][str(self.front.pk)]
        self.assertEqual((plan.next_count, plan.work_note), (0, "请核对领料"))
        self.assertContains(stale, "请核对领料")
        self.assertNotIn("checked", ReportEditor(stale).review)
        refused = self.observe("short-issued", self.send(self.confirmed(stale)), 17, 0, 0)
        self.assertContains(refused, "按累计合格件数计算，已有领料不足")
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
        self.assertFalse(ReportEditor(refused).review and "checked" in ReportEditor(refused).review)
        self.step("stock", movement="生产领料", amount=11, **stock)
        fresh = self.entry(self.worker, self.url, 11)
        receipt = self.send(fresh)
        self.assertEqual(receipt.status_code, 302)
        final = self.observe("reissued", self.worker.get(receipt.url), 28, 0, 1)
        self.assertContains(final, "已保存 · 生产日报")
        self.order.refresh_from_db()
        mat = state(self.order)["materials"]["M"]
        self.assertEqual((mat.issued, mat.available, mat.shortage), (28, 72, 0))
        self.assertEqual([int(r.details["good"]) for r in self.order.steps.filter(kind="report").order_by("pk")],
                         [17, 11])
