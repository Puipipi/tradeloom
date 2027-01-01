"""Workflow tool review and owner-only receipt display. No tool execution."""
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.template.loader import render_to_string
from django.urls import reverse

from enterprise_portal.models import WorkflowToolRun
from enterprise_portal.testing import EmailVerifiedTestCase


class WorkflowToolSurfaceTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user("tool-owner")
        self.other = User.objects.create_user("tool-other")
        group, _ = Group.objects.get_or_create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner.groups.add(group)
        self.other.groups.add(group)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-workflow-tools")

    def test_instructions_preview_and_consent_gate_stay_separate(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "生成待核对方案")
        self.assertNotContains(page, "确认并运行一次")
        preview = render_to_string("enterprise_portal/workflow_tools.html", {
            "ticket": "synthetic", "rows": [{"label": "本次资料", "source": "样本"}],
            "tools": {"mail": True}, "planner": "本地指令规则",
        })
        self.assertIn("待确认 · 尚未运行", preview)
        self.assertIn('required name="buyer"', preview)
        self.assertIn('name="confirm" value="run"', preview)
        self.assertIn('name="mail"', preview)
        self.assertNotIn("生成待核对方案", preview)
        with patch("enterprise_portal.workflow_tools.execute_step") as execute:
            refused = self.client.post(self.url, {"action": "execute", "ticket": "invalid"})
            self.assertContains(refused, "方案已失效，请重新核对。", status_code=409)
            execute.assert_not_called()
        self.assertFalse(WorkflowToolRun.objects.exists())

    def test_personal_history_discloses_only_selected_owner_state(self):
        row = WorkflowToolRun.objects.create(owner=self.owner, planner="rules", tools=["order"],
            status="failed", results=[{"label": "订单", "error": "待核对", "summary": "样本中止"},
                                      {"label": "图表", "skipped": True}])
        page = self.client.get(self.url, {"run": row.pk})
        self.assertContains(page, 'data-tool-result="failed"')
        self.assertContains(page, 'data-tool-step="failed"')
        self.assertContains(page, 'data-tool-step="skipped"')
        self.assertContains(page, "历史快照")
        self.assertNotContains(page, "确认并运行一次")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url, {"run": row.pk}).status_code, 404)
        self.assertNotContains(self.client.get(self.url), str(row.pk))
        self.other.groups.clear()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(WorkflowToolRun.objects.count(), 1)
