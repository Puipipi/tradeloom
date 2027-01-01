"""Production requirements over an enterprise owner's private workbook candidates."""

import re
from types import SimpleNamespace
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from workbench.intake.mapping import fingerprint
from workbench.intake.narrative_storage import MAX_EVIDENCE_LINE_SPAN, prepare_narrative
from workbench.intake.schemas import MappingError
from workbench.models import ProductionRequirementDraft, ProductionRequirementRevision
from workbench.requirements.calculations import packaging_check, source_arithmetic_check
from workbench.requirements.schemas import REQUIREMENT_FIELDS, validate_requirement_fields
from workbench.requirements.service import seed_revision_from_candidate

from .models import WorkbookProductionCandidate, WorkbookRequirementDraft
from .policy import capability_policy
from .source_fields import CACHE_WARNINGS, FIELD_LABELS, VALUE_STATES, _mapping_url, _source_snapshot, formula_notice
from .workbooks import UNAVAILABLE, own_imports

KINDS = {"new_demand": "新需求", "historical_reference": "历史参考"}
STATUS = ProductionRequirementRevision.Status
LABELS = {**FIELD_LABELS, "customer_ref": "客户引用", "item_ref": "商品引用"}
GROUPS = (
    ("基本信息", ("source_order_reference", "description", "specification", "color", "customer_ref", "item_ref")),
    ("数量与包装", ("quantity", "unit", "pack_quantity", "pack_unit", "carton_count", "packing", "barcode_requirement")),
    ("交付要求", ("due_date", "requirement_text")),
)
FIELD_KEYS = {
    name + "_" + field for field in REQUIREMENT_FIELDS for name in ("field", "evidence", "start", "end")
}
ERRORS = {
    "stale_requirement": "生产要求已有新版本，请重新打开当前版本。",
    "requirement_exists": "该候选已经按另一用途建立要求，原用途保留。",
    "already_confirmed": "此版本已确认。",
    "requirement_lines_blocked": "物料明细仍有阻断问题，请核对后再确认。",
    "stale_requirement_materials": "物料明细已更新，本次未确认。请打开物料明细核对最新内容，再确认生产要求。",
    "requirement_variant_disabled": "物料明细中有机型已停用，请改用已启用的机型并重新保存物料明细。",
    "requirement_variant_changed": "机型或组件清单已变化，请在物料明细中重新保存并核对组件和用量。",
    "requirement_item_disabled": "明细中的物料已停用，请换用有效物料并重新保存物料明细。",
    "requirement_item_changed": "物料匹配结果或单位已变化，请重新保存物料明细并核对编码、单位和提示。",
    "requirement_lines_need_confirmation": "物料明细含待确认提示，请逐项核对并明确确认后再继续。",
    "unresolved_requirement": "仍有待确认字段，请补齐可定位的依据后再确认。",
    "invalid_requirement_evidence": "修改依据或行范围无效，请核对后重试。",
    "requirement_source_value_mismatch": "填写内容与该候选唯一有效的原始单元格值不一致。",
    "invalid_requirement_fields": "字段格式无效。请核对日期、文字和非负十进制数值。",
}
REASONS = {
    **VALUE_STATES, **CACHE_WARNINGS, "missing": "尚未提供", "invalid": "来源格式无效",
    "missing_value": "未填写有效内容", "source_value_unresolved": "来源值暂不能用于此字段",
    "unverified_proposal": "修改依据待补充",
}


def _number(value, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        raise ValueError
    return int(value)


def _url(record, mapping=None, **query):
    params = {"tab": "requirements"}
    if mapping is not None:
        params["mapping"] = mapping.revision
    return reverse("enterprise-workbench-source-detail", args=[record.pk]) + "?" + urlencode({**params, **query})


def _seed(candidate):
    # This is only the typed input contract of the existing requirement domain.
    # It creates no global IntakeCandidate or global evidence rows.
    mapping = candidate.mapping
    return seed_revision_from_candidate(SimpleNamespace(
        candidate_type="production_instruction", mapping_revision=mapping, typed_payload=candidate.typed_payload,
        provenance=candidate.provenance, source_sha256=mapping.snapshot.source.sha256,
    ))


def _source_evidence(locator):
    return {"kind": "source_record", **locator}


def _draft(candidate, kind):
    if kind not in ProductionRequirementDraft.RecordKind.values:
        raise MappingError("invalid_requirement")
    existing = WorkbookRequirementDraft.objects.filter(candidate=candidate).first()
    if existing is not None:
        if existing.record_kind != kind:
            raise MappingError("requirement_exists")
        return "生产需求草稿已存在。"
    fields, unresolved, sources = _seed(candidate)
    draft = WorkbookRequirementDraft.objects.create(candidate=candidate, record_kind=kind)
    draft.revisions.create(
        revision=1, fields=fields, unresolved_fields=unresolved,
        evidence={field: _source_evidence(locator) for field, locator in sources.items()},
        status=STATUS.NEEDS_CONFIRMATION, operation_hash=fingerprint({"action": "draft", "kind": kind}),
    )
    return "生产需求草稿已建立。"


def _fields_from_form(data):
    fields = {}
    for field, kind in REQUIREMENT_FIELDS.items():
        value = data[f"field_{field}"].replace("\r\n", "\n").replace("\r", "\n")
        if not value.strip():
            value = None
        elif kind == "customer_ref":
            value = {"doctype": "Customer", "name": value.strip()}
        elif kind == "item_ref":
            value = {"doctype": "Item", "name": value.strip()}
        elif kind != "text":
            value = value.strip()
        fields[field] = value
    return validate_requirement_fields(fields, allow_partial=False)


def _change_evidence(draft, selected, start, end, field, desired, seed_fields, seed_sources):
    if selected == "source":
        if start or end:
            raise MappingError("invalid_requirement_evidence")
        if field not in seed_sources or desired != seed_fields[field]:
            raise MappingError("requirement_source_value_mismatch")
        return _source_evidence(seed_sources[field])
    try:
        if not selected.startswith("note:"):
            raise ValueError
        note_id, first, last = _number(selected[5:]), _number(start), _number(end)
    except ValueError:
        raise MappingError("invalid_requirement_evidence") from None
    note = draft.notes.only("line_count").filter(pk=note_id).first()
    if note is None or not first <= last <= note.line_count or last - first + 1 > MAX_EVIDENCE_LINE_SPAN:
        raise MappingError("invalid_requirement_evidence")
    return {"kind": "operator_statement", "note_id": note_id, "line_start": first, "line_end": last}


def _revise(draft, previous, fields, selections, operation):
    seed_fields, _, seed_sources = _seed(draft.candidate)
    unresolved = dict(previous.unresolved_fields)
    evidence = dict(previous.evidence)
    changed = False
    for field, desired in fields.items():
        selected, start, end = selections[field]
        original = previous.fields[field]
        if isinstance(original, str):
            original = original.replace("\r\n", "\n").replace("\r", "\n")
        if not selected and (start or end):
            raise MappingError("invalid_requirement_evidence")
        if desired == original and not selected:
            continue
        changed = True
        unresolved.pop(field, None)
        evidence.pop(field, None)
        if selected:
            evidence[field] = _change_evidence(
                draft, selected, start, end, field, desired, seed_fields, seed_sources,
            )
        if desired is None and field not in {"customer_ref", "item_ref"} and selected:
            unresolved[field] = {"states": ["missing_value"], "source_refs": []}
        elif not selected:
            unresolved[field] = {"states": ["unverified_proposal"], "source_refs": []}
    if not changed:
        return previous, "没有检测到字段变化。"
    pair = previous.confirmed_unit_pair
    if any(fields[field] != previous.fields[field] for field in ("unit", "pack_unit")):
        pair = None
    return draft.revisions.create(
        revision=previous.revision + 1, fields=fields, unresolved_fields=unresolved,
        evidence=evidence, confirmed_unit_pair=pair, status=STATUS.NEEDS_CONFIRMATION,
        operation_hash=operation,
    ), "已保存为新版本。"


def _confirm(draft, current, follow_pair, operation, confirm_line_prompts=False, *, material_version=None):
    if current.status == STATUS.CONFIRMED:
        raise MappingError("already_confirmed")
    from .material_plans import current_materials, material_summary, verify_material_catalog
    material_revision = current_materials(draft)
    summary = material_summary(material_revision)
    if material_version is not None and material_version != summary["revision"]:
        raise MappingError("stale_requirement_materials")
    if summary["blocked"]:
        raise MappingError("requirement_lines_blocked")
    if summary["lines"]:
        verify_material_catalog(summary["lines"], draft.candidate.mapping.workbook.owner_id)
    if summary["confirm_prompts"] and not confirm_line_prompts:
        raise MappingError("requirement_lines_need_confirmation")
    delegated_fields = {}
    lines = material_revision.lines if material_revision else []
    if lines and all(isinstance(row.get("unit"), str) and row["unit"].strip()
                     and isinstance(row.get("source", {}).get("unit"), dict) for row in lines):
        if current.fields.get("unit") is None or "unit" in current.unresolved_fields:
            delegated_fields["unit"] = {
                "state": "delegated_to_lines", "material_revision": material_revision.pk,
                "line_count": len(lines),
            }
    unresolved = set(current.unresolved_fields) - set(delegated_fields)
    if current.fields.get("unit") is None and "unit" not in delegated_fields:
        unresolved.add("unit")
    if unresolved:
        raise MappingError("unresolved_requirement")
    pair = None
    if follow_pair:
        pair = {key: current.fields[key] for key in ("unit", "pack_unit")}
        if not all(isinstance(value, str) and value for value in pair.values()):
            raise MappingError("invalid_requirement")
    return draft.revisions.create(
        revision=current.revision + 1, fields=current.fields, unresolved_fields={}, evidence=current.evidence,
        confirmed_unit_pair=pair, delegated_fields=delegated_fields, status=STATUS.CONFIRMED,
        operation_hash=operation, material_revision=material_revision,
    ), "此版本已确认（本地）。"


def _post(request, candidate, caps):
    data = request.POST
    action = data.get("action")
    forms = {"draft": {"record_kind"}, "note": set(), "save": {"version", *FIELD_KEYS}, "confirm": {"version"}}
    if action not in forms:
        raise ValueError
    capability = "workbook_requirement_confirm" if action == "confirm" else "workbook_requirement_edit"
    if not caps[capability]:
        raise PermissionDenied
    posted = set(data) - {"csrfmiddlewaretoken", "action"}
    expected = forms[action]
    if action == "confirm" and "material_version" in posted:
        expected.add("material_version")
    if action == "confirm" and "unit_pair" in posted:
        expected |= {"unit_pair"}
    if action == "confirm" and "confirm_line_prompts" in posted:
        expected |= {"confirm_line_prompts"}
        if data.get("confirm_line_prompts") != "1":
            raise ValueError
    if posted != expected or any(len(data.getlist(key)) != 1 for key in data):
        raise ValueError
    if (action == "note" and (set(request.FILES) != {"statement"} or len(request.FILES.getlist("statement")) != 1)
            or (action != "note" and request.FILES)):
        raise ValueError
    if action == "draft":
        return None, _draft(candidate, data["record_kind"])
    draft = get_object_or_404(WorkbookRequirementDraft.objects, candidate=candidate)
    if action == "note":
        prepared = prepare_narrative(request.FILES["statement"])
        _, created = draft.notes.get_or_create(sha256=prepared["sha256"], defaults={
            "display_name": prepared["display_name"], "text": prepared["content"].decode("utf-8"),
            "line_count": prepared["line_count"],
        })
        return None, "文字依据已保存。" if created else "该文字依据已存在。"

    revision = _number(data["version"])
    previous = draft.revisions.order_by("-revision").first()
    if action == "save":
        fields = _fields_from_form(data)
        selections = {name: tuple(data[f"{prefix}_{name}"] for prefix in ("evidence", "start", "end"))
                      for name in REQUIREMENT_FIELDS}
        operation = fingerprint({"action": action, "version": revision, "fields": fields, "selections": selections})
    else:
        if data.get("unit_pair", "") not in {"", "1"}:
            raise ValueError
        follow_pair = data.get("unit_pair") == "1"
        confirm_line_prompts = data.get("confirm_line_prompts") == "1"
        confirmation = {"action": action, "version": revision, "unit_pair": follow_pair,
                        "confirm_line_prompts": confirm_line_prompts}
        # Older clients post only the requirement version. Preserve their replay keys.
        material_version = None
        if "material_version" in data:
            raw = data["material_version"]
            material_version = 0 if raw == "0" else _number(raw)
            confirmation["material_version"] = material_version
        operation = fingerprint(confirmation)
    replay = draft.revisions.filter(revision=revision + 1, operation_hash=operation).first()
    if replay is not None:
        return replay.revision, "该操作已保存。"
    if previous is None or revision != previous.revision:
        raise MappingError("stale_requirement")
    if action == "save":
        result, message = _revise(draft, previous, fields, selections, operation)
    else:
        result, message = _confirm(draft, previous, follow_pair, operation, confirm_line_prompts,
                                   material_version=material_version)
    return result.revision, message


def _detail_context(record, candidate, view_version, note_id, line):
    draft = WorkbookRequirementDraft.objects.filter(candidate=candidate).first()
    if draft is None:
        if view_version or note_id:
            raise Http404
        return {}
    history = draft.revisions.order_by("-revision")
    current = history.first()
    revision = get_object_or_404(history, revision=view_version) if view_version else current
    notes = list(draft.notes.order_by("pk").values("pk", "display_name", "line_count"))
    notes_by_id = {note["pk"]: note for note in notes}
    note = get_object_or_404(draft.notes, pk=note_id) if note_id else None
    note_lines = []
    if note:
        note_lines = list(enumerate(note.text.splitlines()[line - 1:line + 29], line))
    from workbench.materials.catalog import CATALOG_DISCLAIMER, material_items
    from workbench.materials.rules import material_check
    groups = []
    for title, fields in GROUPS:
        entries = []
        for name in fields:
            value = revision.fields[name]
            source = revision.evidence.get(name)
            href = None
            note_source = None
            if source and source["kind"] == "source_record":
                column, row = re.fullmatch(r"([A-Z]+)([0-9]+)", source["coordinate"]).groups()
                index = 0
                for char in column:
                    index = index * 26 + ord(char) - 64
                href = _mapping_url(record, candidate.mapping.revision) + "&" + urlencode(
                    {"sheet": source["sheet_index"], "row": row, "column": index},
                )
            elif source and source["kind"] == "operator_statement":
                note_source = notes_by_id.get(source["note_id"])
                if note_source:
                    href = _url(record, candidate.mapping, version=revision.revision,
                                note=source["note_id"], line=source["line_start"]) + "#intake-requirement-note"
            entries.append({
                "name": name, "label": LABELS[name], "kind": REQUIREMENT_FIELDS[name],
                "value": value.get("name") if isinstance(value, dict) else value,
                "source": source, "source_url": href, "source_note": note_source,
                "formula_notice": formula_notice(source),
                "reasons": [REASONS.get(state, "待核对") for state in
                            revision.unresolved_fields.get(name, {}).get("states", [])],
                "multiline": name in {"description", "specification", "packing", "barcode_requirement", "requirement_text"},
            })
        groups.append((title, entries))
    from .material_plans import current_materials, material_summary
    material_revision = revision.material_revision if revision.status == STATUS.CONFIRMED else (
        current_materials(draft) if revision.pk == current.pk else None
    )
    material_lines = material_revision.lines if material_revision else []
    unit_can_delegate = bool(material_lines) and all(
        isinstance(row.get("unit"), str) and row["unit"].strip()
        and isinstance(row.get("source", {}).get("unit"), dict) for row in material_lines
    )
    confirm_unresolved = set(revision.unresolved_fields)
    if unit_can_delegate:
        confirm_unresolved.discard("unit")
    if revision.fields.get("unit") is None and not unit_can_delegate:
        confirm_unresolved.add("unit")
    return {
        "draft": draft, "kind_label": KINDS[draft.record_kind], "revision": revision,
        "current": current, "is_current": revision.pk == current.pk, "history": history,
        "notes": notes, "note": note, "note_lines": note_lines, "note_line": line,
        "groups": groups, "arithmetic": source_arithmetic_check(revision.fields), "packaging": packaging_check(revision),
        "has_pair": bool(revision.fields["unit"] and revision.fields["pack_unit"]),
        "delegated_fields": revision.delegated_fields,
        "confirm_unresolved": bool(confirm_unresolved),
        "material_summary": material_summary(material_revision),
        "reference_items": material_items(), "reference_disclaimer": CATALOG_DISCLAIMER,
        "reference_check": material_check(revision.fields),
    }


def requirements_page(request, import_id):
    imports = own_imports(request)
    if set(request.GET) - {"tab", "mapping", "version", "note", "line"} or any(
        len(request.GET.getlist(key)) != 1 for key in request.GET
    ):
        return HttpResponseBadRequest("生产要求参数无效。")
    try:
        mapping_revision, view_version, note_id = (
            _number(request.GET.get(key), optional=True) for key in ("mapping", "version", "note")
        )
        line = _number(request.GET.get("line", "1"))
    except ValueError:
        return HttpResponseBadRequest("生产要求参数无效。")
    record = get_object_or_404(imports, pk=import_id)
    candidates = WorkbookProductionCandidate.objects.filter(mapping__workbook=record, mapping__candidate_type="production_instruction").select_related(
        "mapping__snapshot__source", "requirement",
    ).order_by("-mapping__revision")
    candidate = (get_object_or_404(candidates, mapping__revision=mapping_revision)
                 if mapping_revision is not None else candidates.first())
    caps = capability_policy(request.user)
    error, status = "", 200
    try:
        _source_snapshot(record, candidate.mapping if candidate else None)
    except (ValidationError, OSError):
        error, status = UNAVAILABLE, 503

    if not error and request.method == "POST":
        if mapping_revision is None:
            return HttpResponseBadRequest("请先选择生产指令候选。")
        try:
            with transaction.atomic():
                get_object_or_404(imports.select_for_update(), pk=record.pk)
                version, message = _post(request, candidate, capability_policy(request.user))
        except MappingError as exc:
            error = ERRORS.get(exc.code, "生产要求操作无效。")
            status = 409 if exc.code in {
                "stale_requirement", "requirement_exists", "already_confirmed", "unresolved_requirement",
                "requirement_lines_blocked", "requirement_lines_need_confirmation",
                "requirement_variant_disabled", "requirement_variant_changed", "stale_requirement_materials",
                "requirement_item_disabled", "requirement_item_changed",
            } else 422
        except ValidationError as exc:
            error, status = exc.messages[0], 422
        except ValueError:
            return HttpResponseBadRequest("生产要求提交参数无效。")
        else:
            messages.success(request, message)
            return redirect(_url(record, candidate.mapping, **({"version": version} if version else {})))

    context = {
        "business_embed": True, "enterprise_business_pane": True, "record": record, "error": error,
        "candidate": candidate, "candidates": candidates if status != 503 else (),
        "can_edit": caps["workbook_requirement_edit"], "can_confirm": caps["workbook_requirement_confirm"],
    }
    if status != 503:
        if candidate is not None:
            context.update(_detail_context(record, candidate, view_version, note_id, line))
        elif view_version or note_id:
            raise Http404
    return render(request, "workbench/enterprise_production_requirements.html", context, status=status)
