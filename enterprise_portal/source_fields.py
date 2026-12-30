"""Owner-scoped workbook candidate mappings for the embedded source workbench."""

import re
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from workbench.intake.mapping import build_mapping, fingerprint
from workbench.intake.schemas import COMMERCIAL_ROLES, FIELD_SCHEMAS, PRICE_NATURES, SCHEMA_VERSION, MappingError
from workbench.intake.storage import open_source

from .models import WorkbookCustomerCandidate, WorkbookPlanSourceCandidate, WorkbookProductionCandidate
from .policy import capability_policy
from .workbook_customer_sources import COMMERCIAL, can_send, send_to_customers
from .workbooks import UNAVAILABLE, own_imports, render_workbooks, workbook_cells, workbook_detail

TYPE = "production_instruction"
STALE_MAPPING = "字段映射已更新或版本不一致，本次操作未提交。下方显示已保存的映射，请核对最新版本。"
PRODUCT_IDENTITY = "product_identity"
FIELD_LABELS = {
    "source_order_reference": "来源订单编号", "description": "品名描述", "specification": "规格",
    "color": "颜色", "quantity": "数量", "unit": "单位", "packing": "包装说明", "carton_count": "箱数",
    "barcode_requirement": "条码要求", "due_date": "交期", "requirement_text": "要求文字",
    "pack_quantity": "每包装数量", "pack_unit": "包装单位",
}
TYPE_LABELS = {
    TYPE: "生产指令候选", PRODUCT_IDENTITY: "产品身份候选",
    "commercial_source": "采购/报价参考", "labor_analysis": "工时/产能估算参考",
}
TYPE_FIELDS = {
    TYPE: FIELD_LABELS,
    PRODUCT_IDENTITY: {
        "style_number": "款号", "description": "品名描述", "customer_item_code": "客户货号",
        "width": "幅宽", "width_unit": "幅宽单位", "color": "颜色",
        "roll_length": "卷长", "roll_length_unit": "卷长单位", "packing": "包装说明", "barcode": "条码",
    },
    "commercial_source": {
        "document_reference": "单据编号", "party_text": "往来方文本", "item_description": "品名文本",
        "quantity": "数量", "unit": "单位", "unit_price": "单价", "amount": "金额", "currency": "币种文本", "notes": "备注",
    },
    "labor_analysis": {
        "process": "工序文本", "observed_seconds": "观察秒数", "observed_quantity": "观察数量", "observed_unit": "观察单位",
        "estimated_hourly_rate": "估算小时费率", "estimated_efficiency": "估算效率", "estimated_capacity": "估算产能",
        "estimated_piece_rate": "估算计件费率", "notes": "备注",
    },
}
VALUE_LABELS = {"text": "文本", "decimal": "数值", "date": "日期"}
VALUE_STATES = {
    "present": "有值", "empty": "空值", "type_mismatch": "类型不匹配", "formula_error": "公式错误",
    "formula_cache_empty": "公式缓存为空", "formula_cache_missing": "无公式缓存",
}
# Display only. Keep the original state labels used by frozen plan revisions.
FORMULA_NOTICE = "这是上次保存的公式结果，未重新计算。请核对原表。"
CACHE_WARNINGS = {
    state: VALUE_STATES[state] + "，请核对原表。"
    for state in ("formula_cache_missing", "formula_cache_empty")
}


def formula_notice(ref, state="present"):
    if state != "present":
        return CACHE_WARNINGS.get(state, "") if isinstance(state, str) else ""
    # The intake parser records a formula as unsupported because it never executes it.
    return FORMULA_NOTICE if isinstance(ref, dict) and ref.get("formula_status") == "unsupported" else ""


COMMERCIAL_ROLE_LABELS = {
    "unknown": "待确认（未知）",
    "procurement": "采购单据（供应商侧）",
    "sales_or_pricing": "销售/报价参考（客户侧）",
}
PRICE_NATURE_LABELS = {
    "unknown": "待确认（未知）",
    "purchase_cost": "采购入库价",
    "reference_price": "参考售价",
    "sales_price": "销售报价",
}
COORDINATE = re.compile(r"([1-9][0-9]?):([A-Z]{1,3}[1-9][0-9]{0,6})")


def _query_numbers(request):
    if set(request.GET) - {"tab", "type", "sheet", "row", "column", "mapping"} or any(
        len(request.GET.getlist(key)) != 1 for key in request.GET
    ):
        raise ValueError
    result = {}
    for key, default, limit in (
        ("sheet", "1", 20), ("row", "1", 1048576), ("column", "1", 16384), ("mapping", "0", 2147483647),
    ):
        raw = request.GET.get(key, default)
        if not re.fullmatch(r"[0-9]{1,10}", raw):
            raise ValueError
        value = int(raw)
        if not (0 if key == "mapping" else 1) <= value <= limit:
            raise ValueError
        result[key] = value
    return result


def _column_label(index):
    label = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(65 + remainder) + label
    return label


def _mapping_url(record, revision, candidate_type=TYPE, *, region=None):
    url = reverse("enterprise-workbench-source-detail", args=[record.pk])
    query = {"tab": "fields", "mapping": revision}
    if candidate_type != TYPE:
        query["type"] = candidate_type
    query.update(region or {})
    return url + "?" + urlencode(query)


def _normalized_fields(values):
    fields = {}
    for name, value in values.items():
        entries = value.split()
        if not entries:
            continue
        if len(entries) > 50:
            raise MappingError("too_many_source_cells")
        cells = []
        for entry in entries:
            match = COORDINATE.fullmatch(entry.upper())
            if match is None:
                raise MappingError("invalid_source_cell")
            cells.append({"sheet_index": int(match[1]), "coordinate": match[2]})
        if len({(cell["sheet_index"], cell["coordinate"]) for cell in cells}) != len(cells):
            raise MappingError("duplicate_source_cell")
        fields[name] = {"cells": cells}
    return fields


def _field_context(snapshot, params, mapping, values, candidate_type, semantics=None):
    schema = FIELD_SCHEMAS[candidate_type]
    field_labels = TYPE_FIELDS[candidate_type]
    columns = [_column_label(number) for number in range(params["column"], min(params["column"] + 12, 16385))]
    numbers = range(params["row"], min(params["row"] + 20, 1048577))
    sheet, coordinates, labels = workbook_cells(snapshot, params["sheet"], columns, numbers)
    # Generation uses the saved revision even when invalid edits are redisplayed.
    saved = mapping.mapping["fields"] if mapping else {}
    price_unit_notice = None
    if candidate_type == COMMERCIAL:
        prices = len(saved.get("unit_price", {}).get("cells", []))
        units = len(saved.get("unit", {}).get("cells", []))
        if prices and units and (prices > 1 or units > 1):
            price_unit_notice = {"prices": prices, "units": units}
    if values is None:
        values = {
            name: "\n".join(f'{cell["sheet_index"]}:{cell["coordinate"]}' for cell in saved.get(name, {}).get("cells", []))
            for name in schema
        }
    if candidate_type == COMMERCIAL and semantics is None:
        saved_semantics = (mapping.mapping.get("semantics") if mapping and isinstance(mapping.mapping, dict) else None) or {}
        semantics = {
            "commercial_role": saved_semantics.get("commercial_role", "unknown"),
            "price_nature": saved_semantics.get("price_nature", "unknown"),
        }
    rows = [
        (number, [(coordinate, labels[coordinate]) if coordinate in labels else (coordinate, None)
                  for coordinate in row])
        for number, row in zip(numbers, coordinates)
    ]
    return {
        "sheet": sheet, "sheets": list(snapshot.sheets.values("sheet_index", "title")),
        "columns": columns, "field_rows": rows, "preview_row": params["row"], "preview_column": params["column"],
        "field_inputs": [(name, field_labels[name], VALUE_LABELS[schema[name]], values[name]) for name in schema],
        "commercial_semantics": semantics if candidate_type == COMMERCIAL else None,
        "price_unit_notice": price_unit_notice,
        "commercial_role_choices": tuple(COMMERCIAL_ROLE_LABELS.items()) if candidate_type == COMMERCIAL else (),
        "price_nature_choices": tuple(PRICE_NATURE_LABELS.items()) if candidate_type == COMMERCIAL else (),
    }


def _candidate_semantics(candidate, candidate_type):
    if candidate is None or candidate_type != COMMERCIAL:
        return None
    semantics = (candidate.typed_payload.get("semantics") if isinstance(candidate.typed_payload, dict) else None) or {}
    role = semantics.get("commercial_role", "unknown")
    return {
        "commercial_role": role,
        "commercial_role_label": COMMERCIAL_ROLE_LABELS.get(role, COMMERCIAL_ROLE_LABELS["unknown"]),
        "price_nature_label": PRICE_NATURE_LABELS.get(semantics.get("price_nature", "unknown"), PRICE_NATURE_LABELS["unknown"]),
    }


def _candidate_rows(candidate, candidate_type):
    if candidate is None:
        return []
    schema = FIELD_SCHEMAS[candidate_type]
    fields = candidate.typed_payload["fields"]
    return [
        {
            "name": TYPE_FIELDS[candidate_type][name], "kind": VALUE_LABELS[schema[name]],
            "values": [
                {"value": value["value"] if value["state"] == "present" else None,
                 "state": formula_notice(source, value["state"]) or VALUE_STATES[value["state"]], "source": source}
                for value, source in zip(fields[name], candidate.provenance[name])
            ],
        }
        for name in schema if name in fields
    ]


def _source_snapshot(record, mapping=None):
    with open_source(record.source_id):
        pass
    if mapping is not None:
        snapshot = mapping.snapshot
        if snapshot.source_id != record.source_id or snapshot.status != "ready":
            raise ValidationError(UNAVAILABLE)
        return snapshot
    snapshot = record.source.snapshots.filter(status="ready").first()
    if snapshot is None:
        raise ValidationError(UNAVAILABLE)
    return snapshot


def _save_mapping(record, snapshot, latest, expected, values, candidate_type, semantics=None):
    fields = _normalized_fields(values)
    body = {
        "schema_version": SCHEMA_VERSION, "candidate_type": candidate_type, "source_sha256": snapshot.source.sha256,
        "expected_revision": expected, "fields": fields,
    }
    if candidate_type == COMMERCIAL and isinstance(semantics, dict) and (
        semantics.get("commercial_role", "unknown") != "unknown"
        or semantics.get("price_nature", "unknown") != "unknown"
    ):
        body["semantics"] = {
            "commercial_role": semantics["commercial_role"],
            "price_nature": semantics["price_nature"],
        }
    digest = fingerprint({key: value for key, value in body.items() if key != "expected_revision"})
    latest_revision = latest.revision if latest else 0
    if latest and latest_revision in {expected, expected + 1} and latest.mapping_sha256 == digest:
        return latest, "该字段映射已保存。"
    if expected != latest_revision:
        raise MappingError("stale_mapping")
    build_mapping(snapshot, body)
    return record.field_mappings.create(
        snapshot=snapshot, revision=latest_revision + 1, mapping=body, mapping_sha256=digest,
        candidate_type=candidate_type,
    ), "字段映射已保存。"


def _generate_candidate(mappings, snapshot, latest, expected, candidate_type, model):
    mapping = get_object_or_404(mappings, revision=expected)
    candidate = model.objects.filter(mapping=mapping).first()
    if candidate is not None:
        return mapping, "该候选已生成。"
    if mapping.pk != latest.pk:
        raise MappingError("stale_mapping")
    typed_payload, provenance = build_mapping(snapshot, mapping.mapping)
    model.objects.create(mapping=mapping, typed_payload=typed_payload, provenance=provenance)
    return mapping, f"待确认的{TYPE_LABELS[candidate_type]}已生成。"


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
def source_detail(request, import_id):
    if request.GET.get("tab") == "links":
        from .candidate_links import links_page
        return links_page(request, import_id)
    if request.GET.get("tab") in {"materials", "plans"}:
        from .material_plans import plan_or_material_page
        return plan_or_material_page(request, import_id)
    if request.GET.get("tab") == "requirements":
        from .production_requirements import requirements_page
        return requirements_page(request, import_id)
    if request.GET.get("tab") != "fields":
        if request.method != "GET":
            return HttpResponseBadRequest("来源操作无效。")
        return workbook_detail(request, import_id, embedded=True)
    imports = own_imports(request)
    try:
        params = _query_numbers(request)
    except ValueError:
        return HttpResponseBadRequest("工作表或映射版本参数无效。")

    region = {key: params[key] for key in ("sheet", "row", "column") if params[key] != 1}
    candidate_type = request.GET.get("type", TYPE)
    if candidate_type not in TYPE_LABELS:
        return HttpResponseBadRequest("候选类型无效。")
    caps = capability_policy(request.user)
    can_handoff = candidate_type == COMMERCIAL and caps["customer_event_create"]
    schema = FIELD_SCHEMAS[candidate_type]
    # Private source records also hold product identity staging. Plan and
    # customer consumers separately restrict which candidate types they accept.
    model = WorkbookProductionCandidate if candidate_type == TYPE else WorkbookPlanSourceCandidate
    error, values, semantics, status = "", None, None, 200
    if request.method == "POST":
        action = request.POST.get("action")
        expected_keys = {"action", "revision"}
        optional_keys = set()
        if action == "save":
            expected_keys |= {f"field_{name}" for name in schema}
            if candidate_type == COMMERCIAL:
                optional_keys = {"commercial_role", "price_nature"}
        elif action == "send_customer":
            if not can_handoff:
                raise PermissionDenied
            expected_keys.add("confirm_customer")
        revision = request.POST.get("revision", "")
        submitted_keys = set(request.POST) - {"csrfmiddlewaretoken"}
        if (
            action not in {"save", "candidate", "send_customer"} or request.FILES
            or not expected_keys <= submitted_keys <= (expected_keys | optional_keys)
            or any(len(request.POST.getlist(key)) != 1 for key in submitted_keys)
            or not re.fullmatch(r"[0-9]{1,9}", revision)
        ):
            return HttpResponseBadRequest("字段核对提交参数无效。")
        if action == "save":
            values = {name: request.POST[f"field_{name}"] for name in schema}
            if any(len(value) > 1000 for value in values.values()):
                return HttpResponseBadRequest("单元格输入过长。")
            if candidate_type == COMMERCIAL:
                commercial_role = request.POST.get("commercial_role", "unknown")
                price_nature = request.POST.get("price_nature", "unknown")
                if commercial_role not in COMMERCIAL_ROLES or price_nature not in PRICE_NATURES:
                    return HttpResponseBadRequest("商业来源语义选项无效。")
                semantics = {"commercial_role": commercial_role, "price_nature": price_nature}
        if action == "send_customer" and request.POST["confirm_customer"] != "yes":
            return HttpResponseBadRequest("请确认单据确实属于客户业务。")
        expected = int(revision)
        try:
            with transaction.atomic():
                record = get_object_or_404(imports.select_for_update(), pk=import_id)
                mappings = record.field_mappings.filter(candidate_type=candidate_type)
                latest = mappings.select_related("snapshot__source").order_by("-revision").first()
                snapshot = _source_snapshot(record, latest)
                # Match the GET preview before committing from a stale or missing sheet.
                if not snapshot.sheets.filter(sheet_index=params["sheet"]).exists():
                    raise Http404
                if params["mapping"] not in {0, expected}:
                    raise MappingError("stale_mapping")
                if action == "send_customer":
                    if latest is None or expected != latest.revision:
                        raise MappingError("stale_mapping")
                    source = get_object_or_404(WorkbookPlanSourceCandidate, mapping=latest)
                    send_to_customers(record, snapshot, latest, source)
                    messages.success(request, "已送往客户候选。请在客户 → 处理商业候选中确认别名并登记。")
                    return redirect(_mapping_url(record, latest.revision, candidate_type, region=region))
                if action == "save":
                    mapping, message = _save_mapping(record, snapshot, latest, expected, values, candidate_type, semantics)
                else:
                    mapping, message = _generate_candidate(mappings, snapshot, latest, expected, candidate_type, model)
        except (ValidationError, OSError):
            error, status = UNAVAILABLE, 503
        except MappingError as exc:
            labels = {
                "stale_mapping": STALE_MAPPING,
                "customer_source_changed": "客户候选来源或映射已变化，请重新核对。",
                "customer_party_missing": "请先映射一个有效的往来方文本。",
                "procurement_not_customer": "已确认属于采购单据（供应商侧），不能送往客户候选。",
                "customer_role_unconfirmed": "请先将商业单据角色设为销售或报价业务，再生成候选。",
                "invalid_semantics": "商业来源语义选项无效。",
                "empty_mapping": "请至少选择一个来源单元格。",
                "source_cell_not_found": "找不到选定的工作表或单元格，请重新核对坐标。",
                "invalid_source_cell": "单元格坐标格式无效。请使用工作表序号:坐标，例如 1:A2。",
                "duplicate_source_cell": "同一个字段内不能重复选择同一个单元格。",
                "too_many_source_cells": "选择的单元格超过数量限制。",
            }
            error, status = labels.get(exc.code, "无法保存该字段映射。"), 409 if exc.code in {"stale_mapping", "customer_source_changed"} else 422
        else:
            messages.success(request, message)
            return redirect(_mapping_url(record, mapping.revision, candidate_type, region=region))

    record = get_object_or_404(imports, pk=import_id)
    mappings = record.field_mappings.filter(candidate_type=candidate_type).select_related("snapshot__source").order_by("-revision")
    latest = mappings.first()
    selected_revision = params["mapping"]
    if request.method == "POST" and status in {409, 422}:
        # A competing commit can also land between validation and rendering the error.
        # Never label rejected edits as a saved revision or give them the winner's revision token.
        current = latest.revision if latest else 0
        if expected != current or selected_revision not in {0, expected}:
            error, status = STALE_MAPPING, 409
            values = semantics = None
            if not selected_revision and 0 < expected < current:
                selected_revision = expected
    mapping = get_object_or_404(mappings, revision=selected_revision) if selected_revision else latest
    try:
        snapshot = _source_snapshot(record, mapping)
    except (ValidationError, OSError):
        return render_workbooks(request, imports, True, {"record": record, "error": UNAVAILABLE}, status=503)
    candidate = model.objects.filter(mapping=mapping).first() if mapping else None
    customer_handoff_review = can_handoff and mapping == latest
    handoff_id = None
    if customer_handoff_review and candidate is not None:
        handoff_id = WorkbookCustomerCandidate.objects.filter(source=candidate).values_list("candidate_id", flat=True).first()
    customer_candidate_sent = handoff_id is not None
    review_url = ""
    if customer_candidate_sent and not error:
        from .customer_operations import workbook_candidate_url
        review_url = workbook_candidate_url(request.user.pk, caps, handoff_id)
    send_customer = customer_handoff_review and not customer_candidate_sent and can_send(candidate)
    return render_workbooks(request, imports, True, {
        "record": record, "storage_ready": True, "field_mode": True, "show_field_link": True,
        "field_region": urlencode(region),
        "error": error, "mapping": mapping, "latest_mapping": latest, "mapping_history": mappings[:50],
        "candidate_type": candidate_type, "candidate_type_label": TYPE_LABELS[candidate_type],
        "candidate_types": TYPE_LABELS.items(),
        "historical_mapping": mapping != latest, "candidate": candidate, "candidate_rows": _candidate_rows(candidate, candidate_type),
        "candidate_semantics": _candidate_semantics(candidate, candidate_type),
        "send_customer": send_customer, "customer_candidate_sent": customer_candidate_sent,
        "customer_candidate_url": review_url,
        "customer_handoff_review": customer_handoff_review,
        **_field_context(snapshot, params, mapping, values, candidate_type, semantics),
    }, status=status)
