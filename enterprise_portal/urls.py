from django.urls import path

from . import portable_canvas, source_fields, views, workbooks
from . import owner_dns_monitor_views
from . import owner_mailbox_monitor_views
from . import owner_sitemap_monitor_views

urlpatterns = [
    path("workbench/panes/sources/", workbooks.workbook_list, {"embedded": True}, name="enterprise-workbench-sources"),
    path("workbench/panes/sources/<uuid:import_id>/", source_fields.source_detail, name="enterprise-workbench-source-detail"),
    path("workbench/panes/run-reference/", workbooks.workbook_list, {"embedded": True, "reference": True},
         name="enterprise-workbench-run-reference"),
    path("workbench/panes/run-reference/<uuid:import_id>/", workbooks.workbook_detail,
         {"embedded": True, "reference": True}, name="enterprise-workbench-run-reference-detail"),
    path("workbench/panes/workflow-canvas/", portable_canvas.workbench_canvas, name="enterprise-workbench-workflow-canvas"),
    path("workbooks/", workbooks.workbook_list, name="enterprise-workbooks"),
    path("workbooks/<uuid:import_id>/", workbooks.workbook_detail, name="enterprise-workbook-detail"),
    path("workbooks/<uuid:import_id>/download/", workbooks.workbook_download, name="enterprise-workbook-download"),
    path("capabilities/", views.capabilities, name="enterprise-capabilities"),
    path("workbench/assistant-scope/", views.assistant_scope, name="enterprise-assistant-scope"),
    path("workbench/assistant/dns-monitors/", owner_dns_monitor_views.monitors, name="enterprise-owner-dns-monitors"),
    path("workbench/assistant/dns-monitors/register/", owner_dns_monitor_views.register_monitor,
         name="enterprise-owner-dns-monitor-register"),
    path("workbench/assistant/dns-monitors/<str:monitor_id>/check/", owner_dns_monitor_views.check_monitor,
         name="enterprise-owner-dns-monitor-check"),
    path("workbench/assistant/dns-monitors/<str:monitor_id>/rebind/", owner_dns_monitor_views.rebind_monitor,
         name="enterprise-owner-dns-monitor-rebind"),
    path("workbench/assistant/sitemap-monitors/", owner_sitemap_monitor_views.monitors,
         name="enterprise-owner-sitemap-monitors"),
    path("workbench/assistant/sitemap-monitors/register/", owner_sitemap_monitor_views.register_monitor,
         name="enterprise-owner-sitemap-monitor-register"),
    path("workbench/assistant/sitemap-monitors/<str:monitor_id>/check/", owner_sitemap_monitor_views.check_monitor,
         name="enterprise-owner-sitemap-monitor-check"),
    path("workbench/assistant/sitemap-monitors/<str:monitor_id>/rebind/", owner_sitemap_monitor_views.rebind_monitor,
         name="enterprise-owner-sitemap-monitor-rebind"),
    path("workbench/assistant/mailbox-monitor/", owner_mailbox_monitor_views.status,
         name="enterprise-owner-mailbox-monitor-status"),
    path("workbench/assistant/mailbox-monitor/bind/", owner_mailbox_monitor_views.bind,
         name="enterprise-owner-mailbox-monitor-bind"),
    path("workbench/assistant/mailbox-monitor/<str:monitor_id>/check/", owner_mailbox_monitor_views.check_monitor,
         name="enterprise-owner-mailbox-monitor-check"),
    path("workbench/assistant/mailbox-monitor/<str:monitor_id>/disconnect/",
         owner_mailbox_monitor_views.disconnect_monitor,
         name="enterprise-owner-mailbox-monitor-disconnect"),
    path("portable-canvas/", portable_canvas.canvas_list, name="enterprise-portable-canvas"),
    path("portable-canvas/<uuid:canvas_id>/export/", portable_canvas.canvas_export, name="enterprise-portable-canvas-export"),
    path("portable-canvas/<uuid:canvas_id>/", portable_canvas.canvas_detail, name="enterprise-portable-canvas-detail"),
]
