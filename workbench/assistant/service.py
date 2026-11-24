"""中心助手服务层：连接配置校验、凭据存取、状态投影与轮询落库。"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import uuid
from typing import Any

from django.db import transaction
from django.utils import timezone

from . import connectors
from .crypto import AssistantCryptoError, decrypt_credentials, encrypt_credentials
from ..models import AssistantConnection, AssistantEvent, AssistantSuggestion

_POLL_INTERVAL_BOUNDS = (30, 86400)
_DEFAULT_POLL_INTERVALS = {"email": 120, "cloudflare": 300, "sitemap": 300}
_CONNECTOR_LABELS = {"email": "邮箱", "cloudflare": "Cloudflare", "sitemap": "站点地图"}


class AssistantValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _clean_text(value: Any, field: str, max_length: int, *, code: str = "invalid_config") -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise AssistantValidationError(code, f"{field} 必须是 1 到 {max_length} 字的文本")
    return value.strip()


def _clean_int(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise AssistantValidationError("invalid_config", f"{field} 必须是 {low} 到 {high} 的整数")
    return value


def _clean_site_url(value: Any, field: str) -> str:
    text = _clean_text(value, field, 500)
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname \
            or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AssistantValidationError("invalid_config", f"{field} 必须是不带凭据/查询串的 http(s) 地址")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin + parsed.path.rstrip("/")


def validate_connection_input(
    connector_type: str, config: Any, credentials: Any,
) -> tuple[dict, dict | None]:
    """校验并清洗建/改连接的 config 与 credentials，返回清洗后的副本。"""
    if connector_type not in _CONNECTOR_LABELS:
        raise AssistantValidationError("invalid_connector_type", "连接类型必须是 email、cloudflare 或 sitemap")
    if not isinstance(config, dict):
        raise AssistantValidationError("invalid_config", "config 必须是 JSON 对象")
    if connector_type == "email":
        if set(config) != {"host", "port", "use_ssl", "username", "smtp_host", "smtp_port"}:
            raise AssistantValidationError(
                "invalid_config", "邮箱连接 config 需要 host/port/use_ssl/username/smtp_host/smtp_port")
        cleaned = {
            "host": _clean_text(config["host"], "host", 255),
            "port": _clean_int(config["port"], "port", 1, 65535),
            "use_ssl": config["use_ssl"] is True,
            "username": _clean_text(config["username"], "username", 255),
            "smtp_host": _clean_text(config["smtp_host"], "smtp_host", 255),
            "smtp_port": _clean_int(config["smtp_port"], "smtp_port", 1, 65535),
        }
        if not isinstance(credentials, dict) or set(credentials) != {"password"}:
            raise AssistantValidationError("invalid_credentials", "邮箱连接凭据需要 password")
        cleaned_credentials = {
            "password": _clean_text(credentials["password"], "password", 256, code="invalid_credentials"),
        }
        return cleaned, cleaned_credentials
    if connector_type == "cloudflare":
        if config:
            raise AssistantValidationError("invalid_config", "Cloudflare 连接 config 为空对象")
        if not isinstance(credentials, dict) or set(credentials) != {"api_token"}:
            raise AssistantValidationError("invalid_credentials", "Cloudflare 连接凭据需要 api_token")
        return {}, {"api_token": _clean_text(credentials["api_token"], "api_token", 256, code="invalid_credentials")}
    # sitemap：无凭据
    if config.keys() != {"site_url"}:
        raise AssistantValidationError("invalid_config", "站点地图连接 config 需要 site_url")
    if credentials:
        raise AssistantValidationError("invalid_credentials", "站点地图连接不需要凭据")
    return {"site_url": _clean_site_url(config["site_url"], "site_url")}, None


def _clean_poll_interval(value: Any) -> int:
    low, high = _POLL_INTERVAL_BOUNDS
    return _clean_int(value, "poll_interval_seconds", low, high)


def create_connection(*, connector_type: str, name: str, config: Any,
                      credentials: Any, poll_interval_seconds: Any = None) -> AssistantConnection:
    cleaned_config, cleaned_credentials = validate_connection_input(connector_type, config, credentials)
    clean_name = _clean_text(name, "name", 120)
    interval = _clean_poll_interval(poll_interval_seconds) if poll_interval_seconds is not None \
        else _DEFAULT_POLL_INTERVALS[connector_type]
    with transaction.atomic():
        return AssistantConnection.objects.create(
            connector_type=connector_type,
            name=clean_name,
            config=cleaned_config,
            credentials_encrypted=encrypt_credentials(cleaned_credentials) if cleaned_credentials else None,
            poll_interval_seconds=interval,
            status=AssistantConnection.Status.DISABLED,
        )


def update_connection(connection: AssistantConnection, patch: dict) -> AssistantConnection:
    allowed = {"name", "config", "credentials", "poll_interval_seconds", "status"}
    if not isinstance(patch, dict) or not patch or set(patch) - allowed:
        raise AssistantValidationError(
            "invalid_request", "更新字段只能是 name/config/credentials/poll_interval_seconds/status")
    updates: dict[str, Any] = {}
    if "name" in patch:
        updates["name"] = _clean_text(patch["name"], "name", 120)
    if "poll_interval_seconds" in patch:
        updates["poll_interval_seconds"] = _clean_poll_interval(patch["poll_interval_seconds"])
    if "status" in patch:
        if patch["status"] not in {AssistantConnection.Status.ACTIVE, AssistantConnection.Status.DISABLED}:
            raise AssistantValidationError("invalid_request", "status 只能设为 active 或 disabled；error 由轮询器写入")
        updates["status"] = patch["status"]
        if patch["status"] == AssistantConnection.Status.ACTIVE:
            updates["last_error"] = None
    config_changed = False
    if "config" in patch:
        if "credentials" in patch:
            credentials_for_validation = patch["credentials"]
        elif connection.connector_type == "sitemap":
            credentials_for_validation = None
        elif connection.credentials_encrypted is not None:
            credentials_for_validation = decrypt_credentials(connection.credentials_encrypted)
        else:
            raise AssistantValidationError("invalid_request", "邮箱/Cloudflare 连接必须先设置凭据")
        cleaned_config, _ = validate_connection_input(
            connection.connector_type, patch["config"], credentials_for_validation)
        updates["config"] = cleaned_config
        config_changed = True
    if "credentials" in patch:
        validate_connection_input(
            connection.connector_type,
            patch.get("config") if config_changed else connection.config,
            patch["credentials"],
        )
        updates["credentials_encrypted"] = encrypt_credentials(patch["credentials"])
    with transaction.atomic():
        if config_changed:
            # 配置变化意味着旧去重游标失效（避免改址后产生全量 diff 事件）。
            updates["state"] = {}
        for field, value in updates.items():
            setattr(connection, field, value)
        connection.save(update_fields=[*updates.keys(), "updated_at"])
    return connection


def delete_connection(connection: AssistantConnection) -> None:
    connection.delete()


def project_connection(connection: AssistantConnection) -> dict:
    return {
        "id": connection.id,
        "connector_type": connection.connector_type,
        "connector_type_label": _CONNECTOR_LABELS[connection.connector_type],
        "name": connection.name,
        "config": connection.config,
        "poll_interval_seconds": connection.poll_interval_seconds,
        "status": connection.status,
        "last_checked_at": connection.last_checked_at.isoformat() if connection.last_checked_at else None,
        "last_error": connection.last_error,
        "has_credentials": connection.credentials_encrypted is not None,
        "created_at": connection.created_at.isoformat(),
        "updated_at": connection.updated_at.isoformat(),
    }


def project_event(event: AssistantEvent) -> dict:
    return {
        "id": event.id,
        "connection_id": event.connection_id,
        "event_type": event.event_type,
        "payload": event.payload,
        "created_at": event.created_at.isoformat(),
    }


def test_connection(connection: AssistantConnection) -> dict:
    """dry-run 连接测试；不改 state、不产生事件。"""
    try:
        summary = connectors.test_connection(connection)
    except connectors.ConnectorError as error:
        return {"ok": False, "error_code": error.code, "message": str(error)}
    return {"ok": True, "summary": summary}


def record_poll_failure(connection: AssistantConnection, code: str, message: str) -> None:
    """轮询失败落库：状态置 error、记错误、按天幂等记 connection.error 事件。"""
    now = timezone.now()
    day = timezone.localtime(now).strftime("%Y-%m-%d")
    with transaction.atomic():
        AssistantConnection.objects.filter(pk=connection.pk).update(
            status=AssistantConnection.Status.ERROR,
            last_error={"code": code, "message": message[:500], "at": now.isoformat()},
            last_checked_at=now,
            updated_at=now,
        )
        AssistantEvent.objects.get_or_create(
            idempotency_key=f"error:{connection.id}:{day}",
            defaults={
                "connection": connection,
                "event_type": AssistantEvent.EventType.CONNECTION_ERROR,
                "payload": {"code": code, "message": message[:500]},
            },
        )


def clear_poll_result(connection: AssistantConnection) -> None:
    """轮询成功后恢复 active 并清错误。"""
    now = timezone.now()
    AssistantConnection.objects.filter(pk=connection.pk).update(
        status=AssistantConnection.Status.ACTIVE,
        last_error=None,
        last_checked_at=now,
        updated_at=now,
    )


def run_poll(connection: AssistantConnection, *, pop3_factory=None, transport=None) -> dict:
    """执行一次连接轮询；连接器失败落状态与错误事件，成功恢复 active。"""
    from . import polling

    try:
        if connection.connector_type == AssistantConnection.ConnectorType.EMAIL:
            created, message_count = polling.poll_email(connection, pop3_factory=pop3_factory)
        elif connection.connector_type == AssistantConnection.ConnectorType.CLOUDFLARE:
            created, message_count = polling.poll_cloudflare(connection, transport=transport)
        elif connection.connector_type == AssistantConnection.ConnectorType.SITEMAP:
            created, message_count = polling.poll_sitemap(connection, transport=transport)
        else:
            raise connectors.ConnectorError(
                "unknown_connector", f"未知连接器类型：{connection.connector_type}")
    except connectors.ConnectorError as error:
        record_poll_failure(connection, error.code, str(error))
        return {"ok": False, "error_code": error.code, "message": str(error)}
    except AssistantCryptoError as error:
        record_poll_failure(connection, "credentials_unreadable", str(error))
        return {"ok": False, "error_code": "credentials_unreadable", "message": str(error)}
    clear_poll_result(connection)
    return {"ok": True, "events_created": created, "message_count": message_count}


_EMAIL_ADDRESS_MAX = 320


def send_email(connection: AssistantConnection, *, to_address: str, subject: str, body: str) -> dict:
    """人工确认后的 SMTP 发信；API 层要求 confirmed=true 才允许进入这里。

    每次发信落一条 email.sent 审计事件（幂等键含随机串，重放会新建记录——
    发信本身不可重放）。
    """
    if connection.connector_type != AssistantConnection.ConnectorType.EMAIL:
        raise AssistantValidationError("not_email_connection", "只有邮箱连接可以发信")
    if not isinstance(to_address, str) or "@" not in to_address or len(to_address) > _EMAIL_ADDRESS_MAX \
            or to_address.strip() != to_address:
        raise AssistantValidationError("invalid_recipient", "收件人地址无效")
    subject = _clean_text(subject, "subject", 200)
    if not isinstance(body, str) or not body.strip() or len(body) > 10000:
        raise AssistantValidationError("invalid_body", "正文必须是 1 到 10000 字")
    config = connection.config if isinstance(connection.config, dict) else {}
    credentials = decrypt_credentials(connection.credentials_encrypted)
    connectors.smtp_send(config, credentials, to_address=to_address, subject=subject, body=body)
    event = AssistantEvent.objects.create(
        connection=connection,
        event_type=AssistantEvent.EventType.EMAIL_SENT,
        payload={"to": to_address, "subject": subject},
        idempotency_key=f"email.sent:{connection.id}:{uuid.uuid4().hex}",
    )
    return {"sent": True, "event_id": event.id}


def has_pending_suggestions() -> bool:
    return AssistantSuggestion.objects.filter(status=AssistantSuggestion.Status.PENDING).exists()


# ---------------------------------------------------------------------------
# 规则引擎编排与建议处理
# ---------------------------------------------------------------------------

_ACTOR_FIELDS = {"agent_id", "session_id", "agent_preset"}
_RECIPIENT_PRESETS = {"tradeloom-center", "tradeloom-product", "tradeloom-delivery"}
_ASSISTANT_AGENT_ID = "tradeloom-assistant"


def known_sender_emails() -> frozenset[str]:
    """已确认客户别名中的邮箱文本（casefold），用于"客户来信"规则匹配。"""
    from ..models import CustomerAlias

    rows = CustomerAlias.objects.filter(
        decision=CustomerAlias.Decision.CONFIRMED, customer__isnull=False,
    ).values_list("normalized_text", flat=True)
    return frozenset(
        value.strip().casefold() for value in rows if isinstance(value, str) and "@" in value
    )


def process_pending_events(*, limit: int = 200) -> int:
    """对尚无建议的事件跑规则引擎，落 AssistantSuggestion；返回新增数。

    (event, rule_id) 唯一约束 + get_or_create 保证重复执行幂等；
    email.sent 为审计事件，不产生建议。
    """
    from . import rules

    events = list(
        AssistantEvent.objects.filter(suggestions__isnull=True)
        .exclude(event_type=AssistantEvent.EventType.EMAIL_SENT)
        .select_related("connection")[:limit]
    )
    senders = known_sender_emails()
    created = 0
    for event in events:
        for draft in rules.evaluate_event(event.event_type, event.payload or {}, known_senders=senders):
            _suggestion, was_created = AssistantSuggestion.objects.get_or_create(
                event=event,
                rule_id=draft.rule_id,
                defaults={
                    "title": draft.title[:200],
                    "summary": draft.summary[:2000],
                    "subtask_proposals": list(draft.subtask_proposals),
                },
            )
            created += 1 if was_created else 0
    return created


def project_suggestion(suggestion: AssistantSuggestion) -> dict:
    event = suggestion.event
    return {
        "id": suggestion.id,
        "rule_id": suggestion.rule_id,
        "title": suggestion.title,
        "summary": suggestion.summary,
        "subtask_proposals": suggestion.subtask_proposals,
        "status": suggestion.status,
        "accepted_at": suggestion.accepted_at.isoformat() if suggestion.accepted_at else None,
        "dispatch_id": suggestion.dispatch_id,
        "event": {
            "id": event.id,
            "event_type": event.event_type,
            "payload": event.payload,
            "connection_id": event.connection_id,
            "created_at": event.created_at.isoformat(),
        },
        "created_at": suggestion.created_at.isoformat(),
    }


def _requirement_text(suggestion: AssistantSuggestion) -> str:
    lines = [
        f"【中心助手派发】{suggestion.title}",
        f"规则：{suggestion.rule_id}",
        f"摘要：{suggestion.summary}",
        "建议子任务：",
    ]
    for index, proposal in enumerate(suggestion.subtask_proposals or [], start=1):
        if not isinstance(proposal, dict):
            continue
        lines.append(
            f"{index}. {proposal.get('title', '')} — {proposal.get('description', '')}"
            f"（建议接收预设：{proposal.get('suggested_recipient_preset', '')}）"
        )
    event = suggestion.event
    lines.append(f"原始事件：AssistantEvent {event.id}（{event.event_type}，{event.created_at.isoformat()}）")
    return "\n".join(lines)[:4000]


def _valid_recipient(recipient) -> bool:
    return (
        isinstance(recipient, dict)
        and set(recipient) == _ACTOR_FIELDS
        and recipient["agent_preset"] in _RECIPIENT_PRESETS
        and all(
            isinstance(recipient[key], str) and 1 <= len(recipient[key]) <= 256
            and recipient[key].strip() == recipient[key]
            for key in ("agent_id", "session_id")
        )
    )


def accept_suggestion(suggestion: AssistantSuggestion, *, recipient: dict) -> "BusinessDispatch":
    """人工接受建议 → 创建 BusinessDispatch（kind=action，QUEUED）。

    助手只派发不执行：执行由收件 agent 会话经既有 inbox→claim→receipt 闭环完成。
    idempotency_key = sugg-{suggestion_id}，重复接受幂等。
    """
    from ..models import BusinessDispatch

    if suggestion.status != AssistantSuggestion.Status.PENDING:
        raise AssistantValidationError("suggestion_not_pending", "建议已处理（accepted/ignored 不可逆）")
    if not _valid_recipient(recipient):
        raise AssistantValidationError(
            "invalid_recipient",
            "收件会话需要 agent_id/session_id（1-256 字）与 agent_preset"
            "（tradeloom-center/tradeloom-product/tradeloom-delivery）",
        )
    fingerprint = hashlib.sha256(
        json.dumps(
            {"recipient": recipient, "suggestion": suggestion.id},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8"),
    ).hexdigest()
    idempotency_key = f"sugg-{suggestion.id}"
    sender_session_id = f"assistant-{suggestion.event.connection_id}"
    try:
        with transaction.atomic():
            dispatch = BusinessDispatch.objects.create(
                kind=BusinessDispatch.Kind.ACTION,
                status=BusinessDispatch.Status.QUEUED,
                sender_session_id=sender_session_id,
                sender_agent_id=_ASSISTANT_AGENT_ID,
                sender_preset="tradeloom-center",
                recipient_session_id=recipient["session_id"],
                recipient_agent_id=recipient["agent_id"],
                recipient_preset=recipient["agent_preset"],
                source=f"assistant:{suggestion.rule_id}"[:200],
                requirement=_requirement_text(suggestion),
                idempotency_key=idempotency_key,
                request_fingerprint=fingerprint,
                delivery_result={"state": "queued"},
            )
    except IntegrityError:
        # 幂等重放：派发已存在，补齐建议收尾后返回既有派发
        dispatch = BusinessDispatch.objects.get(
            sender_session_id=sender_session_id, idempotency_key=idempotency_key)
    if suggestion.status == AssistantSuggestion.Status.PENDING:
        suggestion.status = AssistantSuggestion.Status.ACCEPTED
        suggestion.accepted_at = timezone.now()
        suggestion.dispatch = dispatch
        suggestion.save(update_fields=["status", "accepted_at", "dispatch", "updated_at"])
    return dispatch


def ignore_suggestion(suggestion: AssistantSuggestion) -> AssistantSuggestion:
    if suggestion.status != AssistantSuggestion.Status.PENDING:
        raise AssistantValidationError("suggestion_not_pending", "建议已处理（accepted/ignored 不可逆）")
    suggestion.status = AssistantSuggestion.Status.IGNORED
    suggestion.save(update_fields=["status", "updated_at"])
    return suggestion
