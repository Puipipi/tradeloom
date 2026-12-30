from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse

from enterprise_portal.models import PortableCanvas
from enterprise_portal.testing import EmailVerifiedTestCase


class RelayR30CanvasUndoTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        role = Group.objects.create(name="企业老板")
        role.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        self.owner = User.objects.create_user(username="synthetic-r30", email="canvas@example.test")
        self.owner.groups.add(role)
        self.client.force_login(self.owner)

    def test_relay_r30_undo_restores_submitted_node_values_after_reopen(self):
        canvas = PortableCanvas.objects.create(owner=self.owner, title="Draft", graph={
            "nodes": [
                {"kind": "input", "title": "Input", "x": 0, "y": 0},
                {"kind": "review", "title": "Review", "x": 100, "y": 40, "description": "Keep this note"},
                {"kind": "output", "title": "Output", "x": 200, "y": 0},
            ],
            "edges": [[0, 1], [0, 2], [1, 2]],
        })
        url = reverse("enterprise-portable-canvas-detail", args=[canvas.pk])
        pane = reverse("enterprise-workbench-workflow-canvas") + f"?canvas={canvas.pk}"
        self.assertContains(self.client.get(url), 'value="remove-node:1"')
        # Drag and rename the middle node, then accidentally remove it in the same form.
        self.assertRedirects(self.client.post(url, {
            "title": "Draft", "revision": "1", "operation": "remove-node:1",
            "node_0": "Edited input", "node_1": "Check quantity", "x_1": "-23", "y_1": "118",
            "node_2": "Output",
        }), url)
        self.assertEqual(self.client.get(pane).context["graph"]["edges"], [[0, 1]])
        self.assertContains(self.client.get(url), 'value="undo-delete"')
        self.assertRedirects(self.client.post(url, {
            "title": "Draft", "revision": "2", "operation": "undo-delete",
            "node_0": "Edited input", "node_1": "Final output", "x_1": "240",
        }), url)
        restored = self.client.get(pane).context["graph"]
        self.assertEqual(restored["nodes"][1], {
            "kind": "review", "title": "Check quantity", "x": -23, "y": 118, "description": "Keep this note",
        })
        self.assertEqual(restored["nodes"][0]["title"], "Edited input")
        self.assertEqual((restored["nodes"][2]["title"], restored["nodes"][2]["x"]), ("Final output", 240))
        self.assertEqual(restored["edges"], canvas.graph["edges"])
        self.assertNotContains(self.client.get(url), 'value="undo-delete"')
