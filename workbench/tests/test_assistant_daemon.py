from __future__ import annotations

import os
import time
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from workbench.assistant import connectors
from workbench.assistant.crypto import encrypt_credentials
from workbench.assistant.daemon import AssistantDaemon
from workbench.models import (
    AssistantConnection,
    AssistantDaemonState,
    AssistantEvent,
    AssistantSuggestion,
)

EMAIL_CONFIG = {
    "host": "pop.example.com", "port": 995, "use_ssl": True,
    "username": "user@example.com", "smtp_host": "smtp.example.com", "smtp_port": 465,
}


class FakeMailbox:
    def __init__(self, server):
        self.server = server

    def user(self, username):
        return b"+OK"

    def pass_(self, password):
        return b"+OK"

    def stat(self):
        return len(self.server["order"]), 1024

    def uidl(self):
        return (b"+OK",
                [f"{number} {uidl}".encode("ascii")
                 for number, uidl in enumerate(self.server["order"], start=1)],
                0)

    def top(self, number, lines_count):
        message = self.server["messages"][self.server["order"][number - 1]]
        return [line.encode("utf-8") for line in message[:lines_count]], 0

    def quit(self):
        return b"+OK"


class AssistantDaemonTests(TestCase):
    """daemon 循环体：心跳、到期轮询、停用跳过、单轮退出。"""

    def setUp(self):
        self.mailbox = {"messages": {}, "order": []}
        self.factory = lambda host, port, use_ssl: FakeMailbox(self.mailbox)

    def create_connection(self, *, name="邮箱", status="disabled",
                          poll_interval_seconds=300, last_checked_at=None) -> AssistantConnection:
        return AssistantConnection.objects.create(
            connector_type=AssistantConnection.ConnectorType.EMAIL,
            name=name, config=EMAIL_CONFIG,
            credentials_encrypted=encrypt_credentials({"password": "secret"}),
            poll_interval_seconds=poll_interval_seconds,
            status=status, last_checked_at=last_checked_at,
        )

    def test_once_run_writes_heartbeat_and_polls_due_connections(self):
        connection = self.create_connection(status="active", poll_interval_seconds=300)
        self.mailbox["messages"]["u1"] = [
            "From: buyer@example.com", "Subject: Hi", "Date: Mon, 24 Nov 2026 10:00:00 +0800",
            "Content-Type: text/plain; charset=utf-8", "", "Hello!",
        ]
        self.mailbox["order"].append("u1")

        with mock.patch.object(connectors, "_default_pop3_factory", self.factory):
            AssistantDaemon(once=True).run_forever()

        state = AssistantDaemonState.objects.get(pk=1)
        self.assertEqual(state.pid, os.getpid())
        self.assertIsNotNone(state.last_heartbeat_at)
        connection.refresh_from_db()
        self.assertIsNotNone(connection.last_checked_at)
        self.assertEqual(connection.status, AssistantConnection.Status.ACTIVE)
        self.assertEqual(connection.state["last_seen_uidls"], ["u1"])
        # 首轮只建基线：无事件、无建议
        self.assertEqual(AssistantEvent.objects.count(), 0)
        self.assertEqual(
            AssistantSuggestion.objects.filter(status=AssistantSuggestion.Status.PENDING).count(), 0)

        # 投递新邮件并把连接置为到期 → 第二轮：轮询产生事件 + 规则引擎生成建议
        self.mailbox["messages"]["u2"] = [
            "From: buyer@example.com", "Subject: Re: Hi", "Date: Mon, 24 Nov 2026 11:00:00 +0800",
            "Content-Type: text/plain; charset=utf-8", "", "Second mail",
        ]
        self.mailbox["order"].append("u2")
        AssistantConnection.objects.filter(pk=connection.pk).update(
            last_checked_at=timezone.now() - timedelta(seconds=400))
        with mock.patch.object(connectors, "_default_pop3_factory", self.factory):
            AssistantDaemon(once=True).run_forever()

        self.assertEqual(AssistantEvent.objects.exclude(
            event_type=AssistantEvent.EventType.CONNECTION_ERROR).count(), 1)
        self.assertEqual(
            AssistantSuggestion.objects.filter(status=AssistantSuggestion.Status.PENDING).count(), 1)

    def test_disabled_connections_are_skipped(self):
        connection = self.create_connection(status="disabled")
        daemon = AssistantDaemon(once=True)
        with mock.patch.object(connectors, "_default_pop3_factory", self.factory):
            daemon.run_forever()
        connection.refresh_from_db()
        self.assertIsNone(connection.last_checked_at)
        self.assertEqual(AssistantEvent.objects.count(), 0)

    def test_recently_polled_connection_is_not_due(self):
        now = timezone.now()
        connection = self.create_connection(
            status="active", poll_interval_seconds=3600, last_checked_at=now)
        daemon = AssistantDaemon(once=True)
        with mock.patch.object(connectors, "_default_pop3_factory", self.factory):
            daemon.run_forever()
        connection.refresh_from_db()
        # last_checked_at 保持原值（未到期，未轮询）
        self.assertEqual(connection.last_checked_at, now)

    def test_due_after_interval_elapsed(self):
        stale = timezone.now() - timedelta(seconds=400)
        connection = self.create_connection(
            status="active", poll_interval_seconds=300, last_checked_at=stale)
        daemon = AssistantDaemon(once=True)
        with mock.patch.object(connectors, "_default_pop3_factory", self.factory):
            daemon.run_forever()
        connection.refresh_from_db()
        self.assertIsNotNone(connection.last_checked_at)
        self.assertGreater(connection.last_checked_at, stale)

    def test_stop_event_expects_loop_exit(self):
        daemon = AssistantDaemon()
        daemon.stop()
        started = time.time()
        daemon.run_forever()  # stop 已置位 → 立即退出
        self.assertLess(time.time() - started, 5)
        self.assertIsNotNone(AssistantDaemonState.objects.filter(pk=1).first())
