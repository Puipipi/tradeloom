"""A report is an increment. An order original is separately filed by the owner."""
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from django.core.files.uploadedfile import SimpleUploadedFile

from .test_report_retry_review import ReportEditor, ReportSetup


class FactoryReportContractTests(ReportSetup):
    filename = "qa-lot.pdf"
    reference = "A / lot QA-17"
    # The archive checks a PDF header and trailer. No rendered pages or external files.
    original = b"%PDF-1.4\n% synthetic intake QA-17\n%%EOF\n"
    corrected = b"%PDF-1.4\n% synthetic intake QA-17 revised\n%%EOF\n"

    def setUp(self):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()
        self.docs = self.step_url("documents")

    def post_form(self, fields):
        return self.worker.post(self.url, urlencode(fields), content_type="application/x-www-form-urlencoded",
                                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    def verify_totals(self, *pieces, originals=0):
        self.order.refresh_from_db()
        rows = self.order.steps.filter(kind="report").order_by("pk")
        self.assertEqual([(r.actor_id, r.details["plan"], int(r.details["good"])) for r in rows],
                         [(self.member.pk, str(self.fields["plan"]), n) for n in pieces])
        self.assertEqual(self.order.steps.filter(kind="attachment").count(), originals)
        self.assertEqual(self.order.revision, self.start + len(pieces) + originals)
        total = sum(pieces)
        for client, url in ((self.client, self.step_url("plan")), (self.client, self.owner_url), (self.worker, self.url)):
            page = client.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context["order"].pk, self.order.pk)
            stage = page.context["plans"][str(self.fields["plan"])]
            self.assertEqual((stage.done, stage.done_today, stage.left), (total, total, 100 - total))
            card = page.content.decode().split(f'id="operation-{stage.pk}"', 1)[1].split("</tr>", 1)[0]
            self.assertIn(f"<td>{total} / 100", card)
            if client is self.worker:
                self.assertNotContains(page, self.filename)
                self.assertNotContains(page, self.reference)

    def file(self, raw, *, version=None):
        return self.client.post(self.step_url("documents"), dict(
            action="file_original", category="来料检验", reference=self.reference, confirm_file="on",
            csrfmiddlewaretoken=self.csrf, revision=self.order.revision if version is None else version,
            attachment=SimpleUploadedFile(self.filename, raw, content_type="application/pdf"),
        ))

    def archive(self, raw, edition):
        response = self.file(raw)
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response.url)
        self.assertEqual(target.fragment, "originals")
        self.assertEqual(parse_qs(target.query)["order"], [str(self.order.pk)])
        self.order.refresh_from_db()
        row = self.order.steps.get(kind="attachment", details__edition=edition)
        self.assertEqual((row.actor_id, row.details["reference"], row.details["filename"]),
                         (self.owner.pk, self.reference, self.filename))
        listed = self.client.get(response.url)
        self.assertEqual(listed.context["originals"][0].pk, row.pk)
        return row.pk

    def verify_original(self, row_id, raw):
        result = self.client.get(f"{self.docs}&original={row_id}")
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result["Cache-Control"])
        self.assertIn(self.filename, result["Content-Disposition"])
        self.assertEqual(b"".join(result.streaming_content), raw)

    def test_partial_then_corrected_draft_after_archive_and_reconnect(self):
        partial = self.entry(self.worker, self.url, 17)
        receipt = self.post_form(partial)
        self.assertEqual(receipt.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(receipt.url).query)["order"], [str(self.order.pk)])
        self.assertContains(self.post_form(partial), "本单已更新")
        self.assertContains(self.worker.get(receipt.url), "已保存 · 生产日报", count=1)
        self.assertNotContains(self.worker.get(receipt.url), "已保存 · 生产日报")
        self.verify_totals(17)

        # Reject a quantity beyond the 83 still outstanding. Correct the draft, never the accepted row.
        excess = self.post_form(self.entry(self.worker, self.url, 90))
        self.assertEqual(excess.status_code, 200)
        self.assertContains(excess, "超过该工序剩余数量")
        draft = ReportEditor(excess).values
        self.assertEqual(draft["good"], "90")
        self.verify_totals(17)
        corrected = dict(draft, good=11, used=11)
        version = self.order.revision
        first = self.archive(self.original, 1)
        self.assertContains(self.file(self.original, version=version), "订单有新记录")
        self.assertContains(self.file(self.original), "无需重复归档")
        self.verify_original(first, self.original)
        self.verify_totals(17, originals=1)

        stale = self.post_form(corrected)
        self.assertContains(stale, "本单已更新")
        self.assertEqual(ReportEditor(stale).values["good"], "11")
        self.assertNotIn("revision", ReportEditor(stale).values)
        self.assertContains(self.post_form(ReportEditor(stale).values), "新增报工")
        checked = self.confirmed(stale)
        second = self.archive(self.corrected, 2)
        self.assertNotEqual(first, second)
        self.verify_original(first, self.original)
        self.verify_original(second, self.corrected)
        again = self.post_form(checked)
        self.assertContains(again, "本单已更新")
        self.verify_totals(17, originals=2)
        current = self.confirmed(again)
        saved = self.post_form(current)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(saved.url).query)["order"], [str(self.order.pk)])
        self.assertContains(self.post_form(current), "本单已更新")
        self.assertContains(self.worker.get(saved.url), "已保存 · 生产日报", count=1)
        self.assertNotContains(self.worker.get(saved.url), "已保存 · 生产日报")
        self.verify_totals(17, 11, originals=2)

    def test_original_identity_is_scoped_to_the_order_and_owner(self):
        first = self.archive(self.original, 1)
        self.order.number = "QA-ORDER-A"
        self.order.save(update_fields=["number"])
        previous = self.order
        self.prepare_reports()
        second = self.archive(self.corrected, 1)
        other = self.step_url("documents")
        self.order = previous
        self.assertNotEqual(first, second)
        self.verify_original(first, self.original)
        for url, key in ((other, first), (self.docs, second), (self.docs, self.fields["plan"])):
            self.assertEqual(self.client.get(f"{url}&original={key}").status_code, 404)
        self.assertEqual(self.worker.get(f"{self.docs}&original={first}").status_code, 403)
        worker_docs = self.url.replace("tab=report", "tab=documents")
        self.assertEqual(self.worker.get(f"{worker_docs}&original={first}").status_code, 403)
        foreign, _ = self.verified_client(self.other_owner)
        self.assertEqual(foreign.get(f"{self.docs}&original={first}").status_code, 404)
        self.verify_totals(originals=1)

    def test_quantity_and_original_must_not_be_partially_accepted(self):
        entry = self.entry(self.worker, self.url, 17)
        result = self.worker.post(self.url, dict(entry, attachment=SimpleUploadedFile(self.filename, self.original)))
        self.order.refresh_from_db()
        self.assertEqual((result.status_code, self.order.steps.filter(kind="report").count(),
                          self.order.steps.filter(kind="attachment").count(), self.order.revision - self.start),
                         (200, 0, 0, 0))
        self.assertContains(result, "日报不接收附件，本次未保存")
        self.assertNotIn("Location", result)
        self.assertNotContains(result, self.filename)
        self.assertEqual(ReportEditor(result).values["good"], "17")
        self.verify_totals()
        follow = self.post_form(ReportEditor(result).values)
        self.assertEqual(follow.status_code, 302)
        self.assertContains(self.post_form(entry), "本单已更新")
        self.verify_totals(17)

    def test_checked_retry_with_two_files_keeps_review_unchecked(self):
        stale, _ = self.interrupted()
        checked = dict(self.confirmed(stale), good=11, used=11)
        uploads = [SimpleUploadedFile(self.filename, raw) for raw in (self.original, self.corrected)]
        rejected = self.worker.post(self.url, dict(checked, attachment=uploads))
        self.order.refresh_from_db()
        self.assertEqual((rejected.status_code, self.order.steps.filter(kind="report").count(),
                          self.order.steps.filter(kind="attachment").count(), self.order.revision - self.start),
                         (200, 1, 0, 1))
        self.assertContains(rejected, "日报不接收附件，本次未保存")
        self.assertNotContains(rejected, self.filename)
        editor = ReportEditor(rejected)
        self.assertEqual(editor.values["good"], "11")
        self.assertNotIn("revision", editor.values)
        self.assertContains(self.post_form(editor.values), "新增报工")
        self.verify_totals(17)
        confirmed = self.confirmed(rejected)
        self.assertEqual(self.post_form(confirmed).status_code, 302)
        self.assertContains(self.post_form(confirmed), "本单已更新")
        self.verify_totals(17, 11)

    def test_mixed_file_never_displaces_stale_review_or_withdrawal(self):
        data = self.entry(self.worker, self.url, 17)
        self.assertEqual(self.post_form(data).status_code, 302)
        stale = self.worker.post(self.url, dict(data, attachment=SimpleUploadedFile(self.filename, self.original)))
        self.assertContains(stale, "本单已更新")
        self.assertNotContains(stale, "日报不接收附件")
        self.assertNotIn("revision", ReportEditor(stale).values)
        self.verify_totals(17)

        self.step("assign", member=self.member.username, duty="stock", method="分配")
        current = self.entry(self.worker, self.url, 11)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        denied = self.worker.post(self.url, dict(current, attachment=SimpleUploadedFile(self.filename, self.original)))
        self.assertContains(denied, "查看我的待办", status_code=403)
        for value in ("日报不接收附件", self.filename, self.fields["note"]):
            self.assertNotContains(denied, value, status_code=403)
        self.start += 2
        self.expect_reports(17)
        self.assertFalse(self.order.steps.filter(kind="attachment").exists())
