"""Private, append-only judgement history for generated workbook candidates."""

import re
import uuid

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .models import WorkbookCandidateLink, WorkbookFieldMapping
from .source_fields import TYPE_LABELS
from .workbooks import own_imports


def links_page(request, import_id):
    imports = own_imports(request)
    record = get_object_or_404(imports, pk=import_id)
    candidates = WorkbookFieldMapping.objects.filter(workbook__in=imports).filter(
        Q(candidate__isnull=False) | Q(plan_source_candidate__isnull=False),
    )
    query = request.GET
    page_keys = {"source_page", "target_page", "history_page"}
    if (set(query) - ({"tab"} | page_keys)
            or any(len(query.getlist(key)) != 1 for key in query)
            or any(not re.fullmatch(r"[1-9][0-9]{0,4}", query[key]) for key in page_keys & set(query))):
        return HttpResponseBadRequest("关联页参数无效。")
    url = reverse("enterprise-workbench-source-detail", args=[record.pk]) + "?tab=links"
    decisions = dict(WorkbookCandidateLink._meta.get_field("decision").choices)
    if request.method == "POST":
        form = request.POST
        values = {"left", "right", "decision", "reason", "request_id"}
        if (request.FILES or set(form) - {"csrfmiddlewaretoken"} != values
                or any(len(form.getlist(key)) != 1 for key in form)
                or not all(re.fullmatch(r"[1-9][0-9]{0,17}", form[key]) for key in ("left", "right"))
                or form["decision"] not in decisions
                or len(form["reason"]) > 1000 or not form["reason"].strip() or "\x00" in form["reason"]):
            return HttpResponseBadRequest("关联判断参数无效。")
        try:
            request_id = uuid.UUID(form["request_id"])
        except ValueError:
            return HttpResponseBadRequest("关联判断参数无效。")
        if request_id.version != 4 or str(request_id) != form["request_id"] or form["left"] == form["right"]:
            return HttpResponseBadRequest("请选择两条不同候选。")
        source = get_object_or_404(candidates, pk=form["left"], workbook=record)
        target = get_object_or_404(candidates, pk=form["right"])
        left, right = sorted((source.pk, target.pk))
        payload = {"left_id": left, "right_id": right, "decision": form["decision"], "reason": form["reason"].strip()}
        # Mappings and generated candidates are immutable. The database unique key
        # serializes retries without locking unrelated workbook edits.
        link, created = WorkbookCandidateLink.objects.get_or_create(
            owner=request.user, request_id=request_id, defaults=payload,
        )
        if not created and any(getattr(link, key) != value for key, value in payload.items()):
            return HttpResponse("此提交已用于另一项判断，请返回关联页重新提交。", status=409)
        return redirect(url)

    ordered = candidates.select_related("workbook").order_by("-pk")
    history = WorkbookCandidateLink.objects.filter(
        owner=request.user, left__in=candidates, right__in=candidates,
    ).filter(Q(left__workbook=record) | Q(right__workbook=record)).select_related(
        "left__workbook", "right__workbook",
    ).order_by("-created_at", "-pk")
    pages = {
        "source_page": Paginator(ordered.filter(workbook=record), 25).get_page(query.get("source_page", 1)),
        "target_page": Paginator(ordered, 25).get_page(query.get("target_page", 1)),
        "history_page": Paginator(history, 20).get_page(query.get("history_page", 1)),
    }
    navigation = []
    for key, label in (("source_page", "来源候选"), ("target_page", "目标候选"), ("history_page", "判断历史")):
        page = pages[key]
        links = []
        for direction, number in (("上一页", page.number - 1), ("下一页", page.number + 1)):
            if 1 <= number <= page.paginator.num_pages:
                params = query.copy()
                params[key] = str(number)
                links.append((direction, "?" + params.urlencode()))
        if links:
            navigation.append((label, page, links))
    def choices(page):
        return [(row, TYPE_LABELS[row.candidate_type]) for row in page]

    return render(request, "workbench/enterprise_candidate_links.html", {
        "record": record, "navigation": navigation, "decisions": decisions.items(),
        "sources": choices(pages["source_page"]), "targets": choices(pages["target_page"]),
        "history": [(link, TYPE_LABELS[link.left.candidate_type], TYPE_LABELS[link.right.candidate_type])
                    for link in pages["history_page"]],
        "request_id": uuid.uuid4(),
    })
