"""Worker report events, order-bound retries and the limits of the office rate."""
from datetime import date
from unittest.mock import patch

from django.db import transaction

from . import test_factory_journey as factory
from . import test_trade_handoff as flow
from .test_report_retry_review import ReportEditor, ReportSetup


class ReportScopeTests(ReportSetup):
    prepare_reports = factory.FactoryJourneyTests.prepare_reports
    saved = factory.FactoryJourneyTests.saved

    def setUp(self):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()

    def linked(self, good, bad, used, *, plan=None, waste=0, note=""):
        data = self.entry(self.worker, self.url, good)
        return dict(data, plan=(plan or self.first).pk, used=used, bad=bad, waste=waste, note=note,
                    usage_material="M", usage_unit="码", usage_lot="X12", usage_confirm="on")

    def office(self, *expected):
        page = self.client.get(self.owner_url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["order"].pk, self.order.pk)
        for period in ("daily", "weekly"):
            rows = page.context[period]
            self.assertCountEqual([(r[3], r[4], r[5], r[8]) for r in rows], expected)
        return page

    def test_office_distinguishes_report_rate_from_first_pass(self):
        self.assertNotContains(self.client.get(self.owner_url), "首次合格率")
        first = self.saved(self.linked(8, 2, 10))
        self.office(("卷带", "8", "2", "80.0%"))
        records = []
        # Either two repaired pieces or two new pieces can produce the same structured facts.
        for note in ("返工后两件合格", "另做两件合格"):
            with transaction.atomic():
                later = self.saved(self.linked(2, 0, 2, note=note))
                self.assertEqual(later.details["note"], note)
                records.append({k: v for k, v in later.details.items() if k != "note"})
                self.assertEqual(first.details["usage_rows"][0]["receipt"], later.details["usage_rows"][0]["receipt"])
                page = self.office(("卷带", "10", "2", "83.3%"))
                self.assertContains(page, "合格 10 件，合格率 83.3%")
                self.expect_reports(8, 2)
                transaction.set_rollback(True)
            self.order.refresh_from_db()
        self.assertEqual(records[0], records[1])
        self.expect_reports(8)
        self.saved(self.linked(2, 0, 2))
        for url in (self.owner_url, self.step_url("plan")):
            page = self.client.get(url)
            self.assertEqual(page.content.decode().count("无法据此判断首次合格率"), 1, "Missing rate scope")
            self.assertContains(page, "返工后另报的合格件也会计入")
        self.assertNotContains(self.worker.get(self.url), "实际耗料与报价预留")

    def test_distinct_operations_on_one_receipt_do_not_pool_output(self):
        front = self.saved(self.linked(8, 2, 10))
        invalid = self.linked(9, 1, 2, plan=self.second, waste=1)
        self.assertContains(self.worker.post(self.url, invalid), "超过前一道工序")
        self.expect_reports(8)
        self.saved(self.linked(2, 0, 2))
        back = self.saved(self.linked(9, 1, 2, plan=self.second, waste=1))
        self.assertNotEqual(front.details["plan"], back.details["plan"])
        self.assertEqual(front.details["usage_rows"][0]["receipt"], back.details["usage_rows"][0]["receipt"])
        page = self.office(("卷带", "10", "2", "83.3%"), ("贴标", "9", "1", "90.0%"))
        lines = [s for _, s in page.context["usage_comparison"] if "批号 X12" in s]
        self.assertEqual(len(lines), 2)
        for process, output, usage in (("卷带", "合格 10 件，合格率 83.3%", "投入 12 码，报废 0 码"),
                                       ("贴标", "合格 9 件，合格率 90.0%", "投入 2 码，报废 1 码")):
            line, = [s for s in lines if process in s]
            self.assertIn(output, line)
            self.assertIn(usage, line)
        self.assertNotContains(page, "合格 19 件，合格率")
        worker = self.worker.get(self.url)
        for view in (worker, page):
            for step, done in ((self.first, 10), (self.second, 9)):
                task = view.context["plans"][str(step.pk)]
                self.assertEqual((task.done, task.left), (done, 100 - done))
        self.assertNotContains(worker, "实际耗料与报价预留")
        self.expect_reports(8, 2, 9)

    def test_same_post_then_confirmed_edit_and_fresh_repeat(self):
        draft = self.entry(self.worker, self.url, 10)
        first = self.saved(draft)
        stale = self.worker.post(self.url, draft)
        self.assertContains(stale, "本单已更新")
        self.assertContains(stale, "新增报工")
        edited = dict(ReportEditor(stale).values, good=8, used=8, note="更正为八件")
        self.assertContains(self.worker.post(self.url, edited), "新增报工")
        self.expect_reports(10)
        self.office(("卷带", "10", "0", "100.0%"))
        # Confirming the changed draft records an increment. It cannot replace the first row.
        confirmed = dict(self.confirmed(stale), good=8, used=8, note="更正为八件")
        self.saved(confirmed)
        self.assertContains(self.worker.post(self.url, confirmed), "本单已更新")
        self.expect_reports(10, 8)
        self.office(("卷带", "18", "0", "100.0%"))
        self.saved(self.entry(self.worker, self.url, 10))
        self.expect_reports(10, 8, 10)
        first.refresh_from_db()
        self.assertEqual(int(first.details["good"]), 10)
        self.office(("卷带", "28", "0", "100.0%"))

    def test_zero_new_input_after_transfer_is_not_missing(self):
        self.assertContains(self.worker.post(self.url, self.linked(0, 0, 0)), "请核对产量和材料损耗")
        self.expect_reports()
        self.saved(self.linked(100, 0, 102, waste=2))
        last = self.saved(dict(self.entry(self.worker, self.url, 100), plan=self.second.pk, used=0))
        self.assertEqual(int(last.details["used"]), 0)
        self.expect_reports(100, 100)
        check = dict(item="A", day=flow.day(), checked=10, defects=1, decision="待返工", note="模拟")
        hold = self.step("quality", **check)
        passed = self.step("quality", **dict(check, defects=0, decision="复检通过"))
        self.assertEqual(passed.details["rework_from"], hold.pk)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 2)
        page = self.office(("卷带", "100", "0", "100.0%"), ("贴标", "100", "0", "100.0%"))
        for period in ("daily", "weekly"):
            shares = {r[3]: r[-1] for r in page.context[period]}
            self.assertEqual(shares["卷带"], "2.0%")
            self.assertEqual(shares["贴标"], "暂不可算")
        self.assertContains(page, "<td>暂不可算</td>", count=2)

    def test_ambiguous_total_and_withdrawn_preview_need_explicit_correction(self):
        token = self.entry(self.worker, self.url)["csrfmiddlewaretoken"]

        def preview(text, **choice):
            data = dict(action="read_report", entry_text=text, revision=self.start, csrfmiddlewaretoken=token)
            return self.worker.post(self.url, dict(data, **choice))

        ambiguous = preview("做了三百，坏了八个")
        self.assertContains(ambiguous, "尚未保存")
        self.assertEqual(ambiguous.context["form"].initial["good"], "")
        self.assertEqual(ambiguous.context["form"].initial["bad"], "8")
        old = "今天，A款，卷带，甲班，3人时，合格17件，不良0件，投入17码，报废0码"
        self.assertContains(preview(old + "\n撤回第1条", entry_line="1:" + old), "该行尚不能带入")
        revised = old.replace("17", "13")
        corrected = preview(revised, entry_line="1:" + revised)
        self.expect_reports()
        fields = ReportEditor(corrected).values
        self.assertEqual(fields["good"], "13")
        self.saved(fields)
        self.assertContains(preview(old), "本单有更新")
        self.assertContains(self.worker.post(self.url, fields), "本单已更新")
        self.expect_reports(13)
        self.office(("卷带", "13", "0", "100.0%"))
