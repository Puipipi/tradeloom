"""中心助手页面。"""

from __future__ import annotations

from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

from workbench.models import AssistantConnection, AssistantSuggestion
from workbench.views import _page_context

from .service import project_connection

_LIST_LIMIT = 50


@ensure_csrf_cookie
def assistant_center(request):
    connection_rows = list(AssistantConnection.objects.all()[:_LIST_LIMIT])
    connections = [project_connection(row) for row in connection_rows]
    pending_suggestions = AssistantSuggestion.objects.filter(
        status=AssistantSuggestion.Status.PENDING).count()
    return render(
        request,
        "workbench/assistant_center.html",
        _page_context(
            "assistant_center",
            connections=connections,
            connection_count=len(connections),
            active_count=sum(1 for row in connections if row["status"] == "active"),
            pending_suggestions=pending_suggestions,
        ),
    )
