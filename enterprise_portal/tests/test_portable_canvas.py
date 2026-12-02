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
        self.assertContains(initial, "未命名工作流（未保存）")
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

    def test_first_node_menu_creates_one_draft_with_initial_input(self):
        url = reverse("enterprise-workbench-workflow-canvas")
        self.authenticate(self.owner)
        initial = self.client.get(url)
        self.assertContains(initial, "添加内容节点")
        self.assertContains(initial, "添加方式节点")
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
