from django.urls import path

from . import portable_canvas, source_fields, views, workbooks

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
    path("portable-canvas/", portable_canvas.canvas_list, name="enterprise-portable-canvas"),
    path("portable-canvas/<uuid:canvas_id>/export/", portable_canvas.canvas_export, name="enterprise-portable-canvas-export"),
    path("portable-canvas/<uuid:canvas_id>/", portable_canvas.canvas_detail, name="enterprise-portable-canvas-detail"),
]
