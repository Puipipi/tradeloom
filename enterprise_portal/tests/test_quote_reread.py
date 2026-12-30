"""PZ34. Two successive reads, then regular owner form submissions."""
from html import unescape
import re
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import QuoteWorkingCopy
from enterprise_portal.owner_quotes import create_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_quotes as existing


class QuoteRereadTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(existing.OwnerQuoteTests.setUpTestData.__func__)
    verified_client = existing.OwnerQuoteTests.verified_client
    payload = existing.OwnerQuoteTests.payload
    post = staticmethod(existing.OwnerQuoteTests.post)

    def setUp(self):
        self.client, _ = self.verified_client(self.owner)
        self.url = reverse("enterprise-owner-quote-drafts")
        self.values = self.payload(
            item_label="样带 <A> & B", cost_1="2.00", margin_1="0",
            quantity_2="20", cost_2="3.00", margin_2="0",
            quantity_3="40", cost_3="4.00", margin_3="0",
        )
        self.draft, _, _ = create_quote(self.owner, self.values, uuid4().hex)
        self.first, self.old = self.form(), self.form()
        self.assertNotEqual(self.first["request_key"], self.old["request_key"])
        self.assertEqual(self.old["expected_revision"], "1")
        self.old.update(cost_1="2.75", basis_evidence="提议 <保留> & 说明\n第二行")
        self.delete = dict(quantity_2="", cost_2="", margin_2="")

    def fields(self, html):
        pairs = re.findall(r'<input [^>]*?name="([^"]+)"[^>]*?value="([^"]*)"', html)
        result = {name: unescape(value) for name, value in pairs}
        result["basis_evidence"] = unescape(re.search(r'<textarea name="basis_evidence"[^>]*>(.*?)</textarea>',
                                                      html, re.S)[1])
        return result

    def form(self, page=None):
        if page is None:
            page = self.client.get(self.url, {"draft": self.draft.pk})
        blocks = re.findall(r"<form\b.*?</form>", page.content.decode(), re.S)
        form, = [b for b in blocks if 'name="action" value="revise"' in b]
        result = self.fields(form)
        self.assertEqual(result["draft_id"], str(self.draft.pk))
        self.assertTrue(self.values.keys() <= result.keys())
        return result

    def save(self, fields, **changes):
        response = self.post(self.client, {**fields, **changes})
        self.assertEqual(response.status_code, 302)
        return self.client.get(response["Location"])

    def keep(self, fields, version):
        response = self.post(self.client, {**fields, "action": "keep_input"})
        self.assertEqual(response.json(), {"version": version})
        return QuoteWorkingCopy.objects.get(owner=self.owner, key=fields["request_key"])

    def snapshots(self):
        return list(self.draft.revisions.order_by("revision").values_list("snapshot", flat=True))

    def panel(self, page, visible):
        self.assertTrue(visible in page.content.decode(), f"Missing rendered comparison: {visible}")
        match = re.search(r'<section id="quote-reread"[^>]*>(.*?)</section>', page.content.decode(), re.S)
        self.assertIsNotNone(match, "Missing in-page quotation tier comparison")
        self.assertIn("重新打开不会自动带入下方输入", match[1])
        return match[1]

    def rows(self, panel, heading):
        groups = re.split(r"<h3>(.*?)</h3>", panel, flags=re.S)
        self.assertIn(heading, groups[1::2])
        body = groups[groups.index(heading) + 1]
        self.assertIn("样带 &lt;A&gt; &amp; B", body)
        self.assertIn("CNY", body)
        return [re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row)
                for row in re.findall(r"<tr>(.*?)</tr>", body.split("<tbody>")[1], re.S)]

    def review(self, page, proposed, status):
        self.assertEqual(page.status_code, status)
        self.assertIsNone(page.context["selected_revision"])
        self.assertFalse(page.context["can_handoff"])
        html = page.content.decode()
        self.assertNotIn('name="action" value="revise"', html)
        self.assertIn(f'?draft={self.draft.pk}">查看最新版本 2', html)
        disabled = html.split('<fieldset disabled class="owner-quote-form">')[1].split("</section>")[0]
        self.assertEqual(self.fields(disabled), {k: proposed[k] for k in self.values})
        self.assertIn("提议 &lt;保留&gt; &amp; 说明", disabled)
        self.assertEqual(self.draft.revisions.count(), 2)

    def test_delete_one_then_reject_older_form_and_compare_saved_rows(self):
        self.save(self.first, **self.delete)
        before = self.snapshots()
        stale = self.post(self.client, self.old)
        self.review(stale, self.old, 409)
        self.assertEqual(self.snapshots(), before)
        panel = self.panel(stale, "最新报价版本 2 · 2 档")
        previous = self.rows(panel, "原报价版本 1 · 3 档")
        current = self.rows(panel, "最新报价版本 2 · 2 档")
        self.assertEqual(previous[1], ["2", "20 卷", "3.00", "0", "60.00"])
        self.assertEqual([row[:2] for row in current], [["1", "10 卷"], ["2", "40 卷"]])
        self.assertIn("本次输入 · 已填写 3 档", panel)

    def test_equal_total_replacement_and_sparse_recovery(self):
        self.old.update(**self.delete, cost_5="1.25", quantity_4="  ")
        copy = self.keep(self.old, 1)
        self.save(self.first, quantity_2="30", cost_2="2.00")
        self.assertEqual([s["calculation"]["tiers"][1]["tier_total"] for s in self.snapshots()],
                         ["60.00", "60.00"])
        page = self.client.get(self.url, {"resume": copy.pk})
        self.review(page, self.old, 200)
        copy.refresh_from_db()
        self.assertEqual((copy.version, copy.base_revision, copy.fields), (1, 1, {k: self.old[k] for k in self.values}))
        panel = self.panel(page, "原报价版本 1 · 3 档")
        self.assertEqual(self.rows(panel, "原报价版本 1 · 3 档")[1], ["2", "20 卷", "3.00", "0", "60.00"])
        self.assertEqual(self.rows(panel, "最新报价版本 2 · 3 档")[1], ["2", "30 卷", "2.00", "0", "60.00"])
        self.assertIn("本次输入 · 已填写 3 档", panel)
        self.assertIn("含未填完整的档位", panel)

    def test_copy_version_conflict_is_distinct_from_a_saved_revision(self):
        copy = self.keep(self.first, 1)
        def reopen():
            return self.form(self.client.get(self.url, {"resume": copy.pk}))

        newer, older = reopen(), reopen()
        self.keep({**newer, **self.delete}, 2)
        older.update(cost_1="7.15")
        stale = self.post(self.client, older)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.form(stale)["cost_1"], "7.15")
        self.assertEqual(self.draft.revisions.count(), 1)
        self.assertEqual(reopen()["quantity_2"], "")
        panel = self.panel(stale, "最新暂存版本 2 · 已填写 2 档")
        self.assertIn("本页暂存版本 1", panel)
        self.assertIn(f'?resume={copy.pk}', panel)
        self.assertIn("报价版本 1", panel)
        self.assertNotIn("报价版本 2", panel)
        self.assertIn("本次输入 · 已填写 3 档", panel)
        rows = self.rows(panel, "最新暂存版本 2 · 已填写 2 档")
        self.assertEqual(rows, [["1", "10 卷", "2.00", "0"], ["3", "40 卷", "4.00", "0"]])

    def test_unknown_original_is_not_inferred_from_other_versions(self):
        self.save(self.first, **self.delete)
        stale = self.post(self.client, {**self.old, "expected_revision": "999"})
        self.review(stale, self.old, 409)
        panel = self.panel(stale, "无法核对原报价版本")
        self.assertNotIn("原报价版本 1", panel)
        self.assertEqual(len(self.rows(panel, "最新报价版本 2 · 2 档")), 2)

    def test_resume_uses_the_actual_base_after_two_revisions(self):
        copy = self.keep(self.old, 1)
        self.save(self.first, **self.delete)
        self.save(self.form(), quantity_2="50", cost_2="3.20")
        page = self.client.get(self.url, {"resume": copy.pk})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "查看最新版本 3")
        panel = self.panel(page, "最新报价版本 3 · 2 档")
        self.assertEqual(self.rows(panel, "原报价版本 1 · 3 档")[1][1], "20 卷")
        self.assertEqual(self.rows(panel, "最新报价版本 3 · 2 档")[1][1], "50 卷")
        self.assertNotIn("报价版本 2", panel)
        self.assertEqual(self.draft.revisions.count(), 3)

    def test_unrelated_copy_cannot_be_presented_as_the_current_quote(self):
        other, _, _ = create_quote(self.owner, self.values, uuid4().hex)
        copy = self.keep({**self.first, "draft_id": str(other.pk), "cost_3": "876.54"}, 1)
        page = self.post(self.client, {**self.old, "request_key": copy.key, "copy_version": "1"})
        self.assertEqual(page.status_code, 409)
        self.assertNotContains(page, 'id="quote-reread"', status_code=409)
        self.assertNotContains(page, "876.54", status_code=409)
        self.assertEqual(self.form(page)["cost_1"], "2.75")
        self.assertEqual(self.draft.revisions.count(), 1)

    def test_reopen_latest_and_manually_reenter_only_the_chosen_change(self):
        self.save(self.first, **self.delete)
        before = self.snapshots()
        stale = self.post(self.client, self.old)
        self.review(stale, self.old, 409)
        latest = self.form()
        self.assertEqual((latest["expected_revision"], latest["quantity_2"], latest["quantity_3"]), ("2", "40", ""))
        self.assertEqual(latest["cost_1"], "2.00")
        saved = self.save(latest, cost_1=self.old["cost_1"])
        self.assertEqual(self.form(saved)["expected_revision"], "3")
        self.assertNotContains(saved, 'id="quote-reread"')
        history = self.snapshots()
        self.assertEqual(history[:2], before)
        self.assertEqual([(t["quantity"], t["unit_cost"]) for t in history[2]["calculation"]["tiers"]],
                         [("10", "2.75"), ("40", "4.00")])
        original = self.client.get(self.url, {"draft": self.draft.pk, "revision": 1})
        self.assertEqual(original.context["selected_revision"].snapshot, before[0])
        self.assertNotContains(original, 'name="action" value="revise"')

    def test_stale_autosave_keeps_existing_copy_and_owner_scope(self):
        copy = self.keep(self.old, 1)
        self.save(self.first, **self.delete)
        retry = {**self.old, "copy_version": "1", "cost_1": "9.99", "action": "keep_input"}
        self.assertEqual(self.post(self.client, retry).status_code, 409)
        copy.refresh_from_db()
        self.assertEqual((copy.version, copy.fields["cost_1"]), (1, "2.75"))
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(self.url, {"resume": copy.pk}).status_code, 404)
        self.assertEqual(self.draft.revisions.count(), 2)
