"""中心助手轮询：纯函数 diff（可测）+ 连接器取数编排（IO 薄层）。

纯函数输入"抓取结果 + 上次 state"，输出"草稿事件 + 新 state"；
编排函数负责登录/取数/落库。测试直接调纯函数或用假传输调编排。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from django.utils import timezone

from . import connectors
from .crypto import AssistantCryptoError, decrypt_credentials
from ..models import AssistantConnection, AssistantEvent

_EMAIL_MAX_TRACKED_UIDLS = 500
_POLL_MESSAGE_LIMIT = 50
_CLOUDFLARE_MAX_RECORDS = 300
_SITEMAP_MAX_ENTRIES = 2000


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
    connection.refresh_from_db(fields=["state"])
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
# Cloudflare：DNS 记录集合 diff
# ---------------------------------------------------------------------------

def cloudflare_draft_events(connection_id: str, records: list[dict], state: dict) -> tuple[list[DraftEvent], dict]:
    """纯函数：DNS 记录 (name,type,content) 三元组集合 diff。

    首轮只建基线；集合变化生成一个 dns.changed 事件（payload 含
    added/removed 列表）。state 封顶 _CLOUDFLARE_MAX_RECORDS 条记录，
    超大账户（多 zone × 100 条）diff 以封顶集为准。
    """
    previous = {tuple(record) for record in (state or {}).get("dns_records") or []}
    first_poll = "dns_records" not in (state or {})
    current = {
        (record["name"], record["type"], record["content"])
        for record in records
        if isinstance(record, dict)
        and isinstance(record.get("name"), str)
        and isinstance(record.get("type"), str)
        and isinstance(record.get("content"), str)
    }
    drafts: list[DraftEvent] = []
    if not first_poll and current != previous:
        added = sorted(current - previous)
        removed = sorted(previous - current)
        if added or removed:
            digest = hashlib.sha256(
                json.dumps(sorted(current), ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            ).hexdigest()[:32]
            drafts.append(DraftEvent(
                event_type=AssistantEvent.EventType.DNS_CHANGED,
                payload={
                    "added": [list(item) for item in added[:100]],
                    "removed": [list(item) for item in removed[:100]],
                },
                idempotency_key=f"cloudflare:{connection_id}:{digest}",
            ))
    new_state = {"dns_records": [list(item) for item in sorted(current)[:_CLOUDFLARE_MAX_RECORDS]]}
    return drafts, new_state


def poll_cloudflare(connection: AssistantConnection, *, transport=None) -> tuple[int, int]:
    """Cloudflare 轮询编排：zones → 逐 zone dns_records → diff → 落库。"""
    connection.refresh_from_db(fields=["state"])
    config = connection.config if isinstance(connection.config, dict) else {}
    credentials = decrypt_credentials(connection.credentials_encrypted)
    http_transport = transport or connectors._urlopen_transport
    zones = connectors.list_zones(http_transport, credentials["api_token"])
    records: list[dict] = []
    for zone in zones:
        records.extend(connectors.list_dns_records(http_transport, credentials["api_token"], zone["id"]))
    drafts, new_state = cloudflare_draft_events(connection.id, records, connection.state or {})
    persist_draft_events(connection, drafts)
    now = timezone.now()
    AssistantConnection.objects.filter(pk=connection.pk).update(
        state=new_state, last_checked_at=now, updated_at=now,
    )
    return len(drafts), len(records)


# ---------------------------------------------------------------------------
# 站点地图：URL 集合与 lastmod diff
# ---------------------------------------------------------------------------

def sitemap_draft_events(connection_id: str, result: dict, state: dict) -> tuple[list[DraftEvent], dict]:
    """纯函数：sitemap URL/lastmod diff。

    首轮只建基线；新增 URL、lastmod 变化、URL 消失合并为一个
    sitemap.changed 事件。state 封顶 _SITEMAP_MAX_ENTRIES 条。
    """
    previous = dict((state or {}).get("sitemap_entries") or {})
    first_poll = "sitemap_entries" not in (state or {})
    entries = {
        loc: lastmod
        for loc, lastmod in (result or {}).get("entries", {}).items()
        if isinstance(loc, str) and loc
    }
    drafts: list[DraftEvent] = []
    if not first_poll:
        added = sorted(set(entries) - set(previous))
        removed = sorted(set(previous) - set(entries))
        changed = sorted(
            loc for loc in set(entries) & set(previous)
            if entries[loc] != previous[loc]
        )
        if added or removed or changed:
            digest = hashlib.sha256(
                json.dumps(sorted(entries.items()), ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            ).hexdigest()[:32]
            drafts.append(DraftEvent(
                event_type=AssistantEvent.EventType.SITEMAP_CHANGED,
                payload={
                    "source": (result or {}).get("source", ""),
                    "added": added[:50],
                    "changed": changed[:50],
                    "removed": removed[:50],
                },
                idempotency_key=f"sitemap:{connection_id}:{digest}",
            ))
    capped = dict(sorted(entries.items())[:_SITEMAP_MAX_ENTRIES])
    return drafts, {"sitemap_entries": capped}


def poll_sitemap(connection: AssistantConnection, *, transport=None) -> tuple[int, int]:
    """站点地图轮询编排：robots.txt 引导 → sitemap 解析 → diff → 落库。"""
    connection.refresh_from_db(fields=["state"])
    config = connection.config if isinstance(connection.config, dict) else {}
    http_transport = transport or connectors._urlopen_transport
    result = connectors.fetch_sitemap_entries(http_transport, config["site_url"])
    drafts, new_state = sitemap_draft_events(connection.id, result, connection.state or {})
    persist_draft_events(connection, drafts)
    now = timezone.now()
    AssistantConnection.objects.filter(pk=connection.pk).update(
        state=new_state, last_checked_at=now, updated_at=now,
    )
    return len(drafts), len(result["entries"])


# ---------------------------------------------------------------------------
# 落库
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
