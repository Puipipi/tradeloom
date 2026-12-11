"""Waitress/Sitemap scheduler ownership checks without database or network I/O."""
import threading
import time
import unittest
from unittest.mock import patch
import http.client

from enterprise_portal.management.commands import serve_enterprise as command
from enterprise_portal.owner_sitemap_scheduler import OwnerSitemapScheduler


class ServeEnterpriseSchedulerTests(unittest.TestCase):
    def test_scheduler_stop_event_wakes_hourly_wait_without_another_cycle(self):
        started = threading.Event()
        cycles = []

        def cycle(*, is_stopping):
            cycles.append(is_stopping())
            started.set()

        scheduler = OwnerSitemapScheduler(cycle=cycle)
        worker = threading.Thread(target=scheduler.run, daemon=True)
        worker.start()
        self.assertTrue(started.wait(2))
        scheduler.stop()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(cycles, [False])

    def test_scheduler_starts_after_bind_and_stops_when_waitress_returns(self):
        events = []
        scheduler_started = threading.Event()

        class Scheduler:
            def __init__(self):
                self.stopped = threading.Event()
                events.append("scheduler-created")

            def run(self):
                events.append("scheduler-run")
                scheduler_started.set()
                self.stopped.wait(2)
                events.append("scheduler-exit")

            def stop(self):
                events.append("scheduler-stop")
                self.stopped.set()

        class Server:
            def print_listen(self, message):
                events.append(("listen", message))

            def run(self):
                self.assert_started = scheduler_started.wait(2)
                events.append("waitress-run")

            def close(self):
                events.append("server-close")

        server = Server()
        with patch.object(command, "create_server", side_effect=lambda app, **kwargs: (events.append(("bind", kwargs)) or server)), \
                patch.object(command, "OwnerSitemapScheduler", Scheduler):
            command.serve_enterprise(object(), "127.0.0.1:41234", https=True)

        self.assertTrue(server.assert_started)
        self.assertEqual(events[0], ("bind", {
            "listen": "127.0.0.1:41234", "trusted_proxy": "127.0.0.1",
            "trusted_proxy_headers": {"x-forwarded-proto"},
            "clear_untrusted_proxy_headers": True,
        }))
        self.assertLess(events.index(("bind", events[0][1])), events.index("scheduler-created"))
        self.assertIn("scheduler-stop", events)
        self.assertIn("scheduler-exit", events)
        self.assertEqual(events[-1], "server-close")

    def test_bind_failure_does_not_start_scheduler(self):
        with patch.object(command, "create_server", side_effect=OSError("synthetic bind refusal")), \
                patch.object(command, "OwnerSitemapScheduler") as scheduler:
            with self.assertRaises(OSError):
                command.serve_enterprise(object(), "127.0.0.1:41235", https=False)
        scheduler.assert_not_called()

    def test_waitress_run_failure_stops_scheduler_and_closes_bound_server(self):
        events = []
        scheduler_started = threading.Event()

        class Scheduler:
            def __init__(self):
                self.stopped = threading.Event()

            def run(self):
                scheduler_started.set()
                self.stopped.wait(2)

            def stop(self):
                events.append("scheduler-stop")
                self.stopped.set()

        class Server:
            def print_listen(self, _message):
                pass

            def run(self):
                if not scheduler_started.wait(2):
                    raise AssertionError("scheduler did not start after bind")
                raise RuntimeError("synthetic Waitress run failure")

            def close(self):
                events.append("server-close")

        with patch.object(command, "create_server", return_value=Server()), \
                patch.object(command, "OwnerSitemapScheduler", Scheduler):
            with self.assertRaisesRegex(RuntimeError, "synthetic Waitress run failure"):
                command.serve_enterprise(object(), "127.0.0.1:41236", https=False)
        self.assertEqual(events, ["scheduler-stop", "server-close"])

    def test_worker_start_failure_stops_scheduler_and_closes_bound_server(self):
        events = []

        class Scheduler:
            def run(self):
                pass

            def stop(self):
                events.append("scheduler-stop")

        class Thread:
            ident = None

            def __init__(self, **_kwargs):
                pass

            def start(self):
                raise RuntimeError("synthetic worker start failure")

        class Server:
            def print_listen(self, _message):
                pass

            def run(self):
                events.append("unexpected-run")

            def close(self):
                events.append("server-close")

        with patch.object(command, "create_server", return_value=Server()), \
                patch.object(command, "OwnerSitemapScheduler", Scheduler), \
                patch.object(command.threading, "Thread", Thread):
            with self.assertRaisesRegex(RuntimeError, "synthetic worker start failure"):
                command.serve_enterprise(object(), "127.0.0.1:41237", https=False)
        self.assertEqual(events, ["scheduler-stop", "server-close"])

    def test_real_waitress_loopback_serves_and_stops_without_external_requests(self):
        from enterprise_portal.models import EnterpriseOwnerSitemapMonitor

        self.assertFalse(EnterpriseOwnerSitemapMonitor.objects.filter(automatic_checks_enabled=True).exists())
        bound = threading.Event()
        captured = {}
        original_factory = command.create_server

        class Scheduler:
            def __init__(self):
                self.stop_event = threading.Event()

            def run(self):
                self.stop_event.wait(2)

            def stop(self):
                self.stop_event.set()

        def capture_server(application, **options):
            server = original_factory(application, **options)
            captured["server"] = server
            bound.set()
            return server

        def application(_environ, start_response):
            body = b"synthetic-loopback-ok"
            start_response("200 OK", [("Content-Length", str(len(body)))])
            return [body]

        with patch.object(command, "create_server", side_effect=capture_server), \
                patch.object(command, "OwnerSitemapScheduler", Scheduler):
            worker = threading.Thread(
                target=command.serve_enterprise,
                args=(application, "127.0.0.1:0"), kwargs={"https": False}, daemon=True,
            )
            worker.start()
            self.assertTrue(bound.wait(3), "Waitress did not bind its synthetic loopback socket")
            server = captured["server"]
            port = server.effective_port
            response = None
            deadline = time.monotonic() + 3
            while response is None and time.monotonic() < deadline:
                try:
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                    connection.request("GET", "/synthetic")
                    response = connection.getresponse()
                    body = response.read()
                    connection.close()
                except OSError:
                    time.sleep(0.02)
            self.assertIsNotNone(response, "Waitress did not accept its loopback request")
            self.assertEqual(response.status, 200)
            self.assertEqual(body, b"synthetic-loopback-ok")
            server.close()
            worker.join(timeout=35)
            self.assertFalse(worker.is_alive(), "Waitress or its scheduler thread outlived listener close")
