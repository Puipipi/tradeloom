from types import SimpleNamespace
from unittest.mock import patch

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from enterprise_portal.console_views import _owner_monitor_suggestions, console


class OwnerMonitorSuggestionTests(SimpleTestCase):
    def test_only_current_actionable_persisted_monitor_state_is_projected(self):
        dns = SimpleNamespace(status="ready", revision=4)
        dns_events = [SimpleNamespace(revision=3, summary={"added": 99, "removed": 0}),
                      SimpleNamespace(revision=4, summary={"added": 2, "removed": 1})]
        sitemap = SimpleNamespace(status="ready", revision=8)
        sitemap_events = [SimpleNamespace(revision=8, summary={"added": 1, "modified": 0, "removed": 0},
                                          review_disposition="", review_task_state="")]
        mailbox = SimpleNamespace(status="new_messages", new_message_count=3, binding_id="synthetic-binding")
        suggestions = _owner_monitor_suggestions(
            dns, dns_events, sitemap, sitemap_events,
            {"pending": [], "pending_count": 0}, mailbox,
        )
        self.assertEqual([item["href"] for item in suggestions], [
            "#dns-monitor-title", "#sitemap-monitor-title", "#mailbox-monitor-title",
        ])
        self.assertIn("新增 2 条、移除 1 条", suggestions[0]["text"])
        self.assertIn("3 封新邮件", suggestions[2]["text"])
        self.assertNotIn("99", str(suggestions))

    def test_neutral_or_stale_states_do_not_produce_suggestions(self):
        dns = SimpleNamespace(status="ready", revision=2)
        stale_event = SimpleNamespace(revision=1, summary={"added": 1, "removed": 0})
        sitemap = SimpleNamespace(status="ready", revision=5)
        reviewed = SimpleNamespace(revision=5, summary={"added": 0, "modified": 0, "removed": 0},
                                   review_disposition="reviewed", review_task_state="")
        mailbox = SimpleNamespace(status="ready", new_message_count=0, binding_id="synthetic-binding")
        self.assertEqual(_owner_monitor_suggestions(
            dns, [stale_event], sitemap, [reviewed], {"pending": [], "pending_count": 0}, mailbox,
        ), [])

    def test_unavailability_and_pending_queue_use_existing_sections(self):
        suggestions = _owner_monitor_suggestions(
            SimpleNamespace(status="zone_changed"), [],
            SimpleNamespace(status="ready"), [], {"pending_count": 2},
            SimpleNamespace(status="unavailable", new_message_count=0, binding_id="synthetic-binding"),
        )
        self.assertEqual({item["href"] for item in suggestions}, {
            "#dns-monitor-title", "#sitemap-monitor-title", "#mailbox-monitor-title",
        })

    @patch("enterprise_portal.login_security.can_maintain", return_value=False)
    @patch("enterprise_portal.console_views.can_manage_registrars", return_value=False)
    @patch("enterprise_portal.email_login.is_verified_enterprise_session", return_value=True)
    @patch("enterprise_portal.owner_mailbox_monitor.projection", return_value=SimpleNamespace(
        status="new_messages", new_message_count=2, binding_id="synthetic-binding"))
    @patch("enterprise_portal.owner_sitemap_monitor.review_task_projection", return_value={"pending": [], "pending_count": 0})
    @patch("enterprise_portal.owner_sitemap_monitor.projection", return_value=(None, []))
    @patch("enterprise_portal.owner_dns_monitor.owner_projection", return_value=(
        SimpleNamespace(status="ready", revision=3),
        [SimpleNamespace(revision=3, summary={"added": 1, "removed": 0})],
    ))
    @patch("enterprise_portal.console_views.render")
    def test_console_only_adds_suggestions_for_verified_owner_operations(
            self, render_mock, _dns, _sitemap, _tasks, _mailbox, _verified, _registrars, _security):
        render_mock.return_value = HttpResponse("ok")

        class Groups:
            def filter(self, **kwargs):
                return SimpleNamespace(exists=lambda: False)

        user = SimpleNamespace(is_authenticated=True, is_active=True, is_staff=False, is_superuser=False,
                               groups=Groups(), get_username=lambda: "synthetic-owner")
        request = RequestFactory().get("/enterprise/console/panes/operations/")
        request.user = user
        request.session = {}
        with patch("enterprise_portal.console_views.is_enterprise_owner", return_value=True), \
             patch("enterprise_portal.console_views.can_use_server_operations", return_value=True):
            console(request, component="operations")
        context = render_mock.call_args.args[2]
        self.assertTrue(context["can_manage_dns_monitor"])
        self.assertEqual(len(context["owner_monitor_suggestions"]), 2)

        _dns.return_value = (None, [])
        _sitemap.return_value = (None, [])
        _mailbox.return_value = None
        request = RequestFactory().get(
            "/enterprise/console/panes/operations/?dns_monitor_result=checked&sitemap_result=checked&mailbox_result=checked"
        )
        request.user = user
        request.session = {}
        with patch("enterprise_portal.console_views.is_enterprise_owner", return_value=True), \
             patch("enterprise_portal.console_views.can_use_server_operations", return_value=True):
            console(request, component="operations")
        context = render_mock.call_args.args[2]
        self.assertEqual(context["owner_monitor_suggestions"], [])

        request.session = {"_tradeloom_local_console": True}
        # The verified-session helper denies local-console sessions; neither owner state nor URL parameters
        # can manufacture monitor suggestions without the verified session.
        with patch("enterprise_portal.console_views.is_enterprise_owner", return_value=True), \
             patch("enterprise_portal.console_views.can_use_server_operations", return_value=True), \
             patch("enterprise_portal.email_login.is_verified_enterprise_session", return_value=False):
            console(request, component="operations")
        context = render_mock.call_args.args[2]
        self.assertFalse(context["can_manage_dns_monitor"])
        self.assertEqual(context["owner_monitor_suggestions"], [])

    def test_template_renders_suggestions_as_links_to_existing_sections(self):
        html = render_to_string("enterprise_portal/console.html", {
            "component": "operations", "owner_monitor_suggestions": [{
                "title": "查看新邮件", "text": "最近一次手动检查发现 2 封新邮件。",
                "href": "#mailbox-monitor-title",
            }],
        })
        self.assertIn("监控建议", html)
        self.assertIn('href="#mailbox-monitor-title"', html)
