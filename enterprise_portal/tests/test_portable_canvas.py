import json

from django.contrib.auth.models import Group, Permission, User
from django.contrib.sessions.models import Session
from django.contrib.staticfiles import finders
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import PortableCanvas
from enterprise_portal.testing import EmailVerifiedTestCase


def desktop_document():
    return {
        "id": "synthetic-local-id",
        "version": 1,
        "title": "合成工作流",
        "source": "manual",
        "confirmed": True,
        "description": "C:/sensitive/path",
        "updatedAt": "2026-11-25T00:00:00.000Z",
        "nodes": [
            {"id": "local-input", "kind": "input", "title": "准备资料", "position": {"x": 40, "y": 60}},
            {"id": "local-agent", "kind": "agent", "title": "核对样品", "agent": "product",
             "model": {"provider": "synthetic-model", "model": "do-not-copy"},
             "instruction": "C:/sensitive/instruction"},
            {"id": "local-output", "kind": "output", "title": "完成报告"},
        ],
        "edges": [{"from": "local-input", "to": "local-agent"}, {"from": "local-agent", "to": "local-output"}],
    }


class PortableCanvasTests(EmailVerifiedTestCase):
    def setUp(self):
        self.url = reverse("enterprise-portable-canvas")
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        self.owner = User.objects.create_user(username="canvas-owner", email="canvas-owner@example.test")
        self.peer = User.objects.create_user(username="canvas-peer", email="canvas-peer@example.test")
        self.owner.groups.add(group)
        self.peer.groups.add(group)
        self.factory = User.objects.create_user(username="canvas-factory", email="canvas-factory@example.test")
        self.factory.groups.add(group, Group.objects.create(name="工厂登记员"))

    def authenticate(self, user):
        self.client.force_login(user)

    def upload(self, document):
        upload = SimpleUploadedFile("desktop.json", json.dumps(document).encode(), content_type="application/json")
        return self.client.post(self.url, {"definition": upload})

    def test_import_is_inert_and_private_and_edit_refuses_stale_revision(self):
        self.assertRedirects(self.client.get(self.url), f"/accounts/login/?next={self.url}", fetch_redirect_response=False)
        self.authenticate(self.owner)
        self.assertContains(self.client.get(reverse("enterprise-workflows")), self.url)
        imported = self.upload(desktop_document())
        self.assertEqual(imported.status_code, 302)
        canvas = PortableCanvas.objects.get()
        self.assertEqual(canvas.owner, self.owner)
        self.assertEqual(canvas.graph["edges"], [[0, 1], [1, 2]])
        self.assertEqual(canvas.graph["nodes"][0]["y"], 60)
        self.assertEqual(set(canvas.graph["nodes"][1]), {"kind", "title", "x", "y"})
        detail = imported["Location"]
        response = self.client.get(detail)
        self.assertContains(response, "准备资料")
        for forbidden in ("sensitive", "synthetic-model", "local-input", "synthetic-local-id"):
            self.assertNotContains(response, forbidden)
        edit = {"revision": "1", "title": "重新审阅", "node_0": "整理", "node_1": "核对", "node_2": "输出"}
        self.assertRedirects(self.client.post(detail, edit), detail)
        self.assertEqual(self.client.post(detail, edit).status_code, 409)
        self.assertContains(self.client.get(detail), "重新审阅")
        canvas.refresh_from_db()
        self.assertEqual(canvas.revision, 2)
        self.assertEqual(canvas.graph["nodes"][1]["title"], "核对")
        self.authenticate(self.peer)
        self.assertNotContains(self.client.get(self.url), "重新审阅")
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.post(detail, edit).status_code, 404)
        self.authenticate(self.factory)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.assertEqual(self.upload(desktop_document()).status_code, 403)

    def test_titles_keep_desktop_punctuation_and_render_as_plain_text(self):
        self.authenticate(self.owner)
        document = desktop_document()
        document["title"] = "\ufeffSample v1.2 / Review: R&D 🚚\xa0"
        document["nodes"][0]["title"] = "</script><b>example</b>"
        imported = self.upload(document)
        self.assertEqual(imported.status_code, 302)
        canvas = PortableCanvas.objects.get()
        self.assertEqual(canvas.title, "Sample v1.2 / Review: R&D 🚚")
        self.assertEqual(canvas.graph["nodes"][0]["title"], "</script><b>example</b>")
        response = self.client.get(imported["Location"])
        self.assertContains(response, "Sample v1.2 / Review: R&amp;D 🚚")
        self.assertContains(response, "&lt;/script&gt;&lt;b&gt;example&lt;/b&gt;")
        self.assertContains(response, r"\u003C/script\u003E\u003Cb\u003Eexample\u003C/b\u003E")
        self.assertNotContains(response, "</script><b>example</b>")

    def test_rejects_cycles_and_unusable_titles(self):
        self.authenticate(self.owner)
        broken = desktop_document()
        broken["edges"].append({"from": "local-output", "to": "local-input"})
        self.assertEqual(self.upload(broken).status_code, 400)
        for title in ("\ufeff\xa0", "path\x00control", "two\nlines", "🚚" * 40 + " ", "\ud800"):
            with self.subTest(title=title):
                broken = desktop_document()
                broken["nodes"][0]["title"] = title
                self.assertEqual(self.upload(broken).status_code, 400)
        self.assertFalse(PortableCanvas.objects.exists())
        valid = desktop_document()
        valid["title"] = "🚚" * 50
        valid["nodes"][0]["title"] = "🚚" * 40
        self.assertEqual(self.upload(valid).status_code, 302)

    def test_structural_updates_cas_and_export_scope(self):
        self.authenticate(self.owner)
        doc = desktop_document()
        doc["nodes"][1] = {"id": "local-agent", "kind": "review", "title": "检查"}
        imported = self.upload(doc)
        detail = imported["Location"]
        canvas = PortableCanvas.objects.get()
        export = reverse("enterprise-portable-canvas-export", args=[canvas.pk])

        def post(operation, **fields):
            canvas.refresh_from_db()
            data = {f"node_{index}": node["title"] for index, node in enumerate(canvas.graph["nodes"])}
            data.update({"revision": str(canvas.revision), "title": canvas.title, "operation": operation})
            data.update(fields)
            return self.client.post(detail, data)

        self.assertEqual(post("add-edge", edge_from="2", edge_to="0").status_code, 400)
        self.assertEqual(post("add-node", new_kind="review", new_title="人工核验").status_code, 302)
        self.assertEqual(post("save", revision="1").status_code, 409)
        self.assertEqual(post("add-edge", edge_from="2", edge_to="3", x_3="-120", y_3="300").status_code, 302)
        self.assertEqual(post("remove-edge:0:1").status_code, 302)
        self.assertEqual(post("remove-node:1").status_code, 302)
        saved = self.client.get(export)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved["Content-Disposition"].startswith("attachment"))
        output = saved.json()
        self.assertFalse(output["confirmed"])
        self.assertEqual(output["nodes"][2]["position"], {"x": -120, "y": 300})
        self.assertEqual(output["edges"], [{"from": "node-1", "to": "node-2"}])
        self.assertNotContains(saved, "local-agent")
        self.authenticate(self.peer)
        self.assertEqual(self.client.get(export).status_code, 404)
        self.assertEqual(self.client.post(detail, {"operation": "remove-node:1"}).status_code, 404)

        self.authenticate(self.owner)
        with_agent = self.upload(desktop_document())
        self.assertEqual(self.client.get(with_agent["Location"] + "export/").status_code, 404)

    def test_workbench_opens_owner_graph_and_creates_structural_draft(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.assertEqual(url, "/enterprise/workbench/panes/workflow-canvas/")
        self.authenticate(self.owner)
        initial = self.client.get(url)
        self.assertContains(initial, '<span>默认画布</span> <span class="wf-unsaved">未保存</span>', count=1)
        self.assertContains(initial, 'id="wf-create" method="post"', count=1)
        self.assertContains(initial, '<button class="tl-wf-new-workflow" type="submit" aria-label="新建工作流草稿" '
                            'title="新建工作流草稿"><span aria-hidden="true">+</span></button>', count=1, html=True)
        self.assertNotContains(initial, "data-rename-tab")
        self.assertContains(initial, "dsh-workflow.css")
        self.assertContains(initial, "workbench-workflow-canvas.js")
        self.assertEqual(initial.context["graph"]["nodes"], [{"kind": "input", "title": "输入", "x": 40, "y": 60}])
        self.assertFalse(PortableCanvas.objects.exists())
        for asset in ("dsh-workflow.css", "dsh-workflow-geometry.js", "workbench-workflow-canvas.js"):
            self.assertIsNotNone(finders.find(f"enterprise_portal/{asset}"))

        created = self.client.post(url, {"operation": "create"})
        draft = PortableCanvas.objects.get()
        self.assertRedirects(created, f"{url}?canvas={draft.pk}", fetch_redirect_response=False)
        self.assertEqual(draft.owner, self.owner)
        self.assertEqual(draft.graph, initial.context["graph"])
        saved = self.client.get(created.url)
        self.assertContains(saved, 'aria-label="已保存的工作流"')
        self.assertContains(saved, 'title="未命名工作流">未命名工作流</a>')
        self.assertContains(saved, 'data-rename-tab', count=1)
        self.assertNotContains(saved, 'wf-unsaved')
        self.assertEqual(self.upload(desktop_document()).status_code, 302)
        imported = PortableCanvas.objects.exclude(pk=draft.pk).get()
        read = self.client.get(url, {"canvas": imported.pk})
        self.assertContains(read, r"\u51c6\u5907\u8d44\u6599")
        self.assertContains(read, "合成工作流")
        self.assertContains(read, reverse("enterprise-portable-canvas-detail", args=[imported.pk]))
        self.assertEqual(read.context["graph"], imported.graph)
        self.assertNotContains(read, "sensitive")
        self.assertIn("no-store", read["Cache-Control"])
        self.assertEqual(self.client.get(url, {"canvas": "bad"}).status_code, 404)
        self.assertEqual(self.client.post(url, {"operation": "run"}).status_code, 404)

        self.authenticate(self.peer)
        self.assertNotContains(self.client.get(url), "合成工作流")
        self.assertEqual(self.client.get(url, {"canvas": imported.pk}).status_code, 404)

    def test_canvas_draft_list_is_unique_and_import_keeps_current_graph(self):
        self.authenticate(self.owner)
        url = reverse("enterprise-workbench-workflow-canvas")
        initial = self.client.get(url)
        created = self.client.post(url, {"operation": "create"})
        saved = self.client.get(created.url)
        original = PortableCanvas.objects.get(owner=self.owner)
        before = (original.title, original.graph, original.revision)

        result = self.upload(desktop_document())
        imported = PortableCanvas.objects.filter(owner=self.owner).exclude(pk=original.pk).get()
        self.assertRedirects(result, reverse("enterprise-portable-canvas-detail", args=[imported.pk]))
        loaded = self.client.get(url, {"canvas": imported.pk})
        self.assertEqual(loaded.context["graph"], imported.graph)
        self.assertEqual([node["kind"] for node in imported.graph["nodes"]], ["input", "agent", "output"])
        self.assertEqual(imported.graph["edges"], [[0, 1], [1, 2]])
        original.refresh_from_db()
        self.assertEqual((original.title, original.graph, original.revision), before)
        reopened = self.client.get(created.url)
        self.assertEqual(reopened.context["graph"], original.graph)

        for state, response in (("initial", initial), ("saved", saved), ("imported", loaded), ("reopened", reopened)):
            with self.subTest(state=state):
                self.assertContains(response, f'href="{self.url}"', count=1)
                menu = response.content.decode().partition('<details class="tl-wf-doc-menu">')[2].partition("</details>")[0]
                self.assertInHTML(f'<a href="{self.url}">导入或查看草稿</a>', menu, count=1)
                self.assertNotContains(response, "从工作流导入工具节点")

    def test_canvas_startup_retry_is_an_owner_checked_get_without_creating_a_draft(self):
        self.authenticate(self.owner)
        route = reverse("enterprise-workbench-workflow-canvas")
        empty = self.client.get(route)
        self.assertContains(empty, '<main class="tl-wf" inert')
        self.assertContains(empty, f'<a href="{route}">重新打开画布</a>')
        self.assertFalse(PortableCanvas.objects.exists())

        draft = PortableCanvas.objects.create(owner=self.owner, title="A", graph=empty.context["graph"])
        retry = f"{route}?canvas={draft.pk}"
        self.assertContains(self.client.get(route), f'<a href="{retry}">重新打开画布</a>')
        PortableCanvas.objects.create(owner=self.owner, title="B", graph=empty.context["graph"])
        self.assertEqual(self.client.get(retry).context["canvas"].pk, draft.pk)
        self.assertEqual(PortableCanvas.objects.count(), 2)
        self.authenticate(self.peer)
        self.assertEqual(self.client.get(retry).status_code, 404)
        self.authenticate(self.factory)
        self.assertEqual(self.client.get(retry).status_code, 403)

    def test_older_tabs_open_using_the_existing_desktop_address(self):
        self.authenticate(self.owner)
        pane = reverse("enterprise-workbench-workflow-canvas")
        graph = self.client.get(pane).context["graph"]
        PortableCanvas.objects.bulk_create([
            PortableCanvas(owner=self.owner, title=f"画布{i:02}", graph=graph) for i in range(61)
        ])
        other = PortableCanvas.objects.create(owner=self.peer, title="另一账号的草稿", graph=graph)
        PortableCanvas.objects.update(updated_at=timezone.now())
        ids = list(PortableCanvas.objects.filter(owner=self.owner).order_by("pk").values_list("pk", flat=True))
        for index, offset in [(None, 0), (30, 30), (60, 60), (59, 30), (29, 0)]:
            page = self.client.get(pane, {"canvas": ids[index]} if index is not None else {})
            self.assertEqual([t.pk for t in page.context["tabs"]], ids[offset:offset+30])
            self.assertNotContains(page, str(other.pk))
            self.assertNotContains(page, other.title)
            self.assertEqual(page.context["canvas"].pk, ids[index or 0])
            if offset:
                self.assertContains(page, f'href="?canvas={ids[offset-1]}" title="打开上一组工作流"')
            else:
                self.assertIsNone(page.context["newer"])
            if offset < 60:
                self.assertContains(page, f'href="?canvas={ids[offset+30]}" title="打开下一组工作流"')
            else:
                self.assertIsNone(page.context["older"])

    def test_first_node_menu_creates_one_draft_with_initial_input(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.authenticate(self.owner)
        initial = self.client.get(url)
        self.assertContains(initial, "添加内容节点")
        self.assertContains(initial, "添加方式节点")
        self.assertContains(initial, 'name="operation" value="create"', count=1)
        self.assertContains(initial, 'form="wf-create" name="kind"', count=3)
        self.assertNotContains(initial, "保存当前空白草稿")
        self.assertContains(initial, "画布旁的「＋」")
        self.assertNotContains(initial, "data-project-folder-pick")
        for kind in ("input", "output", "review"):
            self.assertContains(initial, f'name="kind" value="{kind}"')
        self.assertFalse(PortableCanvas.objects.exists())

        rejected = self.client.post(url, {"operation": "create", "kind": "agent"})
        self.assertEqual(rejected.status_code, 400)
        self.assertFalse(PortableCanvas.objects.exists())

        submitted = self.client.post(url, {"operation": "create", "kind": "review"})
        draft = PortableCanvas.objects.get()
        self.assertRedirects(submitted, f"{url}?canvas={draft.pk}", fetch_redirect_response=False)
        self.assertEqual(draft.owner, self.owner)
        self.assertEqual(draft.title, "未命名工作流")
        self.assertEqual(draft.revision, 1)
        self.assertEqual(draft.graph["nodes"], [
            {"kind": "input", "title": "输入", "x": 40, "y": 60},
            {"kind": "review", "title": "人工确认", "x": 40, "y": 190},
        ])
        self.assertEqual(draft.graph["edges"], [])
        saved = self.client.get(submitted["Location"])
        self.assertNotContains(saved, "未命名工作流（未保存）")
        self.assertContains(saved, 'data-add-node="review"')
        self.assertNotContains(saved, "data-create-with-node")
        self.assertContains(saved, "data-project-folder-pick", count=1)
        self.assertNotContains(saved, "画布旁的「＋」")

    def test_review_template_creates_independent_owner_drafts_with_portable_review(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.authenticate(self.owner)
        self.client.post(url, {"operation": "create"})
        original = PortableCanvas.objects.get()
        self.assertEqual(original.graph, {"nodes": [{"kind": "input", "title": "输入", "x": 40, "y": 60}], "edges": []})
        PortableCanvas.objects.create(owner=self.peer, title="人工核对交付", graph=original.graph)
        before = list(PortableCanvas.objects.order_by("pk").values())
        self.client.get(url)
        client = Client(enforce_csrf_checks=True)
        client.cookies.update(self.client.cookies)
        post = {"operation": "create", "template": "review", "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        created = client.post(url, post)
        draft = PortableCanvas.objects.filter(owner=self.owner).exclude(pk=original.pk).get()
        self.assertEqual(draft.title, "人工核对交付")
        selected = f"{url}?canvas={draft.pk}"
        self.assertRedirects(created, selected, fetch_redirect_response=False)
        self.assertEqual(draft.revision, 1)
        self.assertIsNone(draft.deleted_parts)
        self.assertEqual(draft.graph, {
            "nodes": [
                {"kind": "input", "title": "待交付内容", "x": 40, "y": 60},
                {"kind": "review", "title": "人工核对", "x": 302, "y": 60,
                 "description": "检查交付内容，确认无误后再继续。"},
                {"kind": "output", "title": "交付结果", "x": 564, "y": 60},
            ],
            "edges": [[0, 1], [1, 2]],
        })
        page = client.get(selected)
        self.assertEqual(page.context["graph"], draft.graph)
        self.assertContains(page, 'form="wf-create" name="template" value="review"')
        self.assertContains(page, 'data-structure')
        self.assertContains(page, 'data-board')
        self.assertContains(page, 'id="wf-direction"')
        ticket = client.get(url, {"ticket": "1", "canvas": draft.pk, "revision": "1"}).json()
        self.assertEqual(ticket["nodes"][1]["description"], "检查交付内容，确认无误后再继续。")
        self.assertEqual(ticket["edges"], draft.graph["edges"])
        exported = client.get(reverse("enterprise-portable-canvas-export", args=[draft.pk])).json()
        self.assertFalse(exported["confirmed"])
        self.assertEqual([n["kind"] for n in exported["nodes"]], ["input", "review", "output"])
        self.assertEqual(exported["edges"], [{"from": "node-0", "to": "node-1"}, {"from": "node-1", "to": "node-2"}])
        again = client.post(url, post)
        second = PortableCanvas.objects.exclude(pk=draft.pk).get(owner=self.owner, title=draft.title)
        self.assertRedirects(again, f"{url}?canvas={second.pk}", fetch_redirect_response=False)
        self.assertEqual(second.graph, draft.graph)
        self.assertEqual(list(PortableCanvas.objects.exclude(pk__in=[draft.pk, second.pk]).order_by("pk").values()), before)
        self.assertEqual(self.client.post(selected, {
            "operation": "edit-node", "change": "rename", "index": "1", "node_title": "再次核对", "revision": "1",
        }).status_code, 200)
        draft.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(draft.revision, 2)
        self.assertEqual(draft.graph["nodes"][1]["title"], "再次核对")
        self.assertEqual(draft.graph["nodes"][1]["description"], ticket["nodes"][1]["description"])
        self.assertEqual(second.graph["nodes"][1]["title"], "人工核对")
        self.authenticate(self.peer)
        self.assertEqual(self.client.get(selected).status_code, 404)

    def test_review_template_rejects_unknown_repeated_and_mixed_fields_without_mutation(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.authenticate(self.owner)
        self.client.post(url, {"operation": "create", "kind": "review"})
        existing = PortableCanvas.objects.get()
        snapshot = list(PortableCanvas.objects.values())
        post = {"operation": "create", "template": "review"}
        for extra in (
            {"template": ""}, {"template": "manual-review-delivery"}, {"template": "Review"},
            {"template": ["review", "review"]}, {"template": ["unsupported", "review"]},
            {"operation": ["create", "create"]}, {"operation": "edit-graph"}, {"kind": "review"},
            {"kind": ""}, {"csrfmiddlewaretoken": ["a", "b"]}, {"revision": "1"}, {"title": "自定义"}, {"owner": str(self.peer.pk)},
            {"graph": "{}"}, {"template": SimpleUploadedFile("name.txt", b"review")},
            {"definition": SimpleUploadedFile("graph.json", b"{}")},
        ):
            with self.subTest(fields=extra):
                self.assertEqual(self.client.post(url, {**post, **extra}).status_code, 400)
        for path, fields in (
            (url, {"template": "review"}), (url + "?template=review", {"operation": "create"}),
            (f"{url}?canvas={existing.pk}", post),
            (f"{url}?canvas={existing.pk}", {**post, "operation": "rename-canvas", "title": "拒绝", "revision": "1"}),
        ):
            with self.subTest(path=path, fields=fields):
                self.assertEqual(self.client.post(path, fields).status_code, 400)
        self.assertEqual(list(PortableCanvas.objects.values()), snapshot)

    def test_review_template_requires_existing_workbench_permissions_and_csrf(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        post = {"operation": "create", "template": "review"}
        self.assertEqual(self.client.post(url, post).status_code, 302)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.post(url, post).status_code, 302)
        self.authenticate(self.factory)
        self.assertEqual(self.client.post(url, post).status_code, 403)
        self.authenticate(self.owner)
        csrf = Client(enforce_csrf_checks=True)
        csrf.cookies.update(self.client.cookies)
        self.assertEqual(csrf.post(url, post).status_code, 403)
        self.assertFalse(PortableCanvas.objects.exists())

    def test_workflow_ticket_requires_current_owner_revision_and_keeps_node_description(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.assertEqual(self.client.get(url, {"ticket": "draft"}).status_code, 302)
        self.authenticate(self.owner)
        initial_ticket = self.client.get(url, {"ticket": "draft"})
        self.assertEqual(initial_ticket.json(), {
            "title": "未命名工作流",
            "nodes": [{"kind": "input", "title": "输入", "description": ""}],
            "edges": [],
        })
        self.assertIn("no-store", initial_ticket["Cache-Control"])
        self.assertFalse(PortableCanvas.objects.exists())
        self.client.post(url, {"operation": "create", "kind": "review"})
        draft = PortableCanvas.objects.get()
        selected = f"{url}?canvas={draft.pk}"
        self.assertContains(self.client.get(selected), 'data-workflow-start hidden')
        edit = {"operation": "edit-node", "change": "rename", "index": "1", "revision": "1", "node_title": "检查"}
        self.assertEqual(self.client.post(selected, {**edit, "description": "😀" * 251}).status_code, 400)
        self.assertEqual(self.client.post(selected, {**edit, "description": "核对样品。\r\n再记录结果。"}).status_code, 200)
        self.assertEqual(self.client.post(selected, {
            "operation": "edit-graph", "change": "arrange", "revision": "2",
        }).status_code, 200)
        query = {"ticket": "1", "canvas": draft.pk, "revision": "3"}
        self.assertEqual(self.client.get(url, {**query, "revision": "2"}).status_code, 409)
        self.assertEqual(self.client.get(url, {**query, "sessionId": "other"}).status_code, 404)
        self.assertEqual(self.client.get(url, query).json()["nodes"][1], {
            "kind": "review", "title": "检查", "description": "核对样品。\n再记录结果。",
        })
        editor = self.client.get(url, {"canvas": draft.pk, "node": 1, "revision": "3"})
        self.assertContains(editor, "核对样品。")
        self.assertEqual(self.client.post(selected, {"operation": "run", "revision": "3"}).status_code, 404)
        self.authenticate(self.peer)
        self.assertEqual(self.client.get(url, query).status_code, 404)
        self.authenticate(self.factory)
        self.assertEqual(self.client.get(url, query).status_code, 403)

    def test_workbench_requires_verified_current_owner_and_csrf(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.assertEqual(self.client.get(url).status_code, 302)
        client = Client()
        client.force_login(self.owner)
        self.assertEqual(client.get(url).status_code, 302)

        self.authenticate(self.factory)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"operation": "create"}).status_code, 403)

        self.authenticate(self.owner)
        self.assertEqual(self.client.get(url).status_code, 200)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies.update(self.client.cookies)
        self.assertEqual(csrf_client.post(url, {"operation": "create"}).status_code, 403)
        self.assertEqual(csrf_client.post(url, {"operation": "create", "kind": "output"}).status_code, 403)

        Session.objects.filter(session_key=self.client.session.session_key).update(expire_date=timezone.now())
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertFalse(PortableCanvas.objects.exists())

    def test_workbench_node_editor_requires_current_owner_and_exposes_one_node(self):
        self.authenticate(self.owner)
        self.assertEqual(self.upload(desktop_document()).status_code, 302)
        canvas = PortableCanvas.objects.get()
        pane = reverse("enterprise-workbench-workflow-canvas")
        url = f"{pane}?canvas={canvas.pk}&node=1&revision=1"
        response = self.client.get(url)
        self.assertContains(response, 'value="核对样品"')
        self.assertNotContains(response, "准备资料")
        self.assertNotContains(response, 'data-remove-node disabled')
        self.assertEqual(self.client.get(url.replace("node=1", "node=3")).status_code, 404)
        self.assertEqual(self.client.get(url + "&unexpected=1").status_code, 404)
        PortableCanvas.objects.filter(pk=canvas.pk).update(revision=2)
        stale = self.client.get(url)
        self.assertContains(stale, "工作流已更新")
        self.assertContains(stale, 'data-remove-node disabled')
        self.assertNotContains(stale, "核对样品")
        self.authenticate(self.peer)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.authenticate(self.factory)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_workbench_saves_one_node_with_csrf_and_shared_revision(self):
        self.authenticate(self.owner)
        self.assertEqual(self.upload(desktop_document()).status_code, 302)
        canvas = PortableCanvas.objects.get()
        original_graph = canvas.graph
        pane = reverse("enterprise-workbench-workflow-canvas")
        url = f"{pane}?canvas={canvas.pk}"
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies.update(self.client.cookies)
        read = csrf_client.get(url)
        token = str(read.context["csrf_token"])
        self.assertContains(read, 'data-revision="1"')

        move = {"operation": "edit-node", "change": "move", "index": "0", "revision": "1", "x": "91", "y": "-24"}
        self.assertEqual(csrf_client.post(url, move).status_code, 403)
        self.assertEqual(csrf_client.post(pane, move, HTTP_X_CSRFTOKEN=token).status_code, 404)
        moved = csrf_client.post(url, move, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json(), {"revision": 2, "node": {**original_graph["nodes"][0], "x": 91, "y": -24}})
        self.assertEqual(csrf_client.post(url, move, HTTP_X_CSRFTOKEN=token).status_code, 409)
        self.assertEqual(csrf_client.post(url, {**move, "revision": "2", "x": "100001"},
                                          HTTP_X_CSRFTOKEN=token).status_code, 400)
        rename = {"operation": "edit-node", "change": "rename", "index": "0", "revision": "2",
                  "node_title": "新的节点名称"}
        self.assertEqual(csrf_client.post(url, {**rename, "node_title": "  "}, HTTP_X_CSRFTOKEN=token).status_code, 400)
        self.assertEqual(csrf_client.post(url, rename, HTTP_X_CSRFTOKEN=token).json()["revision"], 3)
        canvas.refresh_from_db()
        self.assertEqual(canvas.graph["nodes"][0], {"kind": "input", "title": "新的节点名称", "x": 91, "y": -24})
        self.assertEqual(canvas.graph["nodes"][1:], original_graph["nodes"][1:])
        self.assertEqual(canvas.graph["edges"], original_graph["edges"])
        self.assertEqual(canvas.title, "合成工作流")
        self.assertEqual(self.client.post(reverse("enterprise-portable-canvas-detail", args=[canvas.pk]),
                                          {"revision": "2"}).status_code, 409)

        self.authenticate(self.peer)
        self.assertEqual(self.client.post(url, {**rename, "revision": "3"}).status_code, 404)

    def test_workbench_renames_saved_tab_with_guarded_shared_revision(self):
        self.authenticate(self.owner)
        pane = reverse("enterprise-workbench-workflow-canvas")
        self.assertNotContains(self.client.get(pane), "data-rename-tab")
        self.assertEqual(self.upload(desktop_document()).status_code, 302)
        canvas = PortableCanvas.objects.get(owner=self.owner)
        url = f"{pane}?canvas={canvas.pk}"
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies.update(self.client.cookies)
        page = csrf_client.get(url)
        token = str(page.context["csrf_token"])
        self.assertContains(page, 'aria-keyshortcuts="F2"')
        rename = {"operation": "rename-canvas", "revision": str(canvas.revision), "title": "  新工作流名称  "}

        self.assertEqual(csrf_client.post(url, rename).status_code, 403)
        for invalid_title in ("  ", "工作流\n名称", "😀" * 51):
            with self.subTest(title=invalid_title):
                self.assertEqual(csrf_client.post(url, {**rename, "title": invalid_title},
                                                 HTTP_X_CSRFTOKEN=token).status_code, 400)
        saved = csrf_client.post(url, rename, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"revision": canvas.revision + 1, "title": "新工作流名称"})
        self.assertEqual(csrf_client.post(url, rename, HTTP_X_CSRFTOKEN=token).status_code, 409)
        reloaded = PortableCanvas.objects.get(pk=canvas.pk)
        self.assertEqual(reloaded.title, "新工作流名称")
        self.assertEqual(reloaded.graph, canvas.graph)
        self.assertContains(csrf_client.get(url), 'title="新工作流名称">新工作流名称</a>')

        self.authenticate(self.peer)
        self.assertEqual(self.client.post(url, {**rename, "revision": str(reloaded.revision)}).status_code, 404)

    def test_undo_delete_restores_edges_and_only_one_current_revision(self):
        self.authenticate(self.owner)
        detail = self.upload(desktop_document())["Location"]
        canvas = PortableCanvas.objects.get()
        url = reverse("enterprise-workbench-workflow-canvas") + f"?canvas={canvas.pk}"

        def edit(change, version, **data):
            return self.client.post(url, {"operation": "edit-graph", "change": change, "revision": version, **data})

        self.assertEqual(edit("undo-delete", 1).status_code, 400)
        removed = edit("remove-node", 1, index=1).json()
        self.assertEqual(removed["graph"]["edges"], [])
        self.assertNotIn("核对样品", json.dumps(removed, ensure_ascii=False))
        ticket = self.client.get(url, {"ticket": "1", "canvas": canvas.pk, "revision": 2}).json()
        self.assertEqual([node["title"] for node in ticket["nodes"]], ["准备资料", "完成报告"])
        self.assertContains(self.client.get(detail), "撤销删除")
        self.assertEqual(edit("undo-delete", 1).status_code, 409)
        self.authenticate(self.peer)
        self.assertEqual(edit("undo-delete", 2).status_code, 404)
        self.authenticate(self.owner)
        self.assertEqual(edit("undo-delete", 2).json()["graph"], canvas.graph)
        self.assertEqual(edit("undo-delete", 3).status_code, 400)
        self.assertNotContains(self.client.get(detail), "撤销删除")
        self.assertEqual(edit("remove-edge", 3, edge_from=1, edge_to=2).json()["graph"]["edges"], [[0, 1]])
        self.assertEqual(edit("undo-delete", 4).json()["graph"], canvas.graph)
        self.assertEqual(edit("remove-node", 5, index=1).status_code, 200)
        self.assertEqual(edit("arrange", 6).status_code, 200)
        self.assertEqual(edit("undo-delete", 7).status_code, 400)
        canvas.refresh_from_db()
        self.assertIsNone(canvas.deleted_parts)

    def test_undo_in_the_portal_preserves_other_node_edits(self):
        self.authenticate(self.owner)
        detail = self.upload(desktop_document())["Location"]
        self.assertRedirects(self.client.post(detail, {
            "operation": "remove-node:1", "revision": 1, "title": "交付核对",
            "node_0": "新名称", "node_1": "核对样品", "node_2": "完成报告",
        }), detail)
        self.assertRedirects(self.client.post(detail, {
            "operation": "undo-delete", "revision": 2, "title": "交付核对",
            "node_0": "新名称", "node_1": "更新报告", "x_1": "-23",
        }), detail)
        canvas = PortableCanvas.objects.get()
        self.assertEqual([n["title"] for n in canvas.graph["nodes"]], ["新名称", "核对样品", "更新报告"])
        self.assertEqual(canvas.graph["nodes"][2]["x"], -23)
        self.assertEqual(canvas.graph["edges"], [[0, 1], [1, 2]])
        self.assertIsNone(canvas.deleted_parts)

    def test_added_node_stays_clear_of_existing_nodes_after_move_and_reopen(self):
        self.authenticate(self.owner)
        pane = reverse("enterprise-workbench-workflow-canvas")
        for x, y in ((40, -70), (52, -75), (40, 99980)):
            with self.subTest(x=x, y=y):
                url = self.client.post(pane, {"operation": "create", "kind": "review"})["Location"]
                moves = [(1, x, y)]
                if y == 99980:
                    moves.insert(0, (0, 40, 99850))
                for revision, (index, left, top) in enumerate(moves, 1):
                    moved = self.client.post(url, {
                        "operation": "edit-node", "change": "move", "revision": revision,
                        "index": index, "x": left, "y": top,
                    })
                    self.assertEqual(moved.status_code, 200)
                previous = self.client.get(url).context["graph"]["nodes"]
                added = self.client.post(url, {
                    "operation": "edit-graph", "change": "add-node",
                    "revision": len(moves) + 1, "kind": "output",
                })
                self.assertEqual(added.status_code, 200)
                nodes = self.client.get(url).context["graph"]["nodes"]
                self.assertEqual(nodes, added.json()["graph"]["nodes"])
                self.assertEqual(nodes[:-1], previous)
                self.assertEqual(nodes[-1]["kind"], "output")
                self.assertLessEqual(abs(nodes[-1]["y"]), 100000)
                for other in previous:
                    self.assertTrue(abs(nodes[-1]["x"] - other["x"]) >= 190 or
                                    abs(nodes[-1]["y"] - other["y"]) >= 96, nodes)

    def test_workbench_edits_structure_with_guarded_shared_revision(self):
        self.authenticate(self.owner)
        pane = reverse("enterprise-workbench-workflow-canvas")
        url = self.client.post(pane, {"operation": "create"})["Location"]
        canvas = PortableCanvas.objects.get()
        read = self.client.get(url)
        self.assertContains(read, 'data-add-node="review"')
        self.assertContains(read, 'data-arrange')
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies.update(self.client.cookies)
        token = str(read.context["csrf_token"])

        def edit(change, revision, **values):
            return csrf_client.post(url, {"operation": "edit-graph", "change": change, "revision": revision, **values},
                                    HTTP_X_CSRFTOKEN=token)

        self.assertEqual(csrf_client.post(url, {"operation": "edit-graph", "change": "arrange", "revision": 1}).status_code, 403)
        self.assertEqual(edit("remove-node", 1, index=0).status_code, 400)
        self.assertEqual(edit("add-node", 1, kind="agent").status_code, 400)
        self.assertEqual(edit("add-node", 1, kind="review").json()["revision"], 2)
        self.assertEqual(edit("add-node", 2, kind="review").json()["revision"], 3)
        self.assertEqual(edit("add-node", 3, kind="output").json()["revision"], 4)
        self.assertEqual(edit("add-edge", 4, edge_from=0, edge_to=1).json()["graph"]["edges"], [[0, 1]])
        self.assertEqual(edit("add-edge", 4, edge_from=1, edge_to=2).status_code, 409)
        self.assertEqual(edit("add-edge", 5, edge_from=1, edge_to=2).json()["graph"]["edges"], [[0, 1], [1, 2]])
        for start, end in ((0, 1), (1, 1), (2, 1), (1, 0), (3, 1), (0, 9)):
            with self.subTest(start=start, end=end):
                self.assertEqual(edit("add-edge", 6, edge_from=start, edge_to=end).status_code, 400)
        arranged = edit("arrange", 6).json()["graph"]
        self.assertLess(arranged["nodes"][1]["x"], arranged["nodes"][2]["x"])
        self.assertEqual(edit("remove-edge", 7, edge_from=1, edge_to=2).json()["graph"]["edges"], [[0, 1]])
        self.assertEqual(edit("remove-edge", 8, edge_from=1, edge_to=2).status_code, 400)
        self.assertEqual(edit("remove-node", 8, index=1).json()["graph"]["edges"], [])
        canvas.refresh_from_db()
        self.assertEqual(self.client.get(url).context["graph"], canvas.graph)
        self.assertEqual(canvas.revision, 9)
        self.assertEqual([node["kind"] for node in canvas.graph["nodes"]], ["input", "review", "output"])

        self.authenticate(self.peer)
        self.assertEqual(self.client.post(url, {"operation": "edit-graph", "change": "arrange", "revision": 9}).status_code, 404)
