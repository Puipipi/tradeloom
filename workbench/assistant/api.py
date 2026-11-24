"""中心助手 API：连接 CRUD、连接测试、事件列表与总览。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from django.http import HttpRequest, JsonResponse
from django.utils import timezone

from ..models import AssistantConnection, AssistantDaemonState, AssistantSuggestion, BusinessDispatch
from . import service
from .connectors import ConnectorError
from .service import AssistantValidationError

_MAX_PAGE = 50
_HEARTBEAT_FRESH_WINDOW = timedelta(minutes=5)


def _error(code: str, detail: str | None = None, status: int = 422) -> JsonResponse:
    payload: dict[str, Any] = {"code": code}
    if detail:
        payload["detail"] = detail
    return JsonResponse(payload, status=status)


def _parse_standard_json(request: HttpRequest):
    def reject_constant(value: str):
        raise ValueError(value)

    try:
        body = json.loads(request.body.decode("utf-8"), parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, _error("invalid_request", "请求体必须是标准 JSON")
    if not isinstance(body, dict):
        return None, _error("invalid_request", "请求体必须是 JSON 对象")
    return body, None


def _get_connection(connection_id: str) -> AssistantConnection | None:
    if not connection_id or len(connection_id) != 32:
        return None
    return AssistantConnection.objects.filter(pk=connection_id).first()


def connections_collection(request: HttpRequest) -> JsonResponse:
    if request.method == "POST":
        if request.content_type != "application/json":
            return _error("invalid_request", "请求体必须是 application/json")
        body, invalid = _parse_standard_json(request)
        if invalid:
            return invalid
        allowed = {"connector_type", "name", "config", "credentials", "poll_interval_seconds"}
        if set(body) - allowed or not {"connector_type", "name", "config"}.issubset(body):
            return _error("invalid_request", "字段只能是 connector_type/name/config/credentials/poll_interval_seconds")
        try:
            connection = service.create_connection(
                connector_type=body["connector_type"],
                name=body["name"],
                config=body["config"],
                credentials=body.get("credentials"),
                poll_interval_seconds=body.get("poll_interval_seconds"),
            )
        except AssistantValidationError as exc:
            return _error(exc.code, str(exc))
        return JsonResponse({"connection": service.project_connection(connection)}, status=201)
    return JsonResponse({
        "connections": [service.project_connection(row) for row in AssistantConnection.objects.all()],
    })


def connection_detail(request: HttpRequest, connection_id: str) -> JsonResponse:
    connection = _get_connection(connection_id)
    if connection is None:
        return _error("connection_not_found", status=404)
    if request.method == "DELETE":
        service.delete_connection(connection)
        return JsonResponse({"deleted": True})
    if request.method == "PATCH":
        if request.content_type != "application/json":
            return _error("invalid_request", "请求体必须是 application/json")
        body, invalid = _parse_standard_json(request)
        if invalid:
            return invalid
        try:
            connection = service.update_connection(connection, body)
        except AssistantValidationError as exc:
            return _error(exc.code, str(exc))
        return JsonResponse({"connection": service.project_connection(connection)})
    return _error("method_not_allowed", status=405)


def connection_test(request: HttpRequest, connection_id: str) -> JsonResponse:
    connection = _get_connection(connection_id)
    if connection is None:
        return _error("connection_not_found", status=404)
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    result = service.test_connection(connection)
    return JsonResponse({"test": result})


def connection_poll(request: HttpRequest, connection_id: str) -> JsonResponse:
    connection = _get_connection(connection_id)
    if connection is None:
        return _error("connection_not_found", status=404)
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    if connection.status == AssistantConnection.Status.DISABLED:
        return _error("connection_disabled", "连接已停用；启用后再轮询", status=409)
    result = service.run_poll(connection)
    return JsonResponse({"poll": result})


def connection_send_email(request: HttpRequest, connection_id: str) -> JsonResponse:
    connection = _get_connection(connection_id)
    if connection is None:
        return _error("connection_not_found", status=404)
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    if request.content_type != "application/json":
        return _error("invalid_request", "请求体必须是 application/json")
    body, invalid = _parse_standard_json(request)
    if invalid:
        return invalid
    if not isinstance(body, dict) or set(body) != {"to", "subject", "body", "confirmed"}:
        return _error("invalid_request", "字段只能是 to/subject/body/confirmed")
    if body["confirmed"] is not True:
        return _error("confirm_required", "发信必须显式 confirmed=true（人工门禁）")
    try:
        result = service.send_email(
            connection, to_address=body["to"], subject=body["subject"], body=body["body"])
    except AssistantValidationError as exc:
        return _error(exc.code, str(exc))
    except ConnectorError as error:
        return JsonResponse({"sent": False, "error_code": error.code, "message": str(error)})
    return JsonResponse(result)


def suggestions_collection(request: HttpRequest) -> JsonResponse:
    if request.method != "GET":
        return _error("method_not_allowed", status=405)
    if set(request.GET) - {"status", "limit"}:
        return _error("invalid_request")
    status = request.GET.get("status", "pending")
    if status not in {"pending", "accepted", "ignored", "all"}:
        return _error("invalid_request", "status 只能是 pending/accepted/ignored/all")
    raw_limit = request.GET.get("limit", "20")
    if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= 100:
        return _error("invalid_request", "limit 必须是 1 到 100")
    queryset = AssistantSuggestion.objects.select_related("event", "event__connection", "dispatch")
    if status != "all":
        queryset = queryset.filter(status=status)
    suggestions = queryset[: int(raw_limit)]
    return JsonResponse({
        "suggestions": [service.project_suggestion(item) for item in suggestions],
    })


def suggestion_accept(request: HttpRequest, suggestion_id: str) -> JsonResponse:
    suggestion = _get_suggestion(suggestion_id)
    if suggestion is None:
        return _error("suggestion_not_found", status=404)
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    if request.content_type != "application/json":
        return _error("invalid_request", "请求体必须是 application/json")
    body, invalid = _parse_standard_json(request)
    if invalid:
        return invalid
    if not isinstance(body, dict) or set(body) != {"recipient"}:
        return _error("invalid_request", "字段只能是 recipient")
    try:
        dispatch = service.accept_suggestion(suggestion, recipient=body["recipient"])
    except AssistantValidationError as exc:
        return _error(exc.code, str(exc))
    return JsonResponse({
        "suggestion": service.project_suggestion(suggestion),
        "dispatch_id": dispatch.id,
        "dispatch_status": dispatch.status,
    }, status=202)


def suggestion_ignore(request: HttpRequest, suggestion_id: str) -> JsonResponse:
    suggestion = _get_suggestion(suggestion_id)
    if suggestion is None:
        return _error("suggestion_not_found", status=404)
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    try:
        service.ignore_suggestion(suggestion)
    except AssistantValidationError as exc:
        return _error(exc.code, str(exc))
    return JsonResponse({"suggestion": service.project_suggestion(suggestion)})


def assistant_process(request: HttpRequest) -> JsonResponse:
    """手动触发规则引擎处理未建议事件（daemon 每轮也会自动跑）。"""
    if request.method != "POST":
        return _error("method_not_allowed", status=405)
    created = service.process_pending_events()
    return JsonResponse({"created": created})


def _get_suggestion(suggestion_id: str) -> AssistantSuggestion | None:
    if not suggestion_id or len(suggestion_id) != 32:
        return None
    return AssistantSuggestion.objects.filter(pk=suggestion_id).first()


def connection_events(request: HttpRequest, connection_id: str) -> JsonResponse:
    connection = _get_connection(connection_id)
    if connection is None:
        return _error("connection_not_found", status=404)
    if set(request.GET) - {"limit"}:
        return _error("invalid_request")
    raw_limit = request.GET.get("limit", str(_MAX_PAGE))
    if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= 200:
        return _error("invalid_request", "limit 必须是 1 到 200")
    events = connection.events.all()[: int(raw_limit)]
    return JsonResponse({"events": [service.project_event(event) for event in events]})


def overview(request: HttpRequest) -> JsonResponse:
    connections = [service.project_connection(row) for row in AssistantConnection.objects.all()]
    daemon = AssistantDaemonState.objects.filter(pk=1).first()
    heartbeat = None
    daemon_fresh = False
    if daemon is not None:
        heartbeat = daemon.last_heartbeat_at.isoformat()
        daemon_fresh = AssistantDaemonState.objects.filter(
            pk=1,
            last_heartbeat_at__gte=timezone.now() - _HEARTBEAT_FRESH_WINDOW,
        ).exists()
    pending_suggestions = AssistantSuggestion.objects.select_related(
        "event", "event__connection").filter(
        status=AssistantSuggestion.Status.PENDING)[:20]
    assistant_dispatches = BusinessDispatch.objects.filter(
        sender_session_id__startswith="assistant-")[:20]
    return JsonResponse({
        "connections": connections,
        "daemon": {
            "pid": daemon.pid if daemon else None,
            "last_heartbeat_at": heartbeat,
            "fresh": daemon_fresh,
        },
        "suggestions": [service.project_suggestion(item) for item in pending_suggestions],
        "dispatches": [{
            "id": item.id,
            "status": item.status,
            "source": item.source,
            "recipient_preset": item.recipient_preset,
            "recipient_agent_id": item.recipient_agent_id,
            "recipient_session_id": item.recipient_session_id,
            "requirement": item.requirement[:200],
            "created_at": item.created_at.isoformat(),
            "closed_at": item.closed_at.isoformat() if item.closed_at else None,
        } for item in assistant_dispatches],
        "counts": {
            "connections": len(connections),
            "connections_active": sum(1 for row in connections if row["status"] == "active"),
            "connections_error": sum(1 for row in connections if row["status"] == "error"),
            "pending_suggestions": AssistantSuggestion.objects.filter(
                status=AssistantSuggestion.Status.PENDING).count(),
        },
    })
