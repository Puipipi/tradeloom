"""Validate and freeze selected private workbook references for each plan row."""

import re

from django.core.exceptions import ValidationError

from workbench.execution_plans.schemas import MAX_ITEM_REFS, MAX_SOURCE_INPUTS
from workbench.execution_plans.service import _bounded_typed_value
from workbench.intake.mapping import fingerprint
from workbench.intake.schemas import FIELD_SCHEMAS, SCHEMA_VERSION, MappingError

from .models import WorkbookPlanSourceCandidate
from .source_fields import TYPE_FIELDS, TYPE_LABELS, VALUE_STATES, _mapping_url, _source_snapshot, formula_notice

PLAN_TYPES = ("commercial_source", "labor_analysis")
SOURCE_TOKEN = re.compile(r"([a-f0-9]{32}):([a-z][a-z0-9_]{0,63}):([1-9][0-9]?):([A-Z]{1,3}[1-9][0-9]{0,6})")


def _owned_sources(owner_id):
    return WorkbookPlanSourceCandidate.objects.filter(
        mapping__workbook__owner_id=owner_id, mapping__candidate_type__in=PLAN_TYPES,
    ).select_related("mapping__snapshot__source", "mapping__workbook")


def _token(candidate, field, sheet_index, coordinate):
    return f"{candidate.pk}:{field}:{sheet_index}:{coordinate}"


def cached_plan_tokens(plan, owner_id):
    # Frozen plans keep the value and token. Read formula status from the
    # original owner-scoped candidates in a single query across all rows.
    wanted = {source["candidate_id"] for row in plan.materials + plan.operations
              for source in row.get("supporting_sources", []) if source.get("candidate_id")}
    tokens = set()
    candidates = _owned_sources(owner_id).filter(pk__in=wanted).select_related(None).only("pk", "provenance")
    for candidate in candidates:
        provenance = candidate.provenance if isinstance(candidate.provenance, dict) else {}
        for field, refs in provenance.items():
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if formula_notice(ref) and ref.get("sheet_index") and ref.get("coordinate"):
                    tokens.add(_token(candidate, field, ref["sheet_index"], ref["coordinate"]))
    return tokens


def plan_source_choices(owner_id):
    choices = []
    for candidate in _owned_sources(owner_id).order_by("-created_at", "pk"):
        mapping = candidate.mapping
        fields = TYPE_FIELDS[mapping.candidate_type]
        options = {}
        for field, refs in candidate.provenance.items():
            if field in fields and refs:
                options[field] = {
                    "label": fields[field],
                    "cells": [
                        {
                            "label": f'{ref["sheet_title"]} · {ref["coordinate"]}',
                            "token": _token(candidate, field, ref["sheet_index"], ref["coordinate"]),
                        }
                        for ref in refs
                    ],
                }
        choices.append({
            "id": candidate.pk, "type": mapping.candidate_type, "fields": options,
            "label": f"{mapping.workbook.display_name} · 映射 v{mapping.revision}",
        })
    return choices


def source_tokens(raw):
    if len(raw) > 100_000:
        raise MappingError("invalid_execution_source")
    return [token.strip() for token in raw.split(",") if token.strip()]


def _reference(candidate, field, sheet_index, coordinate):
    mapping = candidate.mapping
    snapshot = mapping.snapshot
    source = snapshot.source
    candidate_type = mapping.candidate_type
    field_type = FIELD_SCHEMAS[candidate_type].get(field)
    payload = candidate.typed_payload
    if (not field_type or payload.get("schema_version") != SCHEMA_VERSION
            or payload.get("candidate_type") != candidate_type
            or mapping.mapping.get("candidate_type") != candidate_type
            or mapping.mapping.get("source_sha256") != source.sha256):
        raise MappingError("invalid_execution_source")
    selected_cells = mapping.mapping.get("fields", {}).get(field, {}).get("cells", [])
    if selected_cells.count({"sheet_index": sheet_index, "coordinate": coordinate}) != 1:
        raise MappingError("invalid_execution_source")
    locators = candidate.provenance.get(field, [])
    matches = [
        index for index, ref in enumerate(locators)
        if ref.get("source_id") == source.pk and ref.get("source_sha256") == source.sha256
        and ref.get("snapshot_id") == snapshot.pk and ref.get("sheet_index") == sheet_index
        and ref.get("coordinate") == coordinate
    ]
    values = payload.get("fields", {}).get(field, [])
    if len(matches) != 1 or len(locators) != len(values):
        raise MappingError("invalid_execution_source")
    typed = values[matches[0]]
    if typed.get("type") != field_type or typed.get("state") not in VALUE_STATES:
        raise MappingError("invalid_execution_source")
    sheet = snapshot.sheets.filter(sheet_index=sheet_index).first()
    cell = sheet.cells.filter(coordinate=coordinate).values_list("pk", flat=True).first() if sheet else None
    if not cell:
        raise MappingError("invalid_execution_source")

    token = _token(candidate, field, sheet_index, coordinate)
    evidence_id = fingerprint({"token": token, "snapshot": snapshot.pk})[:32]
    column, row = re.fullmatch(r"([A-Z]+)([0-9]+)", coordinate).groups()
    index = 0
    for char in column:
        index = index * 26 + ord(char) - 64
    return {
        "token": token, "candidate_id": candidate.pk, "candidate_type": candidate_type,
        "source_label": TYPE_LABELS[candidate_type], "source_display_name": mapping.workbook.display_name,
        "mapping_id": mapping.pk, "mapping_revision": mapping.revision, "source_id": source.pk,
        "source_sha256": source.sha256, "snapshot_id": snapshot.pk,
        "field_key": field, "field_label": TYPE_FIELDS[candidate_type][field],
        "evidence_id": evidence_id, "evidence_status": "unverified",
        "sheet_index": sheet_index, "sheet_title": sheet.title, "coordinate": coordinate,
        "typed_value": _bounded_typed_value(typed), "value_state_label": VALUE_STATES[typed["state"]],
        "value_refs": [{"cell_id": cell, "snapshot_id": snapshot.pk, "sheet_index": sheet_index, "coordinate": coordinate}],
        "source_url": _mapping_url(mapping.workbook, mapping.revision, candidate_type)
                      + f"&sheet={sheet_index}&row={row}&column={index}",
    }


def bind_source_selections(owner_id, selections):
    """Resolve only server-owned, exact candidate-field-cell tuples."""
    matches = {}
    for tokens in selections:
        if len(tokens) > MAX_SOURCE_INPUTS * MAX_ITEM_REFS or len(tokens) != len(set(tokens)):
            raise MappingError("invalid_execution_source")
        for token in tokens:
            match = SOURCE_TOKEN.fullmatch(token)
            if match is None:
                raise MappingError("invalid_execution_source")
            matches[token] = match.groups()
    wanted = {match[0] for match in matches.values()}
    candidates = {candidate.pk: candidate for candidate in _owned_sources(owner_id).filter(pk__in=wanted)}
    if set(candidates) != wanted:
        raise MappingError("invalid_execution_source")
    checked = set()
    frozen = {}
    for token, (candidate_id, field, sheet, coordinate) in matches.items():
        candidate = candidates[candidate_id]
        mapping = candidate.mapping
        if mapping.pk not in checked:
            try:
                _source_snapshot(mapping.workbook, mapping)
            except (ValidationError, OSError):
                raise MappingError("invalid_execution_source") from None
            checked.add(mapping.pk)
        frozen[token] = _reference(candidate, field, int(sheet), coordinate)
    result = []
    for tokens in selections:
        entries = [frozen[token] for token in tokens]
        groups = {}
        for entry in entries:
            key = (entry["candidate_id"], entry["field_key"])
            groups.setdefault(key, []).append(entry["evidence_id"])
        if len(groups) > MAX_SOURCE_INPUTS or any(len(ids) > MAX_ITEM_REFS for ids in groups.values()):
            raise MappingError("invalid_execution_source")
        result.append(([
            {"candidate_id": candidate_id, "field_key": field, "evidence_ids": ids}
            for (candidate_id, field), ids in groups.items()
        ], entries))
    return result
