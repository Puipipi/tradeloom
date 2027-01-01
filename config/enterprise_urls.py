from __future__ import annotations

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.views import LogoutView
from django.urls import include, path, reverse_lazy
from django.views.generic import RedirectView

from enterprise_portal import business_workflows, customer_insights, customer_operations, views, workflow_creation, workflow_handoff
from enterprise_portal.business import (batch_confirm, batch_csv, batch_detail, batch_product_edit,
                                        batch_product_photo, owner_sku_fx_reference, product_detail,
                                        owner_market_trial_events, products_pane)
from enterprise_portal.business import read as business_read
from enterprise_portal.company_identity import connection_info
from enterprise_portal.connection_contract import CONNECTION_INFO_PATH
from enterprise_portal.customer_inquiry_reply import inquiry_reply
from enterprise_portal.email_login import sign_in
from enterprise_portal.trade_views import trade_page
from enterprise_portal.orders import erpnext_status, order_api, order_search
from enterprise_portal.bridge_views import bridge
from enterprise_portal.bridge_inbound_view import inbound
from enterprise_portal import erpnext_gateway
from enterprise_portal import prospecting as enterprise_prospecting
from enterprise_portal.owner_quote_views import owner_quote_drafts, owner_quote_market_start, owner_supplier_sourcing
from enterprise_portal.delivery_versions import download_version, preview_version, version_list
from enterprise_portal.trade import api as trade_api


def admin_login(request, extra_context=None):
    # AdminSite must never mint a password-only session through its own LoginView.
    from django.shortcuts import redirect
    from urllib.parse import urlencode
    return redirect("/accounts/login/?" + urlencode({"next": "/admin/"}))


admin.site.login = admin_login


urlpatterns = [
    path("", RedirectView.as_view(url=reverse_lazy("enterprise-home"), permanent=False)),
    path("accounts/login/", sign_in, name="login"),
    path("accounts/logout/", LogoutView.as_view(next_page=reverse_lazy("login")), name="logout"),
    path("admin/", admin.site.urls),
    path("enterprise/", views.home, name="enterprise-home"),
    path("enterprise/business/products/", business_read, {"kind": "products"}, name="enterprise-products"),
    path("enterprise/business/batches/<str:batch_id>/", batch_detail, name="enterprise-batch-detail"),
    path("enterprise/business/batches/<str:batch_id>/confirm/", batch_confirm, name="enterprise-batch-confirm"),
    path("enterprise/business/batches/<str:batch_id>/products/<str:product_id>/edit/", batch_product_edit,
         name="enterprise-batch-product-edit"),
    path("enterprise/business/batches/<str:batch_id>/products/<str:product_id>/photo/", batch_product_photo,
         name="enterprise-batch-product-photo"),
    path("enterprise/business/batches/<str:batch_id>/export.csv", batch_csv, name="enterprise-batch-csv"),
    path("enterprise/business/customers/", business_read, {"kind": "customers"}, name="enterprise-customers"),
    path("enterprise/business/quotations/", business_read, {"kind": "quotations"}, name="enterprise-quotations"),
    path("enterprise/business/quotation-drafts/", owner_quote_drafts, name="enterprise-owner-quote-drafts"),
    path("enterprise/business/quotation-sourcing/", owner_supplier_sourcing, name="enterprise-owner-quote-sourcing"),
    path("enterprise/business/quotation-sourcing/<uuid:sourcing_id>/", owner_supplier_sourcing,
         name="enterprise-owner-quote-sourcing-detail"),
    path("enterprise/business/quotation-drafts/from-trial/<str:trial_id>/", owner_quote_market_start,
         name="enterprise-owner-quote-market-start"),
    path("enterprise/business/market-trials/<str:trial_id>/customer-events/", owner_market_trial_events,
         name="enterprise-owner-market-trial-events"),
    path("enterprise/business/market-trials/<str:trial_id>/prospecting/", enterprise_prospecting.market_trial_search,
         name="enterprise-owner-market-trial-prospecting"),
    path("enterprise/business/orders/", order_search, name="enterprise-orders"),
    path("enterprise/business/api/orders", order_api, name="enterprise-orders-api"),
    path("enterprise/business/api/erpnext/records", erpnext_gateway.records, name="enterprise-erpnext-records"),
    path("enterprise/business/api/erpnext/record", erpnext_gateway.record, name="enterprise-erpnext-record"),
    path("enterprise/business/api/erpnext/po-drafts", erpnext_gateway.po_drafts, name="enterprise-erpnext-po-drafts"),
    path("enterprise/business/api/erpnext/po-drafts/<str:operation_id>", erpnext_gateway.po_draft_operation,
         name="enterprise-erpnext-po-draft-operation"),
    path("enterprise/business/prospecting/", enterprise_prospecting.discovery,
         name="enterprise-prospect-discovery"),
    path("enterprise/workbench/panes/trade-operations/", trade_page, {"part": "operations"}, name="enterprise-trade-operations"),
    path("enterprise/workbench/panes/trade-shipping/", trade_page, {"part": "shipping"}, name="enterprise-trade-shipping"),
    path("enterprise/workbench/panes/trade-tasks/", trade_page, {"part": "tasks"}, name="enterprise-trade-tasks"),
    path("enterprise/workbench/panes/overview/", views.workbench_overview, name="enterprise-workbench-overview"),
    path("enterprise/workbench/panes/orders/", order_search, {"embedded": True}, name="enterprise-workbench-orders"),
    path("enterprise/workbench/panes/erpnext-status/", erpnext_status, name="enterprise-erpnext-status"),
    path("enterprise/workbench/panes/erp/", bridge, name="enterprise-erp-bridge"),
    path("enterprise/workbench/panes/erp/inbound/", inbound, name="enterprise-erp-inbound"),
    path("enterprise/workbench/panes/products/", products_pane, name="enterprise-workbench-products"),
    path("enterprise/workbench/panes/products/fx-reference/", owner_sku_fx_reference,
         name="enterprise-workbench-products-fx-reference"),
    path("enterprise/workbench/panes/products/trade/state/", trade_api.state,
         name="enterprise-workbench-products-trade-state"),
    path("enterprise/workbench/panes/products/trade/sync/", trade_api.sync,
         name="enterprise-workbench-products-trade-sync"),
    path("enterprise/workbench/panes/products/<str:product_id>/", product_detail,
         name="enterprise-workbench-product-detail"),
    path("enterprise/workbench/panes/customers/", customer_insights.directory, name="enterprise-workbench-customers"),
    path("enterprise/workbench/panes/customers/candidates/", customer_operations.candidates,
         name="enterprise-workbench-customer-candidates"),
    path("enterprise/workbench/panes/customers/candidates/<str:candidate_id>/record/", customer_operations.record_event,
         name="enterprise-workbench-customer-record-event"),
    path("enterprise/workbench/panes/customers/candidates/<str:candidate_id>/alias/", customer_operations.resolve_alias,
         name="enterprise-workbench-customer-decide-alias"),
    path("enterprise/workbench/panes/customers/<str:customer_id>/followup/<str:action_id>/", customer_operations.update_followup,
         name="enterprise-workbench-customer-update-followup"),
    path("enterprise/workbench/panes/customers/<str:customer_id>/inquiries/<str:source>/reply/", inquiry_reply,
         name="enterprise-inquiry-reply"),
    path("enterprise/workbench/panes/customers/<str:customer_id>/", customer_operations.customer_detail,
         name="enterprise-workbench-customer-detail"),
    path("enterprise/workbench/panes/files/", version_list, {"pane": "files"}, name="enterprise-workbench-files"),
    path("enterprise/workbench/panes/deliverables/", version_list, {"pane": "deliverables"}, name="enterprise-workbench-deliverables"),
    path("enterprise/workbench/panes/workflow-plan/", workflow_creation.workflow_plan,
         name="enterprise-workbench-workflow-plan"),
    path("enterprise/workbench/panes/runs/", business_workflows.workbench_runs, name="enterprise-workbench-runs"),
    path("enterprise/workflow-handoff/", workflow_handoff.receive, name="enterprise-workflow-handoff-receive"),
    path("enterprise/workflows/<str:workflow_id>/handoff/", workflow_handoff.start, name="enterprise-workflow-handoff-start"),
    path("enterprise/business/batches/<str:batch_id>/create-workflow/", workflow_creation.create_from_batch,
         name="enterprise-create-from-batch"),
    path("enterprise/workflow-runs/", business_workflows.run_list, name="enterprise-workflow-runs"),
    path("enterprise/workflows/", business_workflows.workflow_list, name="enterprise-workflows"),
    path("enterprise/workflows/<str:workflow_id>/english-review/apply/",
         business_workflows.apply_workflow_english_review, name="enterprise-apply-english-review"),
    path("enterprise/workflows/<str:workflow_id>/english-review/<str:review_id>/submit/",
         business_workflows.submit_workflow_english_review, name="enterprise-submit-english-review"),
    path("enterprise/workflows/<str:workflow_id>/english-review/<str:review_id>/image/<str:task_file_id>/",
         business_workflows.preview_workflow_review_image, name="enterprise-review-image-preview"),
    path("enterprise/workflows/<str:workflow_id>/english-review/<str:review_id>/upload/",
         business_workflows.upload_workflow_review_image, name="enterprise-review-image-upload"),
    path("enterprise/workflows/<str:workflow_id>/english-review/<str:review_id>/upload/<str:upload_step_id>/",
         business_workflows.preview_workflow_review_upload, name="enterprise-review-image-upload-preview"),
    path("enterprise/workflows/<str:workflow_id>/dispatch-next/", business_workflows.dispatch_workflow_next,
         name="enterprise-dispatch-workflow-next"),
    path("enterprise/workflows/<str:workflow_id>/delivery/generate/", business_workflows.generate_workflow_delivery,
         name="enterprise-generate-workflow-delivery"),
    path("enterprise/workflows/<str:workflow_id>/complete/", business_workflows.complete_workflow_delivery,
         name="enterprise-complete-workflow-delivery"),
    path("enterprise/workflows/<str:workflow_id>/delivery/<str:step_id>/review/",
         business_workflows.review_workflow_delivery, name="enterprise-review-workflow-delivery"),
    path("enterprise/workflows/<str:workflow_id>/", business_workflows.workflow_detail, name="enterprise-workflow-detail"),
    path("enterprise/deliveries/", version_list, name="enterprise-delivery-versions"),
    path("enterprise/deliveries/<str:workflow_id>/<str:version_id>/preview", preview_version, name="enterprise-delivery-preview"),
    path("enterprise/deliveries/<str:workflow_id>/<str:version_id>/download", download_version, name="enterprise-delivery-download"),
    path("enterprise/", include("enterprise_portal.urls")),
    path("enterprise/console/", include("enterprise_portal.console_urls")),
    path("", include("enterprise_portal.local_console_urls")),
    path("api/enterprise/operations/", include("enterprise_portal.operations_urls")),
    path("enterprise/entries", views.create_entry, name="enterprise-create-entry"),
    path("api/enterprise/records", views.records_api, name="enterprise-records-api"),
    path("api/health", views.health, name="enterprise-health"),
    path(CONNECTION_INFO_PATH[1:], connection_info, name="enterprise-connection-info"),
]
