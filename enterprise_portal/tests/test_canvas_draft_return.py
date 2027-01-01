"""PZ23 / PZ34. Sequential reads and rejected edits of one synthetic review plan."""
from html.parser import HTMLParser

from django.urls import reverse

from enterprise_portal.models import PortableCanvas
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import BusinessDispatch, EventLog, WorkflowStep, WorkflowTask
from . import test_portable_canvas as base


class Fields(HTMLParser):
    """Read the rendered edit controls, ignoring the token and all non-editable text."""
    def __init__(self, page):
        super().__init__()
        self.values = {}
        self.select = None
        self.feed(page.content.decode())

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        name = attr.get("name")
        if tag == "input" and name and name != "csrfmiddlewaretoken":
            self.values[name] = attr.get("value", "")
        if tag == "select":
            self.select = name
        if tag == "option" and self.select and ("selected" in attr or self.select not in self.values):
            self.values[self.select] = attr["value"]

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None


class CanvasDraftReturnTests(EmailVerifiedTestCase):
    def setUp(self):
        base.PortableCanvasTests.setUp(self)
        self.client.force_login(self.owner)
        self.second = EmailVerifiedClient()
        self.second.force_login(self.owner)
        self.pane = reverse("enterprise-workbench-workflow-canvas")
        create = self.client.post(self.pane, {"operation": "create", "template": "review"})
        self.canvas = PortableCanvas.objects.get()
        self.selected = f"{self.pane}?canvas={self.canvas.pk}"
        self.assertEqual(create["Location"], self.selected)
        self.url = reverse("enterprise-portable-canvas-detail", args=[self.canvas.pk])
        self.export = reverse("enterprise-portable-canvas-export", args=[self.canvas.pk])
        self.original = self.canvas.graph
        self.first = Fields(self.client.get(self.url)).values
        self.older = Fields(self.second.get(self.url)).values
        self.assertEqual(self.first, self.older)
        self.assertEqual(self.first["revision"], "1")

    def saved(self, revision, edges):
        self.canvas.refresh_from_db()
        self.assertEqual(self.canvas.revision, revision)
        self.assertEqual(self.canvas.graph["edges"], edges)
        check, = [n for n in self.canvas.graph["nodes"] if n["kind"] == "review"]
        self.assertTrue(check["description"])
        self.assertFalse(self.client.get(self.export).json()["confirmed"])
        for model in (BusinessDispatch, WorkflowStep, WorkflowTask, EventLog):
            self.assertFalse(model.objects.exists())

    def test_rejected_link_keeps_partial_input_for_explicit_correction(self):
        proposal = dict(self.first, title="待审草稿 <甲>", node_1='人工 "复核"', x_1="318",
                        edge_from="1", edge_to="2", new_kind="review", new_title="候选节点")
        rejected = self.client.post(self.url, dict(proposal, operation="add-edge"))
        self.assertEqual(rejected.status_code, 400)  # existing link
        self.saved(1, [[0, 1], [1, 2]])
        self.assertEqual(self.canvas.graph, self.original)
        self.assertEqual(rejected.context["canvas"].title, "人工核对交付")
        # A separate view reads only the saved plan. Returning to the rejected form keeps the edits.
        elsewhere = self.second.get(self.selected)
        self.assertEqual(elsewhere.context["graph"], self.original)
        self.assertNotContains(elsewhere, "待审草稿")
        retry = Fields(rejected).values
        self.assertEqual(retry, proposal, "Rejected link discarded the partially edited plan")
        self.assertContains(rejected, "未保存的输入", status_code=400)
        self.assertNotContains(rejected, "<甲>", status_code=400)
        self.assertContains(rejected, f'href="{self.selected}"', status_code=400)
        self.assertContains(rejected, 'href="#canvas-node-2"', status_code=400)
        retry.update(operation="save", title="复核版")
        self.assertRedirects(self.client.post(self.url, retry), self.url)
        self.saved(2, [[0, 1], [1, 2]])
        self.assertEqual(len(self.canvas.graph["nodes"]), 3)
        reopened = self.client.get(self.url)
        self.assertEqual(Fields(reopened).values["node_1"], proposal["node_1"])
        self.assertEqual(Fields(reopened).values["x_1"], "318")
        self.assertEqual(Fields(reopened).values["revision"], "2")
        self.assertNotContains(reopened, "未保存的输入")
        self.assertNotContains(reopened, "候选节点")

        # The form opened before the error still carries revision 1.
        old_form = dict(self.older, node_1="另一个窗口的意见", operation="save")
        conflict = self.second.post(self.url, old_form)
        self.assertEqual(conflict.status_code, 409)
        self.assertContains(conflict, "另一个窗口的意见", status_code=409)
        self.assertEqual(Fields(conflict).values, Fields(reopened).values)
        self.assertEqual(Fields(self.second.get(self.url)).values, Fields(reopened).values)
        self.saved(2, [[0, 1], [1, 2]])

    def test_leave_guard_distinguishes_rejected_conflicting_and_saved_edits(self):
        clean = self.client.get(self.url)
        self.assertContains(clean, 'id="portable-editor"')
        self.assertNotContains(clean, "data-pending")
        self.assertContains(clean, 'data-portable-leave href="' + reverse("enterprise-portable-canvas") + '"')
        self.assertContains(clean, 'data-portable-leave href="' + self.selected + '"')
        self.assertContains(clean, 'id="portable-question"')
        self.assertContains(clean, 'type="button" id="portable-stay"')
        self.assertContains(clean, 'id="portable-discard"')
        self.assertNotContains(clean, 'data-portable-leave href="#')
        self.assertNotContains(clean, 'data-portable-leave href="' + self.export + '"')
        self.assertNotContains(self.client.get(reverse("enterprise-portable-canvas")), 'id="portable-editor"')

        edit = dict(self.first, operation="save", title="合成修订", node_0="修订输入")
        invalid = self.client.post(self.url, dict(edit, x_0="100001"))
        self.assertContains(invalid, 'id="portable-editor" data-pending', status_code=400)
        self.assertContains(invalid, 'data-portable-leave href="' + self.url + '"', status_code=400)
        self.assertEqual(Fields(invalid).values["node_0"], edit["node_0"])
        self.assertEqual(Fields(self.second.get(self.url)).values, self.older)

        self.assertRedirects(self.client.post(self.url, edit), self.url)
        reopened = self.client.get(self.url)
        self.assertNotContains(reopened, "data-pending")
        saved = Fields(reopened).values
        self.assertEqual((saved["revision"], saved["title"], saved["node_0"]), ("2", "合成修订", "修订输入"))
        conflict = self.second.post(self.url, dict(self.older, title="较早版本的提议"))
        self.assertContains(conflict, 'id="portable-editor" data-pending', status_code=409)
        self.assertContains(conflict, "较早版本的提议", status_code=409)
        self.assertEqual(Fields(conflict).values, saved)
        self.assertEqual(Fields(self.client.get(self.url)).values, saved)

    def test_blank_node_stays_blank_and_cancel_reloads_only_saved_fields(self):
        proposed = dict(self.first, title="撤销这次输入", node_1="", x_2="100001", operation="remove-node:0")
        error = self.client.post(self.url, proposed)
        self.assertEqual(error.status_code, 400)
        self.saved(1, [[0, 1], [1, 2]])
        fields = Fields(error).values
        self.assertEqual(fields["node_1"], "", "Blank text was replaced by the stored title")
        self.assertEqual(fields["x_2"], "100001")
        self.assertContains(error, f'href="{self.url}">放弃本次输入，重新打开已保存版本', status_code=400)
        clean = self.client.get(self.url)
        self.assertEqual(Fields(clean).values, self.first)
        self.assertNotContains(clean, "撤销这次输入")
        self.assertEqual(self.canvas.graph, self.original)

    def test_stale_same_size_keeps_proposal_separate_from_current_controls(self):
        self.assertRedirects(self.client.post(self.url, dict(self.first, title="已修订", node_1="新版复核")), self.url)
        proposal = dict(self.older, title="旧窗口提议", node_1="原稿 <核对>", x_1="411", new_title="未加入",
                        operation="add-node", new_kind="review")
        conflict = self.second.post(self.url, proposal)
        self.assertEqual(conflict.status_code, 409)
        self.saved(2, [[0, 1], [1, 2]])
        current = Fields(conflict).values
        self.assertEqual(current, Fields(self.client.get(self.url)).values)
        self.assertEqual((current["revision"], current["node_1"], current["x_1"]), ("2", "新版复核", "302"))
        html = conflict.content.decode()
        self.assertTrue("旧窗口提议" in html, "The older proposal disappeared on conflict")
        self.assertIn("原稿 &lt;核对&gt;", html)
        self.assertNotIn("<核对>", html)
        self.assertIn("411", html)
        self.assertIn("未加入", html)
        self.assertIn("基于版本 1 的未保存输入", html)
        self.assertIn("已保存版本 2 · 3 个节点", html)
        self.assertIn("请逐项核对", html)
        self.assertNotContains(self.second.get(self.url), "旧窗口提议")

    def test_stale_delete_does_not_map_old_rows_by_shifted_position(self):
        self.assertRedirects(self.client.post(self.url, dict(self.first, operation="remove-node:0")), self.url)
        self.saved(2, [[0, 1]])
        old = dict(self.older, node_0="旧输入", node_1="待核对的中间行", node_2="旧末行", operation="remove-node:1")
        conflict = self.second.post(self.url, old)
        self.assertEqual(conflict.status_code, 409)
        self.saved(2, [[0, 1]])
        self.assertEqual(self.canvas.graph["nodes"][0]["kind"], "review")
        editable = Fields(conflict).values
        self.assertEqual((editable["node_0"], editable["node_1"]), ("人工核对", "交付结果"))
        self.assertNotIn("node_2", editable)
        html = conflict.content.decode()
        self.assertTrue("旧末行" in html, "Deleted-row conflict lost the older view")
        for text in ("旧输入", "待核对的中间行", "提交了 3 个节点", "已保存版本 2 · 2 个节点", "节点 3", "位置"):
            self.assertIn(text, html)
        self.assertContains(conflict, 'href="#canvas-node-1"', status_code=409)
        self.assertEqual(self.canvas.deleted_parts["index"], 0)
        self.assertTrue(self.second.get(self.selected + "&node=1&revision=1").context["stale"])

    def test_workbench_rejects_old_or_invalid_inputs_without_confirming(self):
        edit = dict(operation="edit-node", change="rename", revision="1", index="1",
                    node_title="  ", description="未提交的说明")
        self.assertEqual(self.client.post(self.selected, edit).status_code, 400)
        self.saved(1, [[0, 1], [1, 2]])
        other = self.client.post(self.pane, {"operation": "create"})["Location"]
        self.assertNotEqual(other, self.selected)
        self.assertNotContains(self.client.get(other), "未提交的说明")
        self.assertEqual(self.client.get(self.selected).context["graph"], self.original)
        fixed = self.client.post(self.selected, dict(edit, node_title="按清单复核"))
        self.assertEqual(fixed.json()["revision"], 2)
        self.assertEqual(self.second.post(self.selected, dict(edit, node_title="旧窗口覆盖")).status_code, 409)
        self.saved(2, [[0, 1], [1, 2]])
        reopened = self.client.get(self.selected + "&node=1&revision=2")
        self.assertContains(reopened, "按清单复核")
        self.assertContains(reopened, "未提交的说明")
        self.assertNotContains(reopened, "旧窗口覆盖")
        self.assertEqual(self.client.get(self.selected + "&ticket=1&revision=1").status_code, 409)
        preview = self.client.get(self.selected + "&ticket=1&revision=2").json()
        self.assertEqual(preview["nodes"][1]["kind"], "review")
        self.assertEqual(preview["edges"], self.original["edges"])
        self.saved(2, [[0, 1], [1, 2]])

    def test_missing_revision_cannot_rebind_a_partial_row_to_current(self):
        page = self.client.post(self.url, {"node_2": "旧末行", "title": "未标版", "operation": "save"})
        self.assertEqual(page.status_code, 409)
        self.assertEqual(Fields(page).values, self.first)
        self.saved(1, [[0, 1], [1, 2]])
        self.assertTrue("未保存输入（版本未知）" in page.content.decode(), "Unversioned submission lost")
        self.assertContains(page, "提交了 1 个节点", status_code=409)
        self.assertContains(page, "节点 3 · 旧末行", status_code=409)

    def test_foreign_view_cannot_recover_owner_values(self):
        self.second.force_login(self.peer)
        self.assertEqual(self.second.get(self.url).status_code, 404)
        self.assertEqual(self.second.post(self.url, dict(self.first, revision="0")).status_code, 404)
        self.assertEqual(self.second.get(self.selected).status_code, 404)
        self.saved(1, [[0, 1], [1, 2]])
