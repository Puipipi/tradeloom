from __future__ import annotations

import json
import os
import secrets
from unittest.mock import patch

from django.test import TestCase

from workbench.assistant import rules, service
from workbench.models import (
    AssistantConnection,
    AssistantEvent,
    AssistantSuggestion,
    BusinessDispatch,
    Customer,
    CustomerAlias,
)


def create_connection(connector_type="email") -> AssistantConnection:
    return AssistantConnection.objects.create(
        connector_type=connector_type,
        name="邮箱", config={},
        credentials_encrypted=None,
    )


def make_event(connection: AssistantConnection, event_type: str, payload: dict) -> AssistantEvent:
    return AssistantEvent.objects.create(
        connection=connection,
        event_type=event_type,
        payload=payload,
        idempotency_key=f"test:{connection.id}:{secrets.token_hex(8)}",
    )


class RulesEvaluationTests(TestCase):
    """纯函数：五条确定性规则与审计事件跳过。"""

    def test_email_from_known_sender(self):
        drafts = rules.evaluate_event(
            AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
            {"from": "Buyer Wang <wang@buyer.com>", "subject": "Re: 63mm 织带询价", "uidl": "u1"},
            known_senders=frozenset({"wang@buyer.com", "other@x.com"}),
        )
        self.assertEqual(len(drafts), 1)
        draft = drafts[0]
        self.assertEqual(draft.rule_id, "email_new_message_from_known")
        self.assertIn("客户来信", draft.title)
        self.assertEqual([proposal["key"] for proposal in draft.subtask_proposals],
                         ["customer_followup", "reply_draft"])
        self.assertTrue(all(proposal["suggested_recipient_preset"] == "tradeloom-center"
                            for proposal in draft.subtask_proposals))

    def test_email_from_unknown_sender(self):
        drafts = rules.evaluate_event(
            AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
            {"from": "stranger@unknown.com", "subject": "Hello"},
            known_senders=frozenset({"wang@buyer.com"}),
        )
        self.assertEqual(drafts[0].rule_id, "email_new_message_generic")

    def test_dns_changed_rule(self):
        drafts = rules.evaluate_event(AssistantEvent.EventType.DNS_CHANGED, {
            "added": [["example.com", "A", "1.2.3.4"]], "removed": [],
        })
        self.assertEqual(drafts[0].rule_id, "dns_changed")
        self.assertIn("复核", drafts[0].title)

    def test_sitemap_changed_rule(self):
        drafts = rules.evaluate_event(AssistantEvent.EventType.SITEMAP_CHANGED, {
            "added": ["https://example.com/new"], "changed": [], "removed": [],
        })
        self.assertEqual(drafts[0].rule_id, "sitemap_new_url")
        self.assertEqual(drafts[0].subtask_proposals[0]["suggested_recipient_preset"],
                         "tradeloom-product")

    def test_connection_error_rule(self):
        drafts = rules.evaluate_event(
            AssistantEvent.EventType.CONNECTION_ERROR, {"code": "email_auth_failed"})
        self.assertEqual(drafts[0].rule_id, "connection_error")

    def test_email_sent_audit_event_has_no_suggestion(self):
        self.assertEqual(rules.evaluate_event(AssistantEvent.EventType.EMAIL_SENT, {}), [])


class ProcessPendingEventsTests(TestCase):
    """规则编排：建议落库与幂等。"""

    def setUp(self):
        self.connection = create_connection()

    def test_creates_suggestions_and_is_idempotent(self):
        event = make_event(self.connection, AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
                           {"from": "stranger@unknown.com", "subject": "Hi"})
        created = service.process_pending_events()
        self.assertEqual(created, 1)
        suggestion = AssistantSuggestion.objects.get(event=event)
        self.assertEqual(suggestion.status, AssistantSuggestion.Status.PENDING)
        # 重复执行：无新增
        self.assertEqual(service.process_pending_events(), 0)

    def test_known_sender_match_uses_confirmed_customer_alias(self):
        customer = Customer.objects.create(display_name="王买家")
        CustomerAlias.objects.create(
            customer=customer, raw_text="wang@buyer.com", normalized_text="wang@buyer.com",
            decision=CustomerAlias.Decision.CONFIRMED,
        )
        make_event(self.connection, AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
                   {"from": "wang@buyer.com", "subject": "询价"})
        service.process_pending_events()
        suggestion = AssistantSuggestion.objects.first()
        self.assertEqual(suggestion.rule_id, "email_new_message_from_known")

    def test_email_sent_events_are_skipped(self):
        make_event(self.connection, AssistantEvent.EventType.EMAIL_SENT,
                   {"to": "buyer@example.com"})
        self.assertEqual(service.process_pending_events(), 0)
        self.assertEqual(AssistantSuggestion.objects.count(), 0)


class AcceptSuggestionTests(TestCase):
    """接受建议 → BusinessDispatch 派发闭环。"""

    def setUp(self):
        self.connection = create_connection()
        self.event = make_event(self.connection, AssistantEvent.EventType.EMAIL_NEW_MESSAGE,
                                {"from": "wang@buyer.com", "subject": "询价"})
        self.suggestion = AssistantSuggestion.objects.create(
            event=self.event, rule_id="email_new_message_from_known",
            title="客户来信：询价", summary="已确认客户来信。",
            subtask_proposals=[{
                "key": "reply_draft", "order": 1, "title": "起草回复邮件",
                "description": "基于来信起草回复。", "suggested_recipient_preset": "tradeloom-center",
            }],
        )
        self.recipient = {
            "agent_id": "tradeloom-workbench",
            "session_id": "local-session",
            "agent_preset": "tradeloom-delivery",
        }

    def test_accept_creates_dispatch_and_marks_accepted(self):
        dispatch = service.accept_suggestion(self.suggestion, recipient=self.recipient)
        self.suggestion.refresh_from_db()
        self.assertEqual(self.suggestion.status, AssistantSuggestion.Status.ACCEPTED)
        self.assertIsNotNone(self.suggestion.accepted_at)
        self.assertEqual(self.suggestion.dispatch, dispatch)
        self.assertEqual(dispatch.kind, BusinessDispatch.Kind.ACTION)
        self.assertEqual(dispatch.status, BusinessDispatch.Status.QUEUED)
        self.assertEqual(dispatch.sender_agent_id, "tradeloom-assistant")
        self.assertEqual(dispatch.sender_session_id, f"assistant-{self.connection.id}")
        self.assertEqual(dispatch.sender_preset, "tradeloom-center")
        self.assertEqual(dispatch.recipient_preset, "tradeloom-delivery")
        self.assertEqual(dispatch.idempotency_key, f"sugg-{self.suggestion.id}")
        self.assertIn("【中心助手派发】客户来信：询价", dispatch.requirement)
        self.assertIn("起草回复邮件", dispatch.requirement)
        self.assertIn(f"AssistantEvent {self.event.id}", dispatch.requirement)

    def test_accept_is_idempotent_on_dispatch_key(self):
        first = service.accept_suggestion(self.suggestion, recipient=self.recipient)
        self.assertEqual(BusinessDispatch.objects.filter(
            idempotency_key=f"sugg-{self.suggestion.id}").count(), 1)
        # 幂等重放：建议已被接受 → 拒绝；派发唯一
        with self.assertRaises(service.AssistantValidationError):
            service.accept_suggestion(self.suggestion, recipient=self.recipient)
        self.assertEqual(BusinessDispatch.objects.count(), 1)
        self.assertEqual(first.id, BusinessDispatch.objects.first().id)

    def test_accept_rejects_invalid_recipient(self):
        cases = [
            {"agent_id": "a", "session_id": "s", "agent_preset": "unknown-preset"},
            {"agent_id": "a", "session_id": "s"},
            {"agent_id": "", "session_id": "s", "agent_preset": "tradeloom-center"},
            "not-a-dict",
        ]
        for recipient in cases:
            with self.subTest(recipient=recipient):
                with self.assertRaises(service.AssistantValidationError) as caught:
                    service.accept_suggestion(self.suggestion, recipient=recipient)
                self.assertEqual(caught.exception.code, "invalid_recipient")
        self.suggestion.refresh_from_db()
        self.assertEqual(self.suggestion.status, AssistantSuggestion.Status.PENDING)

    def test_dispatch_is_claimable_via_existing_bridge_loop(self):
        dispatch = service.accept_suggestion(self.suggestion, recipient=self.recipient)
        key = secrets.token_hex(32)
        with patch.dict(os.environ, {"TRADELOOM_NATIVE_BRIDGE_KEY": key}):
            claimed = self.client.post(
                f"/api/dispatches/{dispatch.id}/claim",
                data=json.dumps({"actor": {
                    "agent_id": self.recipient["agent_id"],
                    "session_id": self.recipient["session_id"],
                    "agent_preset": self.recipient["agent_preset"],
                }}),
                content_type="application/json",
                HTTP_X_TRADELOOM_NATIVE_BRIDGE=key,
            )
        self.assertEqual(claimed.status_code, 200, claimed.content)
        self.assertEqual(claimed.json()["result"], "claimed")
        dispatch.refresh_from_db()
        self.assertEqual(dispatch.status, BusinessDispatch.Status.CLAIMED)


class IgnoreSuggestionTests(TestCase):
    def setUp(self):
        self.connection = create_connection()
        self.event = make_event(self.connection, AssistantEvent.EventType.DNS_CHANGED,
                                {"added": [], "removed": []})
        self.suggestion = AssistantSuggestion.objects.create(
            event=self.event, rule_id="dns_changed", title="DNS 变更复核", summary="...")

    def test_ignore_and_irreversibility(self):
        service.ignore_suggestion(self.suggestion)
        self.suggestion.refresh_from_db()
        self.assertEqual(self.suggestion.status, AssistantSuggestion.Status.IGNORED)
        with self.assertRaises(service.AssistantValidationError):
            service.ignore_suggestion(self.suggestion)


class SuggestionApiTests(TestCase):
    """建议 API：列表、接受、忽略与 overview 聚合。"""

    def setUp(self):
        self.connection = create_connection()
        self.event = make_event(self.connection, AssistantEvent.EventType.SITEMAP_CHANGED,
                                {"added": ["https://example.com/new"], "changed": [], "removed": []})
        self.suggestion = AssistantSuggestion.objects.create(
            event=self.event, rule_id="sitemap_new_url",
            title="站点地图更新", summary="新增 1 个 URL。",
            subtask_proposals=[{"key": "refresh", "order": 1, "title": "更新产品资料",
                                "suggested_recipient_preset": "tradeloom-product"}])
        self.recipient = {"agent_id": "tradeloom-workbench", "session_id": "local-workbench",
                          "agent_preset": "tradeloom-center"}

    def test_list_endpoint_filters_by_status(self):
        pending = self.client.get("/api/assistant/suggestions").json()["suggestions"]
        self.assertEqual([item["id"] for item in pending], [self.suggestion.id])
        self.assertEqual(pending[0]["event"]["event_type"], "sitemap.changed")
        service.ignore_suggestion(self.suggestion)
        self.assertEqual(self.client.get("/api/assistant/suggestions").json()["suggestions"], [])
        ignored = self.client.get("/api/assistant/suggestions?status=ignored").json()["suggestions"]
        self.assertEqual([item["id"] for item in ignored], [self.suggestion.id])

    def test_accept_endpoint(self):
        response = self.client.post(
            f"/api/assistant/suggestions/{self.suggestion.id}/accept",
            data=json.dumps({"recipient": self.recipient}), content_type="application/json")
        self.assertEqual(response.status_code, 202, response.content)
        body = response.json()
        self.assertEqual(body["dispatch_status"], "queued")
        self.suggestion.refresh_from_db()
        self.assertEqual(self.suggestion.status, AssistantSuggestion.Status.ACCEPTED)

    def test_accept_endpoint_validation_errors(self):
        missing = self.client.post(
            f"/api/assistant/suggestions/{self.suggestion.id}/accept",
            data=json.dumps({}), content_type="application/json")
        self.assertEqual(missing.status_code, 422)
        bad = self.client.post(
            f"/api/assistant/suggestions/{self.suggestion.id}/accept",
            data=json.dumps({"recipient": {"agent_id": "a", "session_id": "b", "agent_preset": "x"}}),
            content_type="application/json")
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.json()["code"], "invalid_recipient")

    def test_ignore_endpoint(self):
        response = self.client.post(f"/api/assistant/suggestions/{self.suggestion.id}/ignore")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["suggestion"]["status"], "ignored")

    def test_process_endpoint(self):
        make_event(self.connection, AssistantEvent.EventType.CONNECTION_ERROR, {"code": "x"})
        response = self.client.post("/api/assistant/process")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["created"], 1)

    def test_overview_includes_suggestions_and_dispatches(self):
        dispatch = service.accept_suggestion(self.suggestion, recipient=self.recipient)
        overview = self.client.get("/api/assistant/overview").json()
        self.assertEqual(overview["counts"]["pending_suggestions"], 0)
        self.assertEqual([item["id"] for item in overview["dispatches"]], [dispatch.id])
        self.assertEqual(overview["dispatches"][0]["recipient_preset"], "tradeloom-center")

    def test_assistant_center_page_lists_dispatch_target_form(self):
        response = self.client.get("/assistant-center")
        content = response.content.decode("utf-8")
        self.assertIn("assistant-recipient-preset", content)
        self.assertIn("assistant-run-rules", content)
