from __future__ import annotations

import json
from unittest import mock

from django.test import TestCase

from workbench.assistant import connectors, polling, service
from workbench.assistant.crypto import encrypt_credentials
from workbench.models import AssistantConnection, AssistantEvent


def create_connection(connector_type: str) -> AssistantConnection:
    if connector_type == "cloudflare":
        return AssistantConnection.objects.create(
            connector_type=AssistantConnection.ConnectorType.CLOUDFLARE,
            name="官网域名", config={},
            credentials_encrypted=encrypt_credentials({"api_token": "cf-token"}),
            poll_interval_seconds=300,
        )
    return AssistantConnection.objects.create(
        connector_type=AssistantConnection.ConnectorType.SITEMAP,
        name="官网站点地图", config={"site_url": "https://example.com"},
        poll_interval_seconds=300,
    )


class CloudflareDraftEventsTests(TestCase):
    """纯函数：DNS 集合 diff 与幂等键。"""

    def setUp(self):
        self.connection_id = "b" * 32

    def test_first_poll_seeds_baseline(self):
        drafts, state = polling.cloudflare_draft_events(self.connection_id, [
            {"name": "example.com", "type": "A", "content": "1.2.3.4"},
        ], {})
        self.assertEqual(drafts, [])
        self.assertEqual(state["dns_records"], [["example.com", "A", "1.2.3.4"]])

    def test_no_change_no_event(self):
        records = [{"name": "example.com", "type": "A", "content": "1.2.3.4"}]
        _drafts, state = polling.cloudflare_draft_events(self.connection_id, records, {})
        drafts, _state = polling.cloudflare_draft_events(self.connection_id, records, state)
        self.assertEqual(drafts, [])

    def test_added_and_removed_produce_one_event(self):
        baseline = [{"name": "example.com", "type": "A", "content": "1.2.3.4"}]
        _drafts, state = polling.cloudflare_draft_events(self.connection_id, baseline, {})
        changed = [
            {"name": "example.com", "type": "A", "content": "5.6.7.8"},
            {"name": "www.example.com", "type": "CNAME", "content": "example.com"},
        ]
        drafts, _state = polling.cloudflare_draft_events(self.connection_id, changed, state)
        self.assertEqual(len(drafts), 1)
        draft = drafts[0]
        self.assertEqual(draft.event_type, "dns.changed")
        self.assertEqual(draft.payload["added"], [
            ["example.com", "A", "5.6.7.8"],
            ["www.example.com", "CNAME", "example.com"],
        ])
        self.assertEqual(draft.payload["removed"], [["example.com", "A", "1.2.3.4"]])
        self.assertTrue(draft.idempotency_key.startswith(f"cloudflare:{self.connection_id}:"))
        # 同一集合基于最新 state 再次 diff：无事件
        replay, _ = polling.cloudflare_draft_events(self.connection_id, changed, _state)
        self.assertEqual(replay, [])


class CloudflarePollTests(TestCase):
    """编排：zones→dns_records 取数与事件落库。"""

    def setUp(self):
        self.connection = create_connection("cloudflare")
        self.records = [
            {"name": "example.com", "type": "A", "content": "1.2.3.4"},
        ]

    def transport(self, records):
        def transport(method, url, headers, timeout):
            if url.endswith("/zones?per_page=50"):
                if headers.get("Authorization") != "Bearer cf-token":
                    return 403, {}, b"{}"
                return 200, {}, json.dumps({
                    "success": True, "result": [{"id": "zone-1", "name": "example.com"}],
                }).encode()
            if "/dns_records" in url:
                return 200, {}, json.dumps({"success": True, "result": records}).encode()
            return 404, {}, b""
        return transport

    def test_baseline_then_change(self):
        with mock.patch.object(connectors, "_urlopen_transport", self.transport(self.records)):
            result = service.run_poll(self.connection)
        self.assertTrue(result["ok"])
        self.assertEqual(result["events_created"], 0)
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.status, AssistantConnection.Status.ACTIVE)
        self.assertEqual(
            self.connection.state["dns_records"], [["example.com", "A", "1.2.3.4"]])

        self.records = [
            {"name": "example.com", "type": "A", "content": "9.9.9.9"},
            {"name": "shop.example.com", "type": "A", "content": "1.2.3.4"},
        ]
        with mock.patch.object(connectors, "_urlopen_transport", self.transport(self.records)):
            result = service.run_poll(self.connection)
        self.assertEqual(result["events_created"], 1)
        events = AssistantEvent.objects.filter(connection=self.connection)
        self.assertEqual(events.count(), 1)
        payload = events.first().payload
        self.assertEqual(payload["added"], [
            ["example.com", "A", "9.9.9.9"],
            ["shop.example.com", "A", "1.2.3.4"],
        ])
        self.assertEqual(payload["removed"], [["example.com", "A", "1.2.3.4"]])
        # 重复轮询不产生重复事件
        with mock.patch.object(connectors, "_urlopen_transport", self.transport(self.records)):
            result = service.run_poll(self.connection)
        self.assertEqual(result["events_created"], 0)
        self.assertEqual(AssistantEvent.objects.filter(connection=self.connection).count(), 1)

    def test_auth_failure_marks_connection_error(self):
        def transport(method, url, headers, timeout):
            return 403, {}, b"{}"

        with mock.patch.object(connectors, "_urlopen_transport", transport):
            result = service.run_poll(self.connection)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "cloudflare_auth_failed")
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.status, AssistantConnection.Status.ERROR)


SAMPLE_SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    '<url><loc>https://example.com/a</loc><lastmod>2026-11-01</lastmod></url>'
    '<url><loc>https://example.com/b</loc></url>'
    '</urlset>'
)


class SitemapDraftEventsTests(TestCase):
    """纯函数：URL/lastmod diff。"""

    def setUp(self):
        self.connection_id = "c" * 32

    def result(self, entries):
        return {"source": "https://example.com/sitemap.xml", "entries": entries}

    def test_first_poll_seeds_baseline(self):
        drafts, state = polling.sitemap_draft_events(
            self.connection_id, self.result({"https://example.com/a": "2026-11-01"}), {})
        self.assertEqual(drafts, [])
        self.assertEqual(state["sitemap_entries"], {"https://example.com/a": "2026-11-01"})

    def test_diff_event_covers_added_changed_removed(self):
        _drafts, state = polling.sitemap_draft_events(
            self.connection_id,
            self.result({"https://example.com/a": "2026-11-01", "https://example.com/b": ""}),
            {},
        )
        changed = self.result({
            "https://example.com/a": "2026-11-20",
            "https://example.com/c": "2026-11-21",
        })
        drafts, _state = polling.sitemap_draft_events(self.connection_id, changed, state)
        self.assertEqual(len(drafts), 1)
        payload = drafts[0].payload
        self.assertEqual(payload["added"], ["https://example.com/c"])
        self.assertEqual(payload["changed"], ["https://example.com/a"])
        self.assertEqual(payload["removed"], ["https://example.com/b"])


class SitemapPollTests(TestCase):
    """编排：robots.txt 引导 + sitemap 解析 + diff 落库。"""

    def setUp(self):
        self.connection = create_connection("sitemap")
        self.sitemap_xml = SAMPLE_SITEMAP_XML

    def transport(self):
        def transport(method, url, headers, timeout):
            if url.endswith("/robots.txt"):
                return 404, {}, b"not found"
            if url.endswith("/sitemap.xml"):
                return 200, {}, self.sitemap_xml.encode()
            return 404, {}, b""
        return transport

    def test_baseline_then_change_and_idempotent_replay(self):
        with mock.patch.object(connectors, "_urlopen_transport", self.transport()):
            result = service.run_poll(self.connection)
        self.assertTrue(result["ok"])
        self.assertEqual(result["events_created"], 0)
        self.assertEqual(result["message_count"], 2)
        self.connection.refresh_from_db()
        self.assertEqual(
            self.connection.state["sitemap_entries"],
            {"https://example.com/a": "2026-11-01", "https://example.com/b": ""},
        )

        self.sitemap_xml = SAMPLE_SITEMAP_XML.replace(
            '<url><loc>https://example.com/b</loc></url>',
            '<url><loc>https://example.com/b</loc><lastmod>2026-11-24</lastmod></url>'
            '<url><loc>https://example.com/new</loc></url>',
        )
        with mock.patch.object(connectors, "_urlopen_transport", self.transport()):
            result = service.run_poll(self.connection)
        self.assertEqual(result["events_created"], 1)
        event = AssistantEvent.objects.filter(connection=self.connection).first()
        self.assertEqual(event.event_type, "sitemap.changed")
        self.assertEqual(event.payload["added"], ["https://example.com/new"])
        self.assertEqual(event.payload["changed"], ["https://example.com/b"])

        # 集合不变：重复轮询无新事件
        with mock.patch.object(connectors, "_urlopen_transport", self.transport()):
            result = service.run_poll(self.connection)
        self.assertEqual(result["events_created"], 0)
        self.assertEqual(AssistantEvent.objects.filter(connection=self.connection).count(), 1)

    def test_sitemap_http_error_marks_connection_error(self):
        def transport(method, url, headers, timeout):
            if url.endswith("/sitemap.xml"):
                return 500, {}, b"boom"
            return 404, {}, b""

        with mock.patch.object(connectors, "_urlopen_transport", transport):
            result = service.run_poll(self.connection)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "sitemap_http_error")
        self.connection.refresh_from_db()
        self.assertEqual(self.connection.status, AssistantConnection.Status.ERROR)
        self.assertTrue(AssistantEvent.objects.filter(
            connection=self.connection,
            event_type=AssistantEvent.EventType.CONNECTION_ERROR,
        ).exists())

    def test_poll_endpoint_end_to_end(self):
        self.connection.status = AssistantConnection.Status.ACTIVE
        self.connection.save(update_fields=["status"])
        with mock.patch.object(connectors, "_urlopen_transport", self.transport()):
            response = self.client.post(f"/api/assistant/connections/{self.connection.id}/poll")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["poll"]["ok"])
