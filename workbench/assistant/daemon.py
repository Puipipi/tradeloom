"""中心助手轮询守护进程循环体。

循环职责：心跳落库 → 到期连接轮询（run_poll 自带状态/错误落库）→
周期性跑规则引擎。轮询与规则全部复用 service 层；本文件只管调度与退出。
"""

from __future__ import annotations

import os
import signal
import threading
import time
from datetime import timedelta

from django.db import close_old_connections, connection
from django.utils import timezone

from . import service
from ..models import AssistantConnection, AssistantDaemonState

_HEARTBEAT_INTERVAL_SECONDS = 30
_RULES_INTERVAL_SECONDS = 30
_IDLE_SLEEP_SECONDS = 5


def _ensure_db_alive() -> None:
    """长驻进程的连接保活；事务块内（如测试）跳过，避免破坏外层事务。"""
    if not connection.in_atomic_block:
        close_old_connections()


class AssistantDaemon:
    def __init__(self, *, once: bool = False) -> None:
        self._once = once
        self._stop = threading.Event()
        self._next_poll: dict[str, float] = {}

    def stop(self) -> None:
        self._stop.set()

    def heartbeat(self) -> None:
        AssistantDaemonState.objects.update_or_create(
            pk=1,
            defaults={"pid": os.getpid(), "last_heartbeat_at": timezone.now()},
        )

    def due_connections(self) -> list[AssistantConnection]:
        """到期应轮询的连接：非停用，且 last_checked_at + 间隔 已过。"""
        now = timezone.now()
        due: list[AssistantConnection] = []
        for connection in AssistantConnection.objects.exclude(
            status=AssistantConnection.Status.DISABLED,
        ).order_by("created_at", "id"):
            scheduled = self._next_poll.get(connection.id)
            if scheduled is None:
                base = connection.last_checked_at or (now - timedelta(seconds=connection.poll_interval_seconds))
                scheduled = (base + timedelta(seconds=connection.poll_interval_seconds)).timestamp()
            if scheduled <= now.timestamp():
                due.append(connection)
        return due

    def poll_due(self) -> int:
        now = time.time()
        polled = 0
        for connection_row in self.due_connections():
            if self._stop.is_set():
                break
            _ensure_db_alive()
            try:
                service.run_poll(connection_row)
            except Exception as error:  # daemon 不因单连接异常退出
                service.record_poll_failure(
                    connection_row, "daemon_unexpected_error", f"{type(error).__name__}: {error}")
            finally:
                self._next_poll[connection_row.id] = now + connection_row.poll_interval_seconds
                polled += 1
        return polled

    def run_forever(self) -> None:
        for signal_name in ("SIGINT", "SIGTERM"):
            try:
                signal.signal(getattr(signal, signal_name), lambda *_: self.stop())
            except (ValueError, AttributeError):
                pass  # 非主线程或平台不支持
        self.heartbeat()
        last_heartbeat = time.time()
        last_rules = 0.0
        while not self._stop.is_set():
            _ensure_db_alive()
            now = time.time()
            if now - last_heartbeat >= _HEARTBEAT_INTERVAL_SECONDS:
                self.heartbeat()
                last_heartbeat = now
            self.poll_due()
            if now - last_rules >= _RULES_INTERVAL_SECONDS:
                try:
                    service.process_pending_events()
                except Exception:
                    pass  # 规则引擎失败不影响轮询循环；下轮重试
                last_rules = now
            if self._once:
                break
            self._stop.wait(_IDLE_SLEEP_SECONDS)
