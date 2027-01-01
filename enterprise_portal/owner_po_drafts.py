"""Owner-scoped Purchase Order draft actions for the pinned ERPNext pane."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.core.paginator import Paginator
from django.shortcuts import render

from workbench.erpnext import api as erpnext_api
from workbench.erpnext.client import ErpNextError
from workbench.erpnext.service import purchase_schedule_errors
from workbench.erpnext.drafts import (
    DraftOperationError,
    create_purchase_order_draft,
    get_purchase_order_draft_operation,
    update_purchase_order_draft,
)
from workbench.models import ErpNextDraftOperation

from .forms import PurchaseOrderDraftForm, PurchaseOrderItemsFormSet
from .policy import can_view_business_workflows


_STATUS_TEXT = {
    ErpNextDraftOperation.Status.SUCCEEDED: "已回读确认的草稿",
    ErpNextDraftOperation.Status.OUTCOME_UNKNOWN: "结果待核对，可稍后重试核对",
    ErpNextDraftOperation.Status.CONFLICT: "版本冲突，请重新读取后再编辑",
    ErpNextDraftOperation.Status.RESERVED: "操作处理中，请稍后核对",
}
_ERROR_TEXT = {
    "not_found": "未找到此采购订单操作，或其不属于当前账号。",
    "invalid_arguments": "表单内容无效，请检查后重试。",
    "idempotency_conflict": "请求键已用于其他内容，请重新载入页面后再操作。",
    "conflict": "ERPNext 中的草稿版本已变化，请重新读取。",
    "not_configured": "ERPNext 尚未配置，请联系服务端管理员。",
    "unavailable": "ERPNext 暂时无法访问，草稿记录已保留。",
}


def _payload_text(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return value if value is not None else ""


def _form_payload(form, formset):
    values = {"supplier": form.cleaned_data["supplier"], "company": form.cleaned_data["company"]}
    for field in ("transaction_date", "schedule_date", "currency"):
        value = form.cleaned_data.get(field)
        if value not in (None, ""):
            values[field] = _payload_text(value)
    rows = []
    for row_form in formset.forms:
        row = row_form.cleaned_data
        if not row or row.get("DELETE") or not row_form.has_changed():
            continue
        item = {"item_code": row["item_code"], "qty": _payload_text(row["qty"])}
        for field in ("rate", "uom", "schedule_date", "warehouse"):
            value = row.get(field)
            if value not in (None, ""):
                item[field] = _payload_text(value)
        rows.append(item)
    values["items"] = rows
    return values


def _valid_order(form, itemset):
    header_ok, rows_ok = form.is_valid(), itemset.is_valid()
    if not header_ok or not rows_ok:
        return False
    dates = [row.cleaned_data.get("schedule_date") if not row.cleaned_data.get("DELETE") else None
             for row in itemset.forms]
    errors = purchase_schedule_errors(form.cleaned_data.get("transaction_date"),
                                      form.cleaned_data.get("schedule_date"), dates)
    for index, message in errors.items():
        target = form if index is None else itemset.forms[index]
        target.add_error("schedule_date", message)
    return not errors


def _new_create_forms(*, data=None):
    initial = {"idempotency_key": uuid4().hex}
    form = PurchaseOrderDraftForm(data=data, initial=initial if data is None else None, prefix="create")
    itemset = PurchaseOrderItemsFormSet(data=data, prefix="create-items")
    return form, itemset


def _recent(owner, page_number):
    rows = ErpNextDraftOperation.objects.filter(
        owner_id=owner.pk, doctype="Purchase Order",
    ).defer("receipt", "result_ref").order_by("-created_at", "-id")
    page = Paginator(rows, 20).get_page(page_number)
    page.object_list = [{
        "operation": row,
        "status_text": _STATUS_TEXT.get(row.status, "操作状态待核对"),
        "supplier": (row.request_payload or {}).get("supplier", "")
        if isinstance(row.request_payload, dict) else "",
        "company": (row.request_payload or {}).get("company", "")
        if isinstance(row.request_payload, dict) else "",
    } for row in page.object_list]
    return page


def _editor(operation, remote_current, *, bound=None):
    data = remote_current.get("data") if isinstance(remote_current, dict) else None
    if (
        not isinstance(data, dict) or data.get("docstatus") != 0
        or not isinstance(data.get("modified"), str) or not data.get("modified")
        or "items" in (remote_current.get("truncated_children", []) if isinstance(remote_current, dict) else [])
    ):
        return None
    if bound is not None:
        form, itemset = bound
    else:
        initial = {
            "supplier": data.get("supplier", ""),
            "company": data.get("company", ""),
            "transaction_date": data.get("transaction_date", ""),
            "schedule_date": data.get("schedule_date", ""),
            "currency": data.get("currency", ""),
            "idempotency_key": uuid4().hex,
            "expected_modified": data["modified"],
        }
        form = PurchaseOrderDraftForm(initial=initial, prefix=f"update-{operation.pk}")
        items = data.get("items") if isinstance(data.get("items"), list) else []
        itemset = PurchaseOrderItemsFormSet(initial=items, prefix=f"update-items-{operation.pk}")
    return {"operation": operation, "form": form, "items": itemset}


def _render(request, *, message="", state=None, create_form=None, itemset=None,
            create_error=False, editor=None, status=200):
    if create_form is None:
        create_form, itemset = _new_create_forms()
    return render(request, "enterprise_portal/erpnext_status.html", {
        "state": state,
        "show_order_tools": can_view_business_workflows(request.user),
        "message": message,
        "history_selected": request.POST.get("action") == "history",
        "recent_operations": _recent(request.user, request.POST.get("history_page", "1")),
        "create_form": create_form,
        "create_items": itemset,
        "create_error": create_error,
        "editor": editor,
    }, status=status)


def status_get(request):
    state = erpnext_api.connection_status()["status"]
    return _render(request, state=state)


def _adapter():
    try:
        client = erpnext_api._client_from_settings()
    except ErpNextError as exc:
        return None, exc.code
    if client is None:
        return None, "not_configured"
    return client, ""


def _operation_message(operation, result=None):
    message = _STATUS_TEXT.get(operation.status, "操作状态待核对")
    if result is not None and result.remote_error:
        if result.remote_error == "not_configured":
            return "ERPNext 尚未配置；本地操作记录已保留，可稍后重试核对。"
        if result.remote_error == "invalid_response":
            return "ERPNext 未返回可编辑的未提交草稿；当前仅显示本地操作记录。"
        return "ERPNext 暂时无法核对；本地操作记录已保留，可稍后重试。"
    if operation.status == ErpNextDraftOperation.Status.SUCCEEDED and operation.remote_name:
        return f"{message}：{operation.remote_name}。"
    return message + "。"


def status_post(request):
    action = request.POST.get("action", "")
    if action == "history":
        # Paging local records must also work when the ERP is disconnected.
        return _render(request)
    if action not in {"create", "read", "update"}:
        return _render(request, message="操作无效，请重新载入页面。", status=400)
    client, client_error = _adapter()
    if action == "create":
        form, itemset = _new_create_forms(data=request.POST)
        if not _valid_order(form, itemset):
            return _render(request, message="请检查标出的内容。", create_form=form, itemset=itemset,
                           create_error=True)
        try:
            if client is None:
                return _render(request, message=_ERROR_TEXT.get(client_error, _ERROR_TEXT["unavailable"]),
                               create_form=form, itemset=itemset, create_error=True)
            result = create_purchase_order_draft(
                client, idempotency_key=form.cleaned_data["idempotency_key"],
                payload=_form_payload(form, itemset), owner_id=request.user.pk,
            )
            message = _operation_message(result.operation, result)
            if result.operation.status == ErpNextDraftOperation.Status.SUCCEEDED:
                form, itemset = _new_create_forms()
            return _render(request, message=message, create_form=form, itemset=itemset)
        except DraftOperationError as exc:
            return _render(request, message=_ERROR_TEXT.get(exc.code, "草稿请求未能处理。"),
                           create_form=form, itemset=itemset, create_error=True)
        except ErpNextError:
            return _render(request, message="ERPNext 暂时无法访问；请保留本次请求并稍后重试。",
                           create_form=form, itemset=itemset, create_error=True)

    operation_id = request.POST.get("operation_id", "")
    if len(operation_id) != 32:
        return _render(request, message=_ERROR_TEXT["not_found"])
    if action == "read":
        try:
            result = get_purchase_order_draft_operation(client, operation_id, owner_id=request.user.pk)
        except DraftOperationError as exc:
            return _render(request, message=_ERROR_TEXT.get(exc.code, _ERROR_TEXT["not_found"]))
        message = _operation_message(result.operation, result)
        editor = None
        if result.operation.status == ErpNextDraftOperation.Status.SUCCEEDED:
            editor = _editor(result.operation, result.remote_current)
            if editor is None:
                message = "本地记录仍可查看，但 ERPNext 未返回完整的未提交草稿，当前不能编辑。"
                if client and result.remote_error == "invalid_response" and result.operation.remote_name:
                    from .bridge_remote import get, Problem
                    op = result.operation
                    try:
                        if op.instance_id == client.instance_id:
                            current = get(client, "Purchase Order", op.remote_name)
                            if (current.get("company") == op.request_payload.get("company") and
                                    current.get("supplier") == op.request_payload.get("supplier") and
                                    current.get("docstatus") in (1, 2)):
                                status = "已提交" if current["docstatus"] == 1 else "已撤销"
                                message = f"采购订单 {op.remote_name} {status}，当前不能编辑。远端状态为 {current.get('status', '')}。"
                    except (ErpNextError, Problem, AttributeError, TypeError):
                        pass
        return _render(request, message=message, editor=editor)

    if action == "update":
        try:
            target = ErpNextDraftOperation.objects.get(
                pk=operation_id, owner_id=request.user.pk, doctype="Purchase Order",
                status=ErpNextDraftOperation.Status.SUCCEEDED,
            )
        except ErpNextDraftOperation.DoesNotExist:
            return _render(request, message=_ERROR_TEXT["not_found"])
        form = PurchaseOrderDraftForm(request.POST, prefix=f"update-{target.pk}")
        itemset = PurchaseOrderItemsFormSet(request.POST, prefix=f"update-items-{target.pk}")
        if not _valid_order(form, itemset):
            return _render(request, message="请检查标出的内容。", editor=_editor(
                target, target.receipt, bound=(form, itemset),
            ))
        if client is None:
            return _render(request, message=_ERROR_TEXT.get(client_error, _ERROR_TEXT["unavailable"]),
                           editor=_editor(target, target.receipt, bound=(form, itemset)))
        try:
            result = update_purchase_order_draft(
                client, target_operation_id=target.pk,
                idempotency_key=form.cleaned_data["idempotency_key"],
                expected_modified=form.cleaned_data["expected_modified"],
                payload=_form_payload(form, itemset), owner_id=request.user.pk,
            )
        except DraftOperationError as exc:
            return _render(request, message=_ERROR_TEXT.get(exc.code, "草稿请求未能处理。"),
                           editor=_editor(target, target.receipt, bound=(form, itemset)))
        except ErpNextError:
            return _render(request, message="ERPNext 暂时无法访问；本次更新记录已保留，可稍后核对。",
                           editor=_editor(target, target.receipt, bound=(form, itemset)))
        editor = None
        if result.operation.status == ErpNextDraftOperation.Status.OUTCOME_UNKNOWN:
            editor = _editor(target, target.receipt, bound=(form, itemset))
        return _render(request, message=_operation_message(result.operation, result), editor=editor)

    return _render(request, message="操作无效，请重新载入页面。", status=400)
