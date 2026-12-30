"""Owner-only read access to registered desktop ArtifactVersion records."""
from io import BytesIO
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import F, OuterRef, Subquery
from django.http import FileResponse, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from workbench.delivery.service import (
    DeliveryConflict,
    DeliveryNotFound,
    get_artifact_preview,
    read_verified_download,
)
from workbench.delivery.storage import DELIVERY_FILES, DeliveryStorageError, resolve_artifact_file
from workbench.models import ArtifactVersion, EventLog, HumanReview, WorkflowStep

from .email_login import is_verified_enterprise_session
from .markdown_preview import render_catalog_markdown
from .policy import can_view_business_workflows, is_enterprise_owner

_TYPE_LABELS = {
    "catalog_html": "商品目录 HTML",
    "catalog_markdown": "商品目录 Markdown",
    "sample_checklist_csv": "样品清单 CSV",
    "sample_checklist_json": "样品清单 JSON",
    "quality_report_json": "质量报告 JSON",
}
_STATUS_LABELS = {
    "draft": "草稿",
    "pending_review": "待审核",
    "approved": "已批准",
    "rejected": "已驳回",
}
_PREVIEW_TYPES = {"catalog_html", "catalog_markdown", "sample_checklist_csv"}
_LIST_LIMIT = 100


def _authorization_response(request):
    if not is_verified_enterprise_session(request):
        next_value = urlencode({"next": request.get_full_path()})
        return redirect(f"{reverse('login')}?{next_value}")
    if not is_enterprise_owner(request.user):
        response = HttpResponseForbidden("无权读取交付版本。")
        response["Cache-Control"] = "no-store"
        return response
    return None


def _registered_versions():
    return ArtifactVersion.objects.select_related(
        "artifact", "artifact__task", "artifact__task__batch"
    ).filter(artifact__artifact_type__in=DELIVERY_FILES).order_by(
        "-created_at", "id"
    )


def _available_versions(versions):
    for version in versions:
        try:
            # Listing performs only the private-root containment and file
            # existence checks. Full content hashing belongs to preview and
            # download, so the index never reads up to 100 whole files.
            path = resolve_artifact_file(version.file_path)
            byte_size = path.stat().st_size
        except (FileNotFoundError, DeliveryStorageError, OSError):
            # An absent or outside-root file is not a usable delivery.
            continue
        yield version, byte_size


def reference_delivery_rows(user):
    if not is_enterprise_owner(user):
        return []
    return [{
        "filename": DELIVERY_FILES[version.artifact.artifact_type],
        "version": version.version,
        "batch_title": version.artifact.task.batch.title,
        "status_label": _STATUS_LABELS.get(version.status, "未知状态"),
        "preview_url": reverse("enterprise-delivery-preview", args=[version.artifact.task_id, version.id])
        if version.artifact.artifact_type in _PREVIEW_TYPES else None,
        "download_url": reverse("enterprise-delivery-download", args=[version.artifact.task_id, version.id]),
    } for version, _ in _available_versions(_registered_versions()[:_LIST_LIMIT])]


def _catalog_conflicts(page, *, include_headers=False):
    """Check current approvals in batches, including files beyond this page."""
    task_ids = {v.artifact.task_id for v in page
                if (v.status == "approved" and v.version == v.artifact.current_version)
                or (include_headers and v.artifact.status == "approved")}
    if not task_ids:
        return set()
    latest = WorkflowStep.objects.filter(
        task_id=OuterRef("task_id"), step_key="generate_deliverables",
    ).order_by("-attempt", "-created_at", "-id").values("id")[:1]
    steps = {
        task: (step, output)
        for task, step, output in WorkflowStep.objects.filter(
            task_id__in=task_ids, pk=Subquery(latest), status="completed",
        ).values_list("task_id", "pk", "output_refs")
    }
    # Independently registered documents have no workflow generation receipt.
    if not steps:
        return set()
    reviews = {}
    for task, refs in EventLog.objects.filter(
        task_id__in=steps, event_type="delivery_bundle_reviewed",
        payload_summary__refs__generation_step_id__in=[step for step, _ in steps.values()],
    ).order_by("created_at", "id").values_list("task_id", "payload_summary__refs"):
        if isinstance(refs, dict) and refs.get("generation_step_id") == steps[task][0]:
            reviews.setdefault(task, refs)

    files = {task: [] for task in steps}
    for task, kind, pk in ArtifactVersion.objects.filter(
        artifact__task_id__in=steps, artifact__artifact_type__in=DELIVERY_FILES,
        artifact__current_version=F("version"), artifact__status="approved", status="approved",
    ).values_list("artifact__task_id", "artifact__artifact_type", "pk"):
        files[task].append((kind, pk))

    conflicts = set()
    for task, (_, output) in steps.items():
        ids = output.get("artifact_version_ids") if isinstance(output, dict) else None
        review = reviews.get(task, {})
        actual = sorted(pk for _, pk in files[task])
        if (not isinstance(ids, list) or len(ids) != len(DELIVERY_FILES)
                or not all(isinstance(pk, str) for pk in ids) or sorted(ids) != actual
                or {kind for kind, _ in files[task]} != set(DELIVERY_FILES)
                or review.get("decision") != "approve" or review.get("artifact_version_ids") != actual):
            conflicts.add(task)
    return conflicts


def _catalog_sources(sources):
    """Only show the identifiers and revision number from a well-formed source."""
    if not isinstance(sources, list):
        return []
    result = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        product, revision, number = source.get("product_id"), source.get("revision_id"), source.get("version")
        if (isinstance(product, str) and 0 < len(product) <= 32
                and isinstance(revision, str) and 0 < len(revision) <= 32
                and type(number) is int and number > 0):
            result.append({"product_id": product, "revision_id": revision, "version": number})
    return result


@require_GET
@never_cache
def version_list(request, *, pane=None):
    denied = _authorization_response(request)
    if denied is not None:
        if pane is None and denied.status_code == 403:
            return render(request, "enterprise_portal/portal_access_denied.html", {
                "reason": "无权读取交付版本。",
            }, status=403)
        return denied
    if request.GET and (set(request.GET) != {"versions_page"} or len(request.GET.getlist("versions_page")) != 1):
        return JsonResponse({"detail": "只接受交付版本页码。"}, status=400)

    page = Paginator(_registered_versions(), _LIST_LIMIT).get_page(request.GET.get("versions_page"))
    link_workflows = pane in (None, "deliverables") and can_view_business_workflows(request.user)
    # A grouped header describes the current artifact even on a page of older versions.
    conflicts = _catalog_conflicts(page, include_headers=pane == "deliverables")
    rows = []
    artifacts = {}
    for version, byte_size in _available_versions(page):
        workflow_id = version.artifact.task_id
        artifact_type = version.artifact.artifact_type
        conflict = (workflow_id in conflicts and version.status == "approved"
                    and version.version == version.artifact.current_version)
        row = {
            "workflow_id": workflow_id,
            "version_id": version.id,
            "batch_title": version.artifact.task.batch.title,
            "artifact_type_label": _TYPE_LABELS[artifact_type],
            "filename": DELIVERY_FILES[artifact_type],
            "version_number": version.version,
            "status_label": "版本待核对" if conflict else _STATUS_LABELS.get(
                version.status, "未知状态" if pane is None else version.status),
            "created_at": version.created_at,
            "byte_size": byte_size,
            "preview_url": (
                reverse("enterprise-delivery-preview", args=[workflow_id, version.id])
                if artifact_type in _PREVIEW_TYPES else None
            ),
            "download_url": reverse(
                "enterprise-delivery-download", args=[workflow_id, version.id]
            ),
        }
        rows.append(row)
        if pane is None:
            row.update({
                "batch_url": reverse("enterprise-workflow-detail", args=[workflow_id]) if link_workflows else None,
                "approved": version.status == "approved" and not conflict,
                "sha256": version.sha256,
                "source_product_versions": _catalog_sources(version.source_product_versions) if link_workflows else [],
            })
        elif pane == "files":
            row.update({
                "id": version.id,
                "kind": "artifact",
                "artifact_type": artifact_type,
                "name": f"{row['artifact_type_label']} · v{version.version}",
                "category": "交付版本",
                "status": row["status_label"],
                "timestamp": timezone.localtime(version.created_at).strftime("%Y-%m-%d %H:%M"),
                "task_title": row["batch_title"],
                "extension": row["filename"].rsplit(".", maxsplit=1)[-1].upper(),
            })
        elif pane == "deliverables":
            artifact = version.artifact
            if artifact.id not in artifacts:
                check_header = workflow_id in conflicts and artifact.status == "approved"
                artifacts[artifact.id] = {
                    "id": artifact.id,
                    "artifact_type_label": _TYPE_LABELS[artifact_type],
                    "current_version": artifact.current_version,
                    "status": "unverified" if check_header else artifact.status,
                    "status_label": "版本待核对" if check_header else _STATUS_LABELS.get(artifact.status, artifact.status),
                    "task": artifact.task,
                    "updated_at": artifact.updated_at,
                    "batch_url": reverse("enterprise-workflow-detail", args=[workflow_id]) if link_workflows else None,
                    "version_rows": [],
                }
            row.update({
                "version": version.version,
                "status": "unverified" if conflict else version.status,
                "sha256": version.sha256,
                "source_product_versions": version.source_product_versions,
            })
            artifacts[artifact.id]["version_rows"].append(row)

    navigation = {"versions_page": page, "unavailable_count": len(page) - len(rows)}
    if pane == "deliverables":
        return render(request, "workbench/enterprise_deliverables.html", {
            **navigation,
            "business_embed": True,
            "enterprise_business_pane": True,
            "artifacts": artifacts.values(),
            "artifact_count": len(artifacts),
            "version_count": len(rows),
        })
    if pane == "files":
        return render(request, "workbench/enterprise_files.html", {
            **navigation,
            "business_embed": True,
            "enterprise_business_pane": True,
            "enterprise_file_browser": True,
            "file_browser_rows": rows,
        })
    return render(request, "enterprise_portal/delivery_versions.html", {
        **navigation,
        "rows": rows,
        "limit": _LIST_LIMIT,
        "workflow_home": reverse("enterprise-home"),
    })


@require_GET
@never_cache
def preview_version(request, workflow_id, version_id):
    denied = _authorization_response(request)
    if denied is not None:
        return denied
    if request.GET:
        return JsonResponse({"detail": "此入口不接受查询参数。"}, status=400)
    try:
        version, content, mime_type = get_artifact_preview(workflow_id, version_id)
    except DeliveryNotFound:
        return HttpResponse("交付版本不存在或文件不可用。", status=404)
    except DeliveryConflict as exc:
        return HttpResponse(str(exc), status=409)

    if version.artifact.artifact_type == "catalog_markdown":
        source = content.decode("utf-8", errors="replace")
        response = render(request, "enterprise_portal/markdown_preview.html", {
            "reading": render_catalog_markdown(source),
            "source": source,
        })
    else:
        response = HttpResponse(content, content_type=mime_type)
    response["Content-Security-Policy"] = (
        "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = (
        f'inline; filename="{DELIVERY_FILES[version.artifact.artifact_type]}"'
    )
    return response


@require_GET
@never_cache
def download_version(request, workflow_id, version_id):
    denied = _authorization_response(request)
    if denied is not None:
        return denied
    if request.GET:
        return JsonResponse({"detail": "此入口不接受查询参数。"}, status=400)
    try:
        _, content, filename = read_verified_download(workflow_id, version_id)
    except DeliveryNotFound:
        return HttpResponse("交付版本不存在或文件不可用。", status=404)
    except DeliveryConflict as exc:
        return HttpResponse(str(exc), status=409)
    response = FileResponse(BytesIO(content), as_attachment=True, filename=filename)
    response["X-Content-Type-Options"] = "nosniff"
    return response

def workflow_delivery_review(workflow_id, status, current_step, *, review_ids=()):
    """Keep a saved review link tied to the generation that issued it."""
    steps = WorkflowStep.objects.filter(task_id=workflow_id, step_key="generate_deliverables").order_by(
        "-attempt", "-created_at", "-id"
    ).values("id", "status", "output_refs")
    step = steps.first()
    historical = bool(review_ids) and (not step or list(review_ids) != [step["id"]])
    unavailable = {"historical": True, "result": "审核记录待核对", "approved": False}
    if historical:
        step = steps.filter(pk=review_ids[0]).first() if len(review_ids) == 1 else None
    if step is None or step["status"] != "completed":
        return unavailable if historical else None
    event = EventLog.objects.filter(
        task_id=workflow_id, event_type="delivery_bundle_reviewed",
        payload_summary__refs__generation_step_id=step["id"],
    ).order_by("created_at", "id").values_list(
        "payload_summary__refs__decision", "payload_summary__refs__artifact_version_ids"
    ).first()
    if event is None:
        if historical:
            return unavailable
        if status != "waiting_human" or current_step != "review_deliverables":
            return None
        if HumanReview.objects.filter(task_id=workflow_id, status__in=["pending", "submitted"]).exists():
            return None
    # Mirror the bundle service's exact-version check without altering the historical decision.
    mismatch = {"result": "审核记录与当前交付版本不一致，请核对版本。", "approved": False} if event else None
    if historical:
        mismatch = unavailable
    refs = step["output_refs"]
    ids = refs.get("artifact_version_ids") if isinstance(refs, dict) else None
    if (not isinstance(ids, list) or len(ids) != len(DELIVERY_FILES)
            or any(not isinstance(item, str) for item in ids) or refs.get("quality_status") != "passed"):
        return mismatch
    expected = "pending_review"
    if event:
        decision, reviewed_ids = event
        if decision not in ("approve", "reject") or reviewed_ids != sorted(ids):
            return mismatch
        expected = "approved" if decision == "approve" else "rejected"
    versions = ArtifactVersion.objects.filter(pk__in=ids, status=expected, artifact__task_id=workflow_id)
    # Historical decisions refer to their own exact version set, never the current artifact headers.
    if not historical:
        versions = versions.filter(artifact__status=expected, artifact__current_version=F("version"))
    versions = list(versions.order_by("artifact__artifact_type").values("id", "version", "artifact__artifact_type"))
    if {version["artifact__artifact_type"] for version in versions} != set(DELIVERY_FILES):
        return mismatch
    if event:
        return {
            "result": _STATUS_LABELS[expected], "approved": not historical and expected == "approved",
            "historical": historical, "numbers": sorted({version["version"] for version in versions}),
        }
    return {
        "step_id": step["id"],
        "versions": [
            {"id": version["id"], "number": version["version"], "label": _TYPE_LABELS[version["artifact__artifact_type"]],
             "preview": version["artifact__artifact_type"] in _PREVIEW_TYPES}
            for version in versions
        ],
    }
