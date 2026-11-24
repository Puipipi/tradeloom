"""确定性规则引擎：事件 → 建议草稿（含子任务提案）。

纯函数，输入事件类型/载荷与已知发件人集合，输出建议草稿；
不含 LLM——同一事件永远得到同一建议，符合本地确定性铁律。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..models import AssistantEvent

_PRESET_CENTER = "tradeloom-center"
_PRESET_PRODUCT = "tradeloom-product"


@dataclass(frozen=True)
class SuggestionDraft:
    rule_id: str
    title: str
    summary: str
    subtask_proposals: tuple[dict, ...]


def _sender_email(payload: dict) -> str:
    raw = payload.get("from", "")
    if not isinstance(raw, str):
        return ""
    candidate = raw[raw.rfind("<") + 1: raw.find(">")] if "<" in raw and ">" in raw else raw
    candidate = candidate.strip()
    if "@" in candidate and " " not in candidate and len(candidate) <= 320:
        return candidate
    return ""


def _clip(value, limit: int) -> str:
    return value if isinstance(value, str) else str(value or "")[:limit]


def evaluate_event(event_type: str, payload: dict, *, known_senders: frozenset[str] = frozenset()) -> list[SuggestionDraft]:
    payload = payload if isinstance(payload, dict) else {}
    if event_type == AssistantEvent.EventType.EMAIL_NEW_MESSAGE:
        return _email_rules(payload, known_senders)
    if event_type == AssistantEvent.EventType.DNS_CHANGED:
        added = payload.get("added") or []
        removed = payload.get("removed") or []
        return [SuggestionDraft(
            rule_id="dns_changed",
            title="DNS 变更复核",
            summary=(
                f"Cloudflare 域名记录发生变化：新增 {len(added)} 条、移除 {len(removed)} 条。"
                "建议复核变更是否符合预期（新增 A/CNAME 指向、误删记录等）。"
            ),
            subtask_proposals=(
                {
                    "key": "dns_review",
                    "order": 1,
                    "title": "复核 DNS 变更",
                    "description": (
                        "核对本次变更明细："
                        + "；".join(
                            f"{record[0]}/{record[1]}→{record[2]}" for record in added[:5]
                        )
                        + ("；移除：" + "；".join(f"{record[0]}/{record[1]}→{record[2]}" for record in removed[:5]) if removed else "")
                    ),
                    "suggested_recipient_preset": _PRESET_CENTER,
                },
            ),
        )]
    if event_type == AssistantEvent.EventType.SITEMAP_CHANGED:
        added = payload.get("added") or []
        changed = payload.get("changed") or []
        detail = f"新增 {len(added)} 个 URL" + (f"（{'、'.join(added[:3])}）" if added else "") \
            + (f"，{len(changed)} 个 URL 内容更新" if changed else "")
        return [SuggestionDraft(
            rule_id="sitemap_new_url",
            title="站点地图更新，建议同步产品资料",
            summary=f"网站站点地图有变化：{detail}。建议检查新页面是否需要纳入产品资料。",
            subtask_proposals=(
                {
                    "key": "product_catalog_refresh",
                    "order": 1,
                    "title": "更新产品资料",
                    "description": "检查新增/更新页面，评估是否录入产品库或更新现有产品资料。",
                    "suggested_recipient_preset": _PRESET_PRODUCT,
                },
            ),
        )]
    if event_type == AssistantEvent.EventType.CONNECTION_ERROR:
        code = _clip(payload.get("code", ""), 80)
        return [SuggestionDraft(
            rule_id="connection_error",
            title="外部连接异常，建议检查配置",
            summary=f"连接轮询失败（{code or '未知错误'}），事件与建议已暂停累积。建议检查连接配置或凭据。",
            subtask_proposals=(
                {
                    "key": "connection_check",
                    "order": 1,
                    "title": "检查连接配置",
                    "description": "在中心助手页面测试连接，确认服务器地址、端口与凭据是否有效。",
                    "suggested_recipient_preset": _PRESET_CENTER,
                },
            ),
        )]
    # email.sent 等审计类事件不产生建议
    return []


def _email_rules(payload: dict, known_senders: frozenset[str]) -> list[SuggestionDraft]:
    sender = _sender_email(payload)
    subject = _clip(payload.get("subject", ""), 120) or "（无主题）"
    if sender and sender.casefold() in known_senders:
        return [SuggestionDraft(
            rule_id="email_new_message_from_known",
            title=f"客户来信：{subject}",
            summary=f"已确认客户 {sender} 来信「{subject}」。建议创建客户跟进并起草回复；发送前需人工确认。",
            subtask_proposals=(
                {
                    "key": "customer_followup",
                    "order": 1,
                    "title": "创建客户跟进",
                    "description": f"针对 {sender} 的来信「{subject}」登记客户事件与跟进任务。",
                    "suggested_recipient_preset": _PRESET_CENTER,
                },
                {
                    "key": "reply_draft",
                    "order": 2,
                    "title": "起草回复邮件",
                    "description": "基于来信内容起草回复草稿；SMTP 发送必须人工确认。",
                    "suggested_recipient_preset": _PRESET_CENTER,
                },
            ),
        )]
    return [SuggestionDraft(
        rule_id="email_new_message_generic",
        title=f"新邮件：{subject}",
        summary=f"收到来自 {sender or '未知发件人'} 的新邮件「{subject}」。建议阅读并起草回复。",
        subtask_proposals=(
            {
                "key": "reply_draft",
                "order": 1,
                "title": "起草回复邮件",
                "description": f"阅读来自 {sender or '未知发件人'} 的邮件并起草回复草稿；发送前需人工确认。",
                "suggested_recipient_preset": _PRESET_CENTER,
            },
        ),
    )]
