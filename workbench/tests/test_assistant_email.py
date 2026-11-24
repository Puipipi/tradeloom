from __future__ import annotations

import hashlib
import json
import smtplib
from unittest import mock

from django.test import TestCase

from workbench.assistant import connectors, polling, service
from workbench.assistant.crypto import encrypt_credentials
from workbench.models import AssistantConnection, AssistantEvent

EMAIL_CONFIG = {
    "host": "pop.example.com",
    "port": 995,
    "use_ssl": True,
    "username": "user@example.com",
    "smtp_host": "smtp.example.com",
    "smtp_port": 465,
}


def create_email_connection(name="邮箱轮询"):
    # 直连模型创建，绕过 HTTP 层，聚焦轮询行为。
    return AssistantConnection.objects.create(
        connector_type=AssistantConnection.ConnectorType.EMAIL,
        name=name,
        config=EMAIL_CONFIG,
        credentials_encrypted=encrypt_credentials({"password": "secret"}),
        poll_interval_seconds=60,
    )


class FakeMailbox:
    """poplib 假实现：uidl/top 按服务器状态返回；quit/close 记录调用。"""

    def __init__(self, server: "FakeMailboxServer"):
        self.server = server
        self.quit_called = False

    def user(self, username):
        return b"+OK"

    def pass_(self, password):
        return b"+OK"

    def stat(self):
        return len(self.server.messages), 1024

    def uidl(self):
        lines = [f"{number} {uidl}".encode("ascii")
                 for number, uidl in enumerate(self.server.order, start=1)]
        return b"+OK", lines, 0

    def top(self, number, lines_count):
        message = self.server.messages[self.server.order[number - 1]]
        payload = [line.encode("utf-8") for line in message["lines"][:lines_count]]
        return payload, 0

    def quit(self):
        self.quit_called = True
        return b"+OK"


class FakeMailboxServer:
    """可变邮箱状态：投递新邮件模拟服务器侧变化。"""

    def __init__(self):
        self.messages: dict[str, list[str]] = {}
        self.order: list[str] = []

    def deliver(self, uidl: str, *, sender="buyer@example.com", subject="Hello order",
                body="Please quote 5000 yards.") -> None:
        self.messages[uidl] = {
            "lines": [
                f"From: {sender}",
                f"Subject: {subject}",
                "Date: Mon, 24 Nov 2026 10:00:00 +0800",
                "Content-Type: text/plain; charset=utf-8",
                "",
                body,
            ],
        }
        self.order.append(uidl)

    def factory(self):
        return lambda host, port, use_ssl: FakeMailbox(self)


class EmailDraftEventsTests(TestCase):
    """纯函数：UIDL 差集去重与首轮基线。"""

    def setUp(self):
        self.connection_id = "a" * 32

    def test_first_poll_seeds_baseline_without_events(self):
        server = FakeMailboxServer()
        server.deliver("u1")
        server.deliver("u2")
        messages = self._fetch(server)
        drafts, state = polling.email_draft_events(self.connection_id, messages, {})
        self.assertEqual(drafts, [])
        self.assertEqual(state["last_seen_uidls"], ["u1", "u2"])

    def test_second_poll_no_new_mail(self):
        server = FakeMailboxServer()
        server.deliver("u1")
        messages = self._fetch(server)
        _drafts, state = polling.email_draft_events(self.connection_id, messages, {})
        drafts, state2 = polling.email_draft_events(self.connection_id, messages, state)
        self.assertEqual(drafts, [])
        self.assertEqual(state2["last_seen_uidls"], ["u1"])

    def test_new_mail_produces_stable_idempotency_key(self):
        server = FakeMailboxServer()
        server.deliver("u1")
        messages = self._fetch(server)
        _drafts, state = polling.email_draft_events(self.connection_id, messages, {})
        server.deliver("u2", sender="new@buyer.com", subject="Re: quote", body="New mail body")
        drafts, _state = polling.email_draft_events(
            self.connection_id, self._fetch(server), state)
        self.assertEqual(len(drafts), 1)
        draft = drafts[0]
        self.assertEqual(draft.event_type, "email.new_message")
        self.assertEqual(draft.payload["uidl"], "u2")
        self.assertEqual(draft.payload["from"], "new@buyer.com")
        expected_key = f"email:{self.connection_id}:{hashlib.sha256(b'u2').hexdigest()[:32]}"
        self.assertEqual(draft.idempotency_key, expected_key)

    def test_uidl_list_is_capped(self):
        messages = [
            {"uidl": f"u{index:04d}", "from": "", "subject": "", "date": "", "body_preview": ""}
            for index in range(600)
        ]
        _drafts, state = polling.email_draft_events("a" * 32, messages, {})
        self.assertEqual(len(state["last_seen_uidls"]), 500)

    @staticmethod
    def _fetch(server: FakeMailboxServer) -> list[dict]:
        client = FakeMailbox(server)
        return connectors.pop3_list_messages(client, limit=50)


class EmailPollIntegrationTests(TestCase):
    """轮询编排：事件落库、state 更新、失败落状态。"""

    def setUp(self):
        self.connection = create_email_connection()
        self.server = FakeMailboxServer()
        self.server.deliver("u1")

    def poll(self):
        return service.run_poll(self.connection, pop3_factory=self.server.factory())

    def test_first_poll_baseline_then_new_mail(self):
        result = self.poll()
        self.assertTrue(result["ok"])
        self.assertEqual(result["events_created"], 0)
        self.assertEqual(result["message_count"], 1)
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.state["last_seen_uidls"], ["u1"])
        self.assertEqual(self.connection.status, AssistantConnection.Status.ACTIVE)
        self.assertIsNotNone(self.connection.last_checked_at)

        # 重复轮询：无新邮件、无重复事件
        again = self.poll()
        self.assertEqual(again["events_created"], 0)

        # 服务器投递两封新邮件 → 两个事件
        self.server.deliver("u2", sender="new@buyer.com", subject="Re: quote")
        self.server.deliver("u3")
        third = self.poll()
        self.assertEqual(third["events_created"], 2)
        events = list(AssistantEvent.objects.filter(connection=self.connection)
                      .order_by("created_at", "id"))
        self.assertEqual(len(events), 2)
        self.assertEqual({event.payload["uidl"] for event in events}, {"u2", "u3"})

    def test_duplicate_poll_does_not_duplicate_events(self):
        self.server.deliver("u2")
        self.poll()
        first_count = AssistantEvent.objects.filter(connection=self.connection).count()
        self.poll()
        self.assertEqual(AssistantEvent.objects.filter(connection=self.connection).count(), first_count)

    def test_poll_failure_records_error_and_daily_event(self):
        def broken_factory(host, port, use_ssl):
            raise OSError("connection refused")

        result = service.run_poll(self.connection, pop3_factory=broken_factory)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "email_connect_failed")
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.status, AssistantConnection.Status.ERROR)
        self.assertEqual(self.connection.last_error["code"], "email_connect_failed")
        events = list(AssistantEvent.objects.filter(
            connection=self.connection,
            event_type=AssistantEvent.EventType.CONNECTION_ERROR,
        ))
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].idempotency_key.startswith(f"error:{self.connection.id}:"))

        # 同日再次失败：不产生第二条错误事件
        service.run_poll(self.connection, pop3_factory=broken_factory)
        self.assertEqual(AssistantEvent.objects.filter(
            connection=self.connection,
            event_type=AssistantEvent.EventType.CONNECTION_ERROR,
        ).count(), 1)

        # 恢复后状态回 active
        recovered = self.poll()
        self.assertTrue(recovered["ok"])
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.status, AssistantConnection.Status.ACTIVE)
        self.assertIsNone(self.connection.last_error)

    def test_poll_endpoint_rejects_disabled_connection(self):
        self.connection.status = AssistantConnection.Status.DISABLED
        self.connection.save(update_fields=["status"])
        response = self.client.post(f"/api/assistant/connections/{self.connection.id}/poll")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "connection_disabled")

    def test_poll_endpoint_runs_and_reports(self):
        self.connection.status = AssistantConnection.Status.ACTIVE
        self.connection.save(update_fields=["status"])
        with mock.patch.object(connectors, "_default_pop3_factory", self.server.factory()):
            response = self.client.post(f"/api/assistant/connections/{self.connection.id}/poll")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()["poll"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["events_created"], 0)


class FakeSmtp:
    def __init__(self):
        self.sent: list[object] = []
        self.login_called = False

    def login(self, username, password):
        self.login_called = True
        return ("235", b"ok")

    def send_message(self, message):
        self.sent.append(message)
        return {}

    def quit(self):
        return ("221", b"bye")


class SendEmailTests(TestCase):
    """发信门禁：confirmed 必须显式；成功后落 email.sent 审计事件。"""

    def setUp(self):
        self.connection = create_email_connection("发信邮箱")

    def test_send_endpoint_requires_explicit_confirm(self):
        response = self.client.post(f"/api/assistant/connections/{self.connection.id}/send-email",
                                    data=json.dumps({"to": "buyer@example.com", "subject": "Hi",
                                                     "body": "Yo", "confirmed": False}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "confirm_required")

    def test_send_endpoint_validates_fields(self):
        bad_cases = [
            {"to": "no-at-sign", "subject": "Hi", "body": "Yo", "confirmed": True},
            {"to": "buyer@example.com", "subject": "", "body": "Yo", "confirmed": True},
            {"to": "buyer@example.com", "subject": "Hi", "body": "", "confirmed": True},
            {"to": "buyer@example.com", "subject": "Hi", "body": "Yo"},
        ]
        for body in bad_cases:
            with self.subTest(body=body):
                response = self.client.post(
                    f"/api/assistant/connections/{self.connection.id}/send-email",
                    data=json.dumps(body), content_type="application/json")
                self.assertEqual(response.status_code, 422, response.content)

    def test_send_endpoint_success_records_audit_event(self):
        fake = FakeSmtp()

        def smtp_factory(host, port, use_ssl):
            self.assertEqual((host, port, use_ssl), ("smtp.example.com", 465, True))
            return fake

        with mock.patch.object(connectors, "_default_smtp_factory", smtp_factory):
            response = self.client.post(
                f"/api/assistant/connections/{self.connection.id}/send-email",
                data=json.dumps({"to": "buyer@example.com", "subject": "Quotation",
                                 "body": "Please find our quotation.", "confirmed": True}),
                content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertTrue(result["sent"])
        self.assertEqual(len(fake.sent), 1)
        message = fake.sent[0]
        self.assertEqual(message["To"], "buyer@example.com")
        self.assertEqual(message["Subject"], "Quotation")
        event = AssistantEvent.objects.get(pk=result["event_id"])
        self.assertEqual(event.event_type, AssistantEvent.EventType.EMAIL_SENT)
        self.assertEqual(event.payload["to"], "buyer@example.com")

    def test_send_failure_returns_diagnostic(self):
        def failing_factory(host, port, use_ssl):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

        with mock.patch.object(connectors, "_default_smtp_factory", failing_factory):
            response = self.client.post(
                f"/api/assistant/connections/{self.connection.id}/send-email",
                data=json.dumps({"to": "buyer@example.com", "subject": "Quotation",
                                 "body": "Body", "confirmed": True}),
                content_type="application/json")
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertFalse(result["sent"])
        self.assertEqual(result["error_code"], "email_auth_failed")

    def test_send_rejects_non_email_connection(self):
        sitemap = AssistantConnection.objects.create(
            connector_type=AssistantConnection.ConnectorType.SITEMAP,
            name="站点", config={"site_url": "https://example.com"},
        )
        response = self.client.post(f"/api/assistant/connections/{sitemap.id}/send-email",
                                    data=json.dumps({"to": "buyer@example.com", "subject": "Hi",
                                                     "body": "Yo", "confirmed": True}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "not_email_connection")

    def test_service_send_email_direct(self):
        fake = FakeSmtp()
        with mock.patch.object(connectors, "_default_smtp_factory", lambda host, port, use_ssl: fake):
            result = service.send_email(
                self.connection, to_address="buyer@example.com", subject="Hi", body="Body text")
        self.assertTrue(result["sent"])
        self.assertTrue(fake.login_called)
        self.assertEqual(AssistantEvent.objects.filter(
            connection=self.connection,
            event_type=AssistantEvent.EventType.EMAIL_SENT).count(), 1)
        # 幂等键唯一性：连续两次发信都能落事件
        with mock.patch.object(connectors, "_default_smtp_factory", lambda host, port, use_ssl: fake):
            service.send_email(self.connection, to_address="other@example.com",
                               subject="Hi", body="Body text")
        self.assertEqual(AssistantEvent.objects.filter(
            connection=self.connection,
            event_type=AssistantEvent.EventType.EMAIL_SENT).count(), 2)
