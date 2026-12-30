"""Assigned reporting accepts optional trace details, never an original file."""
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from django.core.files.uploadedfile import SimpleUploadedFile

from . import test_trade_report_materials as materials
from .test_report_retry_review import ReportEditor, ReportSetup


class ReportEvidenceGuidanceTests(ReportSetup):
    receipt = materials.MaterialReportTests.receipt
    movement = materials.MaterialReportTests.movement
    pricing_case = materials.MaterialReportTests.pricing_case

    def prepare_reports(self):
        materials.MaterialReportTests.prepare(self, single=True, quote=False)
        return self.plans

    def setUp(self):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()

    def submit(self, fields):
        return self.worker.post(self.url, urlencode(fields), content_type="application/x-www-form-urlencoded",
                                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    def verify_counts(self, *pieces):
        self.expect_reports(*pieces)
        for client, url in ((self.worker, self.url), (self.client, self.owner_url), (self.client, self.step_url("plan"))):
            page = client.get(url)
            stage = page.context["plans"][str(self.fields["plan"])]
            self.assertEqual((stage.done, stage.done_today, stage.left), (sum(pieces), sum(pieces), 100 - sum(pieces)))
            self.assertEqual(page.context["order"].pk, self.order.pk)
        self.assertFalse(self.order.steps.filter(kind="attachment").exists())

    def test_assigned_form_explains_optional_group_before_entry(self):
        page = self.worker.get(self.url)
        body = page.content.decode()
        editor = body.split('id="step-form"', 1)[1].split("</form>", 1)[0]
        group = editor.split("<details data-extra-fields", 1)[1].split("</details>", 1)[0]
        self.assertIn("按物料和验收批号核对（选填）", group)
        self.assertIn("每次只填新增产量", body)
        self.assertNotIn('type="file"', editor)
        self.assertNotIn("tab=documents", body)
        self.assertNotIn("PRIVATE-STOCK", body)
        self.assertTrue("请填齐物料编号、库存单位和验收批号，并勾选下方核对项" in group,
                        "missing all-or-none guidance before entry")
        self.assertIn("日报不接收附件。如需归档原件，请交给单据负责人", group)
        self.assertLess(group.index("请填齐"), group.index('name="usage_material"'))
        self.assertNotContains(self.client.get(self.owner_url), "日报不接收附件")

    def test_partial_trace_correct_and_replay_with_existing_unlinked_output(self):
        saved = self.submit(self.entry(self.worker, self.url, 17))
        self.assertEqual(saved.status_code, 302)
        first = self.order.steps.get(kind="report")
        self.assertNotIn("usage_rows", first.details)
        self.assertNotIn("usage_checked", first.details)
        self.verify_counts(17)

        entry = self.entry(self.worker, self.url, 11)
        partial = self.submit(dict(entry, usage_material="M"))
        self.assertContains(partial, "请填齐物料编号、库存单位和验收批号并确认")
        self.assertContains(partial, "<details data-extra-fields open>")
        values = ReportEditor(partial).values
        self.assertEqual((values["good"], values["used"], values["usage_material"]), ("11", "11", "M"))
        pending = dict(values, usage_unit="码", usage_lot="R1")
        self.assertContains(self.submit(pending), "请填齐物料编号、库存单位和验收批号并确认")
        wrong = self.submit(dict(pending, usage_confirm="on", usage_lot="R9"))
        self.assertContains(wrong, "请核对本款物料、库存单位和已验收批号")
        self.verify_counts(17)

        corrected = dict(ReportEditor(wrong).values, usage_lot="R1", usage_confirm="on")
        receipt = self.submit(corrected)
        self.assertEqual(receipt.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(receipt.url).query)["order"], [str(self.order.pk)])
        returned = self.submit(corrected)
        self.assertContains(returned, "本单已更新")
        self.assertNotIn("revision", ReportEditor(returned).values)
        self.assertNotContains(returned, "日报不接收附件")
        saved_page = self.worker.get(receipt.url)
        self.assertContains(saved_page, "已保存 · 生产日报", count=1)
        self.assertNotContains(saved_page, "日报不接收附件")
        empty = ReportEditor(saved_page).values
        for key in ("good", "bad", "used", "waste", "usage_lot"):
            self.assertEqual(empty.get(key, ""), "")
        self.assertNotContains(self.worker.get(receipt.url), "已保存 · 生产日报")
        self.verify_counts(17, 11)
        last = self.order.steps.filter(kind="report").last()
        self.assertEqual(last.actor_id, self.member.pk)
        self.assertIs(last.details["usage_checked"], True)
        item, = last.details["usage_rows"]
        self.assertEqual((item["material"], item["unit"], item["lot"], item["receipt"], int(item["used"])),
                         ("M", "码", "R1", str(self.lot.pk), 11))

    def test_remove_partial_trace_then_correct_quantity_without_inventing_a_reason(self):
        entry = self.entry(self.worker, self.url, 17)
        held = self.submit(dict(entry, usage_lot="R1", used=12))
        self.assertContains(held, "或将本栏全部留空")
        low = self.submit(dict(ReportEditor(held).values, usage_lot=""))
        self.assertContains(low, "低于合格品标准用量")
        self.assertContains(low, 'name="usage_reason"')
        self.verify_counts()
        fixed = dict(ReportEditor(low).values, used=17)
        self.assertEqual(self.submit(fixed).status_code, 302)
        self.assertContains(self.submit(fixed), "本单已更新")
        self.verify_counts(17)
        record = self.order.steps.get(kind="report")
        self.assertNotIn("usage_reason", record.details)
        self.assertNotIn("usage_rows", record.details)

    def test_real_variance_accepts_a_written_reason_without_a_file_or_lot(self):
        held = self.submit(dict(self.entry(self.worker, self.url, 17), used=12))
        self.assertContains(held, "请核对数量，确有差异请填写原因再保存")
        self.verify_counts()
        reason = "模拟核对，实耗与标准不同"
        explained = dict(ReportEditor(held).values, usage_reason=reason)
        self.assertEqual(self.submit(explained).status_code, 302)
        self.assertContains(self.submit(explained), "本单已更新")
        self.verify_counts(17)
        row = self.order.steps.get(kind="report")
        self.assertEqual(row.details["usage_reason"], reason)
        self.assertNotIn("usage_rows", row.details)

    def test_rejected_original_retains_increment_and_allows_safe_return(self):
        data = self.entry(self.worker, self.url, 17)
        file = SimpleUploadedFile("qa-private.pdf", b"%PDF-1.4\n% fixture\n%%EOF")
        denied = self.worker.post(self.url, dict(data, attachment=file))
        self.assertContains(denied, "日报不接收附件，本次未保存")
        self.assertContains(denied, "日报不接收附件", count=1)
        self.assertContains(denied, "单据核对")
        self.assertNotContains(denied, file.name)
        self.assertNotContains(denied, 'type="file"')
        self.assertNotContains(denied, "tab=documents")
        self.assertContains(denied, f'href="{urlsplit(self.url).path}"')
        self.assertNotIn("Location", denied)
        self.verify_counts()
        tasks = self.worker.get(urlsplit(self.url).path)
        self.assertContains(tasks, self.order.number)
        held = ReportEditor(denied).values
        self.assertEqual((held["good"], held["bad"], held["used"]), ("17", "0", "17"))
        self.assertEqual(self.submit(held).status_code, 302)
        self.assertContains(self.submit(held), "本单已更新")
        self.verify_counts(17)
