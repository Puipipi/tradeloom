"""中心助手轮询：纯函数 diff（可测）+ 连接器取数编排（IO 薄层）。

纯函数输入"抓取结果 + 上次 state"，输出"草稿事件 + 新 state"；
编排函数负责登录/取数/落库。测试直接调纯函数或用假传输调编排。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from django.utils import timezone

from . import connectors
from .crypto import AssistantCryptoError, decrypt_credentials
from ..models import AssistantConnection, AssistantEvent

_EMAIL_MAX_TRACKED_UIDLS = 500
_POLL_MESSAGE_LIMIT = 50


@dataclass(frozen=True)
class DraftEvent:
    event_type: str
    payload: dict
    idempotency_key: str


# ---------------------------------------------------------------------------
# 邮箱：UIDL 差集去重
# ---------------------------------------------------------------------------

def email_draft_events(connection_id: str, messages: list[dict], state: dict) -> tuple[list[DraftEvent], dict]:
    """纯函数：UIDL 与上次 state 差集 → 新邮件草稿事件 + 新 state。

    首轮（state 无 last_seen_uidls 键）只建立基线不发事件，避免存量邮件
    一次性刷屏；此后每封新邮件一个 email.new_message 事件。
    """
    previous = set(state.get("last_seen_uidls") or [])
    first_poll = "last_seen_uidls" not in (state or {})
    seen: list[str] = []
    drafts: list[DraftEvent] = []
    for message in messages:
        uidl = message.get("uidl")
        if not isinstance(uidl, str) or not uidl:
            continue
        seen.append(uidl)
        if first_poll or uidl in previous:
            continue
        digest = hashlib.sha256(uidl.encode("utf-8")).hexdigest()[:32]
        drafts.append(DraftEvent(
            event_type=AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
            payload={
                "uidl": uidl,
                "from": message.get("from", ""),
                "subject": message.get("subject", ""),
                "date": message.get("date", ""),
                "body_preview": message.get("body_preview", ""),
            },
            idempotency_key=f"email:{connection_id}:{digest}",
        ))
    return drafts, {"last_seen_uidls": seen[-_EMAIL_MAX_TRACKED_UIDLS:]}


def poll_email(connection: AssistantConnection, *, pop3_factory=None) -> tuple[int, int]:
    """邮箱轮询编排：登录取数 → diff → 事件落库 → state/last_checked 更新。

    返回 (新事件数, 邮箱邮件数)；连接器失败抛 ConnectorError，
    凭据不可读抛 AssistantCryptoError——状态刷新由 run_poll 统一处理。
    """
    config = connection.config if isinstance(connection.config, dict) else {}
    credentials = decrypt_credentials(connection.credentials_encrypted)
    client, count = connectors.pop3_login(config, credentials, pop3_factory=pop3_factory)
    try:
        messages = connectors.pop3_list_messages(client, limit=_POLL_MESSAGE_LIMIT)
    finally:
        try:
            client.quit()
        except Exception:
            pass
    drafts, new_state = email_draft_events(connection.id, messages, connection.state or {})
    persist_draft_events(connection, drafts)
    now = timezone.now()
    AssistantConnection.objects.filter(pk=connection.pk).update(
        state=new_state, last_checked_at=now, updated_at=now,
    )
    return len(drafts), count


# ---------------------------------------------------------------------------
# 落库（由 service 引入避免环；此处直接操作模型）
# ---------------------------------------------------------------------------

def persist_draft_events(connection: AssistantConnection, drafts: list[DraftEvent]) -> list[AssistantEvent]:
    from django.db import transaction

    events: list[AssistantEvent] = []
    with transaction.atomic():
        for draft in drafts:
            event, _created = AssistantEvent.objects.get_or_create(
                idempotency_key=draft.idempotency_key,
                defaults={
                    "connection": connection,
                    "event_type": draft.event_type,
                    "payload": draft.payload,
                },
            )
            events.append(event)
    return events
