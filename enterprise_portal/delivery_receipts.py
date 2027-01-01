"""Read-only evidence for the current internal bundle, never external customer acceptance."""
from collections import defaultdict
import re

from django.db.models import Exists, F, OuterRef, Q, Subquery

from workbench.delivery.storage import DELIVERY_FILES
from workbench.models import ArtifactVersion, EventLog, HumanReview, SubTask, WorkflowStep


GENERATE = "generate_deliverables"
REVIEW = "delivery_bundle_reviewed"
COMPLETE = "workflow_delivery_completed"


def _empty(stage):
    return {
        "stage": stage, "generated": False, "catalog_approved": False, "approved": False,
        "verified": False, "can_complete": False,
        "items": {kind: {"stage": stage, "version": None, "internal_receipt": False}
                  for kind in DELIVERY_FILES},
    }


def _ids(value):
    if (not isinstance(value, list) or len(value) > len(DELIVERY_FILES)
            or not all(isinstance(pk, str) and pk.strip() for pk in value)
            or len(set(value)) != len(value)):
        return []
    return value


def _event(events, before, after):
    if len(events) != 1:
        return {}, None
    actor, payload, created, subtask = events[0]
    if (subtask is not None or not actor.strip() or not isinstance(payload, dict)
            or not isinstance(payload.get("refs"), dict)
            or payload.get("from_status", before) != before or payload.get("to_status", after) != after):
        return {}, None
    return payload["refs"], created


def _bundle(step, files, reviews, completions):
    # Presence in a completed generation is a candidate, not a positive review or receipt.
    result = _empty("unverified")
    result["generated"] = True
    output = step["output_refs"]
    if not isinstance(output, dict) or output.get("quality_status", "passed") != "passed":
        return result
    ids = _ids(output.get("artifact_version_ids"))
    refs = step["task__result_refs"]
    if (not isinstance(refs, dict) or not isinstance(output.get("source_product_versions", []), list)
            or refs.get("delivery_bundle_step_id", step["pk"]) != step["pk"]
            or refs.get("delivery_quality_status", "passed") != "passed"
            or sorted(_ids(refs.get("delivery_version_ids", ids))) != sorted(ids)):
        return result
    by_kind = output.get("artifact_versions", {})
    current = {}
    for kind, item in result["items"].items():
        if len(files[kind]) != 1:
            continue
        pk, number, status, header, digest, sources, generation, task, batch = files[kind][0]
        if (pk not in ids or number < 1 or header != status
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or sources != output.get("source_product_versions", [])
                or generation not in (None, step["pk"]) or task not in (None, step["task_id"])
                or batch not in (None, step["task__batch_id"])
                or ("artifact_versions" in output and (not isinstance(by_kind, dict) or by_kind.get(kind) != pk))):
            continue
        current[kind] = pk
        item.update(stage="candidate", version=number)
    if (len(current) != len(DELIVERY_FILES) or sorted(current.values()) != sorted(ids)
            or ("artifact_versions" in output and by_kind != current)):
        return result
    if not reviews:
        if (output.get("quality_status") == "passed" and not completions
                and all(rows[0][2] == "pending_review" for rows in files.values())):
            result["stage"] = "candidate"
        return result

    expected = "rejected" if all(rows[0][2] == "rejected" for rows in files.values()) else "approved"
    decision = "reject" if expected == "rejected" else "approve"
    review, reviewed_at = _event(reviews, "pending_review", expected)
    reviewer = review.get("reviewer")
    if (review.get("decision") != decision or review.get("generation_step_id") != step["pk"]
            or review.get("artifact_version_ids") != sorted(ids)
            or reviewed_at < step["created_at"] or (step["finished_at"] and reviewed_at < step["finished_at"])
            or any(rows[0][2] != expected for rows in files.values())):
        return result
    # Early catalogs recorded an exact version decision without QA or a reviewer.
    # Preserve that file label only. It cannot authorize completion or an idempotent replay.
    if "quality_status" not in output and "reviewer" not in review:
        result["catalog_approved"] = expected == "approved"
        return result
    if (output.get("quality_status") != "passed" or not isinstance(reviewer, str)
            or not reviewer.strip() or len(reviewer) > 120):
        return result
    if expected == "rejected":
        result["stage"] = "rejected"
        for item in result["items"].values():
            item["stage"] = "rejected"
        return result
    result.update(catalog_approved=True, approved=True)
    for item in result["items"].values():
        item["stage"] = "approved"
    if not completions:
        result["stage"] = "approved"
        result["can_complete"] = (step["task__status"] == "running"
                                  and step["task__current_step"] == "complete_workflow" and not step["blocked"])
        return result

    receipt, completed_at = _event(completions, "running", "completed")
    if receipt.get("workflow_step_id") != step["pk"] or completed_at < reviewed_at:
        return result
    received = _ids(receipt.get("artifact_version_ids"))
    if not set(received).issubset(ids):
        return result
    # A partial internal acknowledgement cannot settle the other rows or the workflow.
    for kind, pk in current.items():
        if pk in received:
            result["items"][kind].update(stage="receipt", internal_receipt=True)
    if (sorted(received) == sorted(ids) and not step["blocked"]
            and step["task__status"] == step["task__current_step"] == "completed"):
        result.update(stage="verified", verified=True)
        for item in result["items"].values():
            item["stage"] = "verified"
    return result


def workflow_receipts(workflow_ids):
    """Batch projection for already authorized workflows. No paths, actors, notes or file contents."""
    result = {task: _empty("draft") for task in workflow_ids}
    if not result:
        return result
    latest = WorkflowStep.objects.filter(
        task_id=OuterRef("task_id"), step_key=GENERATE,
    ).order_by("-attempt", "-created_at", "-id").values("id")[:1]
    unfinished = SubTask.objects.filter(task_id=OuterRef("task_id")).exclude(status="completed")
    pending = HumanReview.objects.filter(task_id=OuterRef("task_id"), status__in=("pending", "submitted"))
    steps = {}
    for step in WorkflowStep.objects.filter(task_id__in=result, pk=Subquery(latest)).annotate(
        blocked=Exists(unfinished) | Exists(pending),
    ).values("pk", "task_id", "task__status", "task__current_step", "task__batch_id", "task__result_refs",
             "status", "created_at", "finished_at", "output_refs", "blocked"):
        task = step["task_id"]
        if step["status"] == "completed":
            steps[task] = step
        else:
            stage = {"queued": "requested", "running": "processing", "draft": "draft"}.get(step["status"], "unverified")
            result[task] = _empty(stage)
    if not steps:
        return result

    reviews, completions = defaultdict(list), defaultdict(list)
    for task, kind, actor, payload, when, subtask in EventLog.objects.filter(
        Q(event_type=COMPLETE) | Q(event_type=REVIEW, payload_summary__refs__generation_step_id__in=[
            step["pk"] for step in steps.values()
        ]), task_id__in=steps,
    ).values_list("task_id", "event_type", "actor", "payload_summary", "created_at", "subtask_id"):
        if kind == REVIEW:
            if payload["refs"]["generation_step_id"] == steps[task]["pk"]:
                reviews[task].append((actor, payload, when, subtask))
        else:
            completions[task].append((actor, payload, when, subtask))

    files = defaultdict(lambda: defaultdict(list))
    for task, kind, *row in ArtifactVersion.objects.filter(
        artifact__task_id__in=steps, artifact__artifact_type__in=DELIVERY_FILES, artifact__current_version=F("version"),
    ).values_list("artifact__task_id", "artifact__artifact_type", "pk", "version", "status", "artifact__status",
                  "sha256", "source_product_versions", "snapshot__generation_step_id",
                  "snapshot__workflow_task_id", "snapshot__batch_id"):
        files[task][kind].append(row)
    for task, step in steps.items():
        result[task] = _bundle(step, files[task], reviews[task], completions[task])
    return result
