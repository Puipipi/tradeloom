"""Private workbook material checks and execution plan drafts."""

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from workbench.execution_plans.schemas import MAX_MATERIALS, MAX_OPERATIONS, validate_materials, validate_operations
from workbench.intake.mapping import build_mapping, fingerprint
from workbench.intake.schemas import SCHEMA_VERSION, MappingError
from workbench.materials.rules import BLOCKING, CONFIRM, evaluate_line
from workbench.materials.store import load_items
from workbench.models import MaterialItem, ProductVariant, ProductionRequirementRevision

from .models import WorkbookRequirementDraft
from .policy import capability_policy
from .production_requirements import LABELS, _number, _url
from .source_fields import COORDINATE, FORMULA_NOTICE, _source_snapshot
from .variant_catalog import VariantCatalogError, load_variants, parse_components, resolve_variant, save_variant
from .workbook_plan_sources import bind_source_selections, cached_plan_tokens, plan_source_choices, source_tokens
from .workbooks import UNAVAILABLE, own_imports

CONFIRMED = ProductionRequirementRevision.Status.CONFIRMED
COLUMNS = ("material", "quantity", "unit")
MATERIALS = ("m_description", "m_quantity", "m_unit", "m_date", "m_refs")
OPERATIONS = ("o_description", "o_sequence", "o_refs")
SOURCE_INPUTS = {"m_refs": "m_sources", "o_refs": "o_sources"}
ERRORS = {
    "stale_materials": "物料明细或生产要求已有新版本，请重新读取后重试。",
    "unconfirmed_requirement": "只有已确认的生产要求版本可以追加计划草稿。",
    "confirmed_requirement": "当前生产要求已确认。请先建立新的生产要求版本，再修改物料明细。",
    "stale_execution_plan": "计划已有新版本，请重新读取后重试。",
    "invalid_material_cells": "请为每行选择可读取的物料文字、数值数量和单位文字三个单元格。",
    "invalid_execution_source": "计划参考来源无效或不可用，请重新选择本人候选中的字段和单元格。",
    "invalid_execution_evidence": "计划引用必须来自所选需求版本的字段出处。",
    "invalid_execution_plan": "计划提议格式无效，请核对数量、日期和工序顺序。",
    "nothing_resolved": "没有从当前物料主数据中解析出新的有效物料。",
}
CONFLICTS = {
    "stale_materials", "unconfirmed_requirement", "confirmed_requirement", "stale_execution_plan", "nothing_resolved",
}


def current_materials(draft):
    return draft.material_revisions.order_by("-revision").first()


def material_summary(revision):
    lines = revision.lines if revision else []
    return {
        "revision": revision.revision if revision else 0,
        "lines": lines,
        "blocked": sum(any(issue["severity"] == BLOCKING for issue in row["issues"]) for row in lines),
        "confirm_prompts": sum(any(issue["severity"] == CONFIRM for issue in row.get("issues", [])) for row in lines),
    }


def _pane_url(record, mapping, tab, revision, **query):
    return reverse("enterprise-workbench-source-detail", args=[record.pk]) + "?" + urlencode({
        "tab": tab, "mapping": mapping, "version": revision, **query,
    })


def _version(text, *, zero=False):
    if zero and text == "0":
        return 0
    return _number(text)


def _check_row(reference, quantity, unit, items, ref, owner_id, variants):
    variant = resolve_variant(reference, owner_id=owner_id, variants=variants)
    if variant is not None:
        issues = []
        if variant.disabled:
            issues.append({"issue_key": "disabled_variant", "item_ref": ref,
                           "question": "该机型已停用，请改用已启用的机型并重新保存物料明细。", "severity": BLOCKING,
                           "detail": {"variant_code": variant.variant_code}})
        try:
            parsed_quantity = Decimal(quantity)
            valid_quantity = parsed_quantity.is_finite() and parsed_quantity > 0
        except (InvalidOperation, TypeError):
            valid_quantity = False
        if not valid_quantity:
            issues.append({"issue_key": "invalid_variant_quantity", "item_ref": ref,
                           "question": "机型数量必须大于 0。", "severity": BLOCKING,
                           "detail": {"quantity": quantity}})
        components = list(variant.components.all())
        if not components:
            issues.append({"issue_key": "missing_variant_bom", "item_ref": ref,
                           "question": "该机型尚无组件清单，请在确认前补充或核实。", "severity": "confirm",
                           "detail": {"variant_code": variant.variant_code}})
        for component in components:
            check = evaluate_line(ref=f"{ref}:component:{component.position}",
                                  reference=component.item_ref, quantity=component.quantity,
                                  unit=None, items=items)
            for issue in check.issues:
                row = issue.to_dict()
                row["detail"].update({"variant_code": variant.variant_code,
                                      "component_position": component.position,
                                      "component_role": component.role})
                row["question"] = f"组件 {component.position}（{component.role}）：{row['question']}"
                issues.append(row)
        return {
            "item_ref": {"doctype": "ProductVariant", "name": variant.variant_code},
            "variant_ref": {"doctype": "ProductVariant", "name": variant.variant_code},
            "variant_status": "resolved", "resolution": "resolved", "issues": issues,
            "variant_snapshot": {
                "variant_code": variant.variant_code, "name": variant.name,
                "disabled": variant.disabled, "source": variant.source,
                "components": [{"position": row.position, "item_ref": row.item_ref,
                                "quantity": row.quantity, "role": row.role}
                               for row in components],
            },
        }
    check = evaluate_line(ref=ref, reference=reference, quantity=quantity, unit=unit, items=items)
    item = check.resolution.item
    return {
        "item_ref": {"doctype": "Item", "name": item.item_code} if item else None,
        "variant_ref": None,
        "variant_status": "unresolved",
        "variant_snapshot": None,
        "resolution": check.resolution.status,
        "issues": [issue.to_dict() for issue in check.issues],
    }


def verify_material_catalog(lines, owner_id):
    """Re-resolve against a single catalog, including newly introduced code collisions."""
    codes = {" ".join(row["material"].split()).upper() for row in lines}
    variants = tuple(ProductVariant.objects.select_for_update().filter(
        owner_id=owner_id, variant_code__in=codes,
    ).order_by("pk").prefetch_related("components"))
    if any(variant.disabled for variant in variants):
        raise MappingError("requirement_variant_disabled")
    # A reference may be an alias. Lock the resolved codes, not the text from Excel.
    item_codes = {row["item_ref"]["name"] for row in lines if row.get("item_ref") and not row.get("variant_ref")}
    if item_codes:
        locked = MaterialItem.objects.select_for_update().filter(item_code__in=item_codes).order_by("pk")
        if any(locked.values_list("disabled", flat=True)):
            raise MappingError("requirement_item_disabled")
    items = load_items()
    for n, row in enumerate(lines, 1):
        checked = _check_row(row["material"], row["quantity"], row.get("unit") or None,
                             items, f"material:{n}", owner_id, variants)
        if any(checked[key] != row.get(key) for key in ("item_ref", "variant_snapshot", "issues")):
            if row.get("variant_ref"):
                raise MappingError("requirement_variant_changed")
            raise MappingError("requirement_item_changed")


def _material_values(snapshot, text, owner_id):
    lines = [line.split() for line in text.splitlines() if line.strip()]
    widths = {len(line) for line in lines}
    if len(lines) > 50 or len(widths) > 1 or (widths and next(iter(widths)) not in {2, 3}):
        raise MappingError("invalid_material_cells")
    if not lines:
        return []
    mapped_columns = COLUMNS if 3 in widths else COLUMNS[:2]
    fields = {name: {"cells": []} for name in mapped_columns}
    for row in lines:
        for name, coordinate in zip(mapped_columns, row):
            match = COORDINATE.fullmatch(coordinate.upper())
            if match is None:
                raise MappingError("invalid_material_cells")
            fields[name]["cells"].append({"sheet_index": int(match[1]), "coordinate": match[2]})
    payload = {
        "schema_version": SCHEMA_VERSION, "candidate_type": "production_instruction_line",
        "expected_revision": 0, "source_sha256": snapshot.source.sha256, "fields": fields,
    }
    try:
        typed, sources = build_mapping(snapshot, payload)
    except MappingError:
        raise MappingError("invalid_material_cells") from None
    values = typed["fields"]
    unit_values = values.get("unit", [{"state": "empty", "value": None}] * len(lines))
    items = load_items()
    variants = load_variants(owner_id)
    output = []
    for index in range(len(lines)):
        if any(values[name][index]["state"] != "present" for name in ("material", "quantity")):
            raise MappingError("invalid_material_cells")
        material, quantity = (values[name][index]["value"].strip() for name in ("material", "quantity"))
        unit_cell = unit_values[index]
        unit = unit_cell.get("value", "") if unit_cell.get("state") == "present" else ""
        unit = unit.strip() if isinstance(unit, str) else ""
        if not material or len(material) > 500 or len(unit) > 64:
            raise MappingError("invalid_material_cells")
        checked = _check_row(material, quantity, unit or None, items, f"material:{index + 1}", owner_id, variants)
        source = {field: sources[field][index] for field in ("material", "quantity")}
        source["unit"] = sources["unit"][index] if "unit" in sources else None
        output.append({
            "material": material, "quantity": quantity, "unit": unit,
            "source": source,
            **checked,
        })
    return output


def _material_text(revision):
    if not revision:
        return ""
    rows = []
    for row in revision.lines:
        fields = ["material", "quantity"]
        if row.get("source", {}).get("unit"):
            fields.append("unit")
        rows.append(" ".join(
            f'{row["source"][field]["sheet_index"]}:{row["source"][field]["coordinate"]}'
            for field in fields
        ))
    return "\n".join(rows)


def _save_materials(draft, requirement, snapshot, data):
    current = draft.revisions.order_by("-revision").first()
    if current.pk != requirement.pk:
        raise MappingError("stale_materials")
    if current.status == CONFIRMED:
        raise MappingError("confirmed_requirement")
    expected = _version(data["expected"], zero=True)
    existing = current_materials(draft)
    number = existing.revision if existing else 0
    lines = _material_values(snapshot, data["cells"], draft.candidate.mapping.workbook.owner_id)
    operation = fingerprint({"requirement": current.pk, "expected": expected, "lines": lines})
    if draft.material_revisions.filter(revision=expected + 1, operation_hash=operation).exists():
        return "该物料明细已保存。"
    if expected != number:
        raise MappingError("stale_materials")
    if not lines and not existing:
        return "物料明细为空。"
    if existing and existing.lines == lines:
        return "物料明细未变化。"
    draft.material_revisions.create(revision=number + 1, lines=lines, operation_hash=operation)
    return "物料明细已保存。"


def _evidence(requirement, keys):
    if len(keys) != len(set(keys)) or any(key not in requirement.evidence for key in keys):
        raise MappingError("invalid_execution_evidence")
    return [
        {
            "field_key": key,
            "label": LABELS[key],
            "evidence_ids": [fingerprint({"requirement_revision": requirement.pk, "field": key})[:32]],
            "evidence": requirement.evidence[key],
        }
        for key in keys
    ]


def _evidence_fields(data):
    return [key.strip() for key in data.split(",") if key.strip()]


def _normalized_proposals(requirement, data, owner_id):
    material_rows = _proposal_rows(data, MATERIALS, MAX_MATERIALS)
    operation_rows = _proposal_rows(data, OPERATIONS, MAX_OPERATIONS)
    material_refs = [_evidence(requirement, _evidence_fields(row[-2])) for row in material_rows]
    operation_refs = [_evidence(requirement, _evidence_fields(row[-2])) for row in operation_rows]
    refs = _evidence(requirement, data.getlist("requirement_refs"))
    source_bindings = bind_source_selections(
        owner_id, [source_tokens(row[-1]) for row in (*material_rows, *operation_rows)],
    )

    def inputs(requirement_evidence, source_inputs):
        return {
            "supporting_requirement_inputs": _validator_refs(requirement_evidence),
            "supporting_source_inputs": source_inputs,
        }

    materials = validate_materials([
        {
            "item_ref": None, "resolution": "unresolved",
            "proposal": dict(zip(("description", "quantity", "unit", "expected_date"), row[:-2])),
            **inputs(items, sources),
        }
        for row, items, (sources, _) in zip(material_rows, material_refs, source_bindings)
    ])
    operations = validate_operations([
        {
            "operation_ref": None, "resolution": "unresolved",
            "proposal": {"description": row[0], "sequence": _version(row[1]) if row[1] else None},
            **inputs(items, sources),
        }
        for row, items, (sources, _) in zip(operation_rows, operation_refs, source_bindings[len(material_rows):])
    ])
    for item, required, (_, frozen) in zip(
        (*materials, *operations), (*material_refs, *operation_refs), source_bindings,
    ):
        item["supporting_requirement_inputs"] = required
        if frozen:
            item["supporting_sources"] = frozen
    return refs, materials, operations


def _validator_refs(items):
    return [{"field_key": row["field_key"], "evidence_ids": row["evidence_ids"]} for row in items]


def _proposal_rows(data, fields, limit):
    columns = [data.getlist(name) for name in fields]
    if len({len(column) for column in columns}) != 1 or len(columns[0]) > limit:
        raise MappingError("invalid_execution_plan")
    source_column = SOURCE_INPUTS[fields[-1]]
    source_values = data.getlist(source_column)
    if source_column in data and len(source_values) != len(columns[0]):
        raise MappingError("invalid_execution_plan")
    if not source_values:
        source_values = [""] * len(columns[0])
    rows = [tuple(text.strip() or None for text in row[:-1]) + (row[-1], sources)
            for row, sources in zip(zip(*columns), source_values)]
    return [row for row in rows if any(row)]


def _resolve_materials(plan):
    items = load_items()
    changed = False
    rows = []
    for index, row in enumerate(plan.materials, start=1):
        next_row = dict(row)
        if row["resolution"] == "unresolved":
            proposal = row["proposal"]
            check = evaluate_line(
                ref=f"proposal:{index}", reference=proposal["description"], quantity=proposal["quantity"],
                unit=proposal["unit"], items=items,
            )
            material = check.resolution.item
            if check.resolution.status == "resolved" and material and not material.disabled:
                next_row.update(resolution="resolved", item_ref={"doctype": "Item", "name": material.item_code})
                changed = True
        rows.append(next_row)
    if not changed:
        raise MappingError("nothing_resolved")
    return rows


def _save_plan(requirement, data, owner_id):
    if requirement.status != CONFIRMED:
        raise MappingError("unconfirmed_requirement")
    expected = _version(data["expected"], zero=True)
    action = data["action"]
    current = requirement.execution_plans.order_by("-revision").first()
    number = current.revision if current else 0
    if action == "save":
        refs, materials, operations = _normalized_proposals(requirement, data, owner_id)
        operation = fingerprint({"action": action, "expected": expected, "refs": refs,
                                 "materials": materials, "operations": operations})
    else:
        operation = fingerprint({"action": action, "expected": expected})
    replay = requirement.execution_plans.filter(revision=expected + 1, operation_hash=operation).first()
    if replay:
        return replay.revision, "该计划操作已保存。"
    if number != expected:
        raise MappingError("stale_execution_plan")
    if action == "resolve":
        if current is None:
            raise MappingError("nothing_resolved")
        refs, materials, operations = current.requirement_refs, _resolve_materials(current), current.operations
    plan = requirement.execution_plans.create(
        revision=number + 1, requirement_refs=refs, materials=materials, operations=operations,
        operation_hash=operation,
    )
    return plan.revision, "已追加保存计划草稿。" if action == "save" else "已解析可识别物料，并保存为新计划草稿。"


def _validate_post(request, tab):
    data = request.POST
    action = data.get("action")
    common = {"action", "expected"}
    names = set(data) - {"csrfmiddlewaretoken"}
    if request.FILES or not common <= names or any(len(data.getlist(key)) != 1 for key in common):
        raise ValueError
    if tab == "materials":
        if action == "save":
            if names != common | {"cells"} or len(data.getlist("cells")) != 1 or len(data["cells"]) > 3000:
                raise ValueError
        elif action == "variant_save":
            if names != common | {"variant_code", "name", "components"} or any(
                len(data.getlist(key)) != 1 for key in ("variant_code", "name", "components")
            ) or len(data["variant_code"]) > 140 or len(data["name"]) > 200 or len(data["components"]) > 3000:
                raise ValueError
        else:
            raise ValueError
    elif action == "save":
        if names - (common | {"requirement_refs", *MATERIALS, *OPERATIONS, *SOURCE_INPUTS.values()}):
            raise ValueError
    elif action != "resolve" or names != common:
        raise ValueError
    return data


def _editor_row(row):
    keys = [item["field_key"] for item in row["supporting_requirement_inputs"]]
    return {
        "proposal": row["proposal"], "field_keys": keys, "ref_text": ",".join(keys),
        "source_text": ",".join(ref["token"] for ref in row.get("supporting_sources", [])),
    }


def _submitted_proposals(data, columns, keys, limit):
    try:
        rows = _proposal_rows(data, columns, limit)
    except MappingError:
        return None
    return [{"proposal": dict(zip(keys, row[:-2])), "field_keys": _evidence_fields(row[-2]),
             "ref_text": row[-2], "source_text": row[-1]} for row in rows]


def _plan_context(requirement, selected, flags):
    history = requirement.execution_plans.order_by("-revision")
    current = history.first()
    plan = get_object_or_404(history, revision=selected) if selected is not None else current
    return {
        "plan": plan, "history": history, "plan_current": current, "plan_number": current.revision if current else 0,
        "can_plan": flags["workbook_plan_edit"] and requirement.status == CONFIRMED and plan == current,
        "proposals_m": [_editor_row(row) for row in plan.materials] if plan else (),
        "proposals_o": [_editor_row(row) for row in plan.operations] if plan else (),
        "evidence_choices": [(name, LABELS[name], name in {row["field_key"] for row in plan.requirement_refs}
                              if plan else False) for name in requirement.evidence],
    }


def plan_or_material_page(request, import_id):
    imports = own_imports(request)
    if set(request.GET) - {"tab", "mapping", "version", "plan"} or any(
        len(request.GET.getlist(key)) != 1 for key in request.GET
    ):
        return HttpResponseBadRequest("物料或计划参数无效。")
    try:
        mapping = _number(request.GET.get("mapping"))
        revision = _number(request.GET.get("version"))
        selected = _number(request.GET.get("plan"), optional=True)
    except ValueError:
        return HttpResponseBadRequest("物料或计划参数无效。")
    tab = request.GET["tab"]
    if selected is not None and (tab == "materials" or request.method == "POST"):
        return HttpResponseBadRequest("物料或计划参数无效。")
    record = get_object_or_404(imports, pk=import_id)
    draft = get_object_or_404(
        WorkbookRequirementDraft.objects.select_related("candidate__mapping__snapshot__source"),
        candidate__mapping__workbook=record, candidate__mapping__revision=mapping,
        candidate__mapping__candidate_type="production_instruction",
    )
    requirement = get_object_or_404(draft.revisions, revision=revision)
    flags = capability_policy(request.user)
    error, response_status, submitted, plan_submission = "", 200, None, None
    try:
        snapshot = _source_snapshot(record, draft.candidate.mapping)
    except (ValidationError, OSError):
        error, response_status = UNAVAILABLE, 503
    return_url = _pane_url(record, mapping, tab, revision)
    if not error and request.method == "POST":
        try:
            with transaction.atomic():
                get_object_or_404(imports.select_for_update(), pk=record.pk)
                cap = "workbook_requirement_edit" if tab == "materials" else "workbook_plan_edit"
                if not capability_policy(request.user)[cap]:
                    raise PermissionDenied
                data = _validate_post(request, tab)
                if tab == "materials":
                    if data["action"] == "variant_save":
                        if not flags["workbook_requirement_edit"]:
                            raise PermissionDenied
                        latest = draft.revisions.order_by("-revision").first()
                        if latest is None or latest.pk != requirement.pk:
                            raise MappingError("stale_materials")
                        if requirement.status == CONFIRMED:
                            raise MappingError("confirmed_requirement")
                        current_material = current_materials(draft)
                        current_material_number = current_material.revision if current_material else 0
                        if _version(data["expected"], zero=True) != current_material_number:
                            raise MappingError("stale_materials")
                        components = parse_components(data["components"])
                        save_variant(owner=request.user, variant_code=data["variant_code"],
                                     name=data["name"], components=components)
                        message = "机型主数据已保存；既有需求和物料版本保持不变。"
                    else:
                        submitted = data["cells"]
                        message = _save_materials(draft, requirement, snapshot, data)
                    next_url = return_url
                else:
                    if data["action"] == "save":
                        plan_submission = data
                    next_plan, message = _save_plan(requirement, data, record.owner_id)
                    next_url = _pane_url(record, mapping, tab, revision, plan=next_plan)
        except MappingError as exc:
            error = ERRORS.get(exc.code, "无法保存该内容。")
            response_status = 409 if exc.code in CONFLICTS else 422
        except VariantCatalogError as exc:
            error, response_status = str(exc), 422
        except ValueError:
            return HttpResponseBadRequest("提交参数无效。")
        else:
            messages.success(request, message)
            return redirect(next_url)

    latest = draft.revisions.order_by("-revision").first()
    context = {
        "business_embed": True, "enterprise_business_pane": True, "record": record, "requirement": requirement,
        "formula_notice": FORMULA_NOTICE,
        "error": error, "mapping": mapping, "mode": tab, "return_url": return_url,
        "requirement_url": _url(record, draft.candidate.mapping, version=revision),
        "requirement_kind": "历史参考" if draft.record_kind == "historical_reference" else "新需求",
        "source_url": reverse("enterprise-workbench-source-detail", args=[record.pk]) + f"?tab=fields&mapping={mapping}",
    }
    if response_status != 503:
        if tab == "materials":
            context["variants"] = load_variants(record.owner_id)
            material = current_materials(draft) if latest.pk == requirement.pk and requirement.status != CONFIRMED else requirement.material_revision
            context.update(
                summary=material_summary(material),
                material_text=submitted if submitted is not None else _material_text(material),
                can_material=flags["workbook_requirement_edit"] and requirement.pk == latest.pk and requirement.status != CONFIRMED,
            )
        else:
            context.update(_plan_context(requirement, selected, flags))
            if context["plan"]:
                context["cached_tokens"] = cached_plan_tokens(context["plan"], record.owner_id)
            if context["can_plan"]:
                context["plan_source_choices"] = plan_source_choices(record.owner_id)
            if plan_submission is not None and error and context["can_plan"]:
                for name, columns, keys, limit in (
                    ("proposals_m", MATERIALS, ("description", "quantity", "unit", "expected_date"), MAX_MATERIALS),
                    ("proposals_o", OPERATIONS, ("description", "sequence"), MAX_OPERATIONS),
                ):
                    rows = _submitted_proposals(plan_submission, columns, keys, limit)
                    if rows is not None:
                        context[name] = rows
                checked = set(plan_submission.getlist("requirement_refs"))
                context["evidence_choices"] = [(name, LABELS[name], name in checked) for name in requirement.evidence]
                context["plan_number"] = _version(plan_submission["expected"], zero=True)
    return render(request, "workbench/enterprise_material_plans.html", context, status=response_status)
