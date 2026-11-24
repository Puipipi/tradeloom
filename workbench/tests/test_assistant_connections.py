from __future__ import annotations

import json
import poplib
from unittest import mock

from django.test import TestCase

from workbench.assistant import connectors, service
from workbench.assistant.crypto import (
    AssistantCryptoError,
    decrypt_credentials,
    encrypt_credentials,
)
from workbench.models import AssistantConnection, AssistantEvent

EMAIL_CONFIG = {
    "host": "pop.example.com",
    "port": 995,
    "use_ssl": True,
    "username": "user@example.com",
    "smtp_host": "smtp.example.com",
    "smtp_port": 465,
}
EMAIL_CREDENTIALS = {"password": "secret-password"}


class AssistantCryptoTests(TestCase):
    """凭据混淆：往返一致、篡改检测、格式拒绝。"""

    def test_roundtrip(self):
        sealed = encrypt_credentials(EMAIL_CREDENTIALS)
        self.assertEqual(set(sealed), {"v", "nonce", "ciphertext", "mac"})
        self.assertNotIn("secret-password", json.dumps(sealed))
        self.assertEqual(decrypt_credentials(sealed), EMAIL_CREDENTIALS)

    def test_tampered_ciphertext_is_rejected(self):
        sealed = encrypt_credentials(EMAIL_CREDENTIALS)
        suffix = sealed["ciphertext"][-2:]
        sealed["ciphertext"] = sealed["ciphertext"][:-2] + ("AA" if suffix != "AA" else "BB")
        with self.assertRaises(AssistantCryptoError):
            decrypt_credentials(sealed)

    def test_corrupt_format_is_rejected(self):
        with self.assertRaises(AssistantCryptoError):
            decrypt_credentials({"v": 1, "nonce": "AA", "ciphertext": "AAA", "mac": "AAA"})
        with self.assertRaises(AssistantCryptoError):
            decrypt_credentials("not-a-dict")


def create_connection_payload(connector_type: str) -> dict:
    if connector_type == "email":
        return {"connector_type": "email", "name": "邮箱", "config": EMAIL_CONFIG,
                "credentials": EMAIL_CREDENTIALS}
    if connector_type == "cloudflare":
        return {"connector_type": "cloudflare", "name": "域名", "config": {},
                "credentials": {"api_token": "cf-token"}}
    return {"connector_type": "sitemap", "name": "站点地图",
            "config": {"site_url": "https://example.com"}}


class AssistantConnectionApiTests(TestCase):
    """连接 CRUD：校验、凭据不回显、状态切换与删除。"""

    def create_email_connection(self, name="企业邮箱"):
        body = {**create_connection_payload("email"), "name": name}
        response = self.client.post("/api/assistant/connections", data=json.dumps(body),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["connection"]

    def test_create_email_connection_stores_credentials_without_echo(self):
        connection = self.create_email_connection()
        self.assertEqual(connection["connector_type"], "email")
        self.assertEqual(connection["status"], "disabled")
        self.assertTrue(connection["has_credentials"])
        self.assertNotIn("credentials", connection)
        row = AssistantConnection.objects.get(pk=connection["id"])
        self.assertEqual(decrypt_credentials(row.credentials_encrypted), EMAIL_CREDENTIALS)
        self.assertEqual(row.poll_interval_seconds, 120)

    def test_create_cloudflare_and_sitemap_connections(self):
        cloudflare = self.client.post("/api/assistant/connections", data=json.dumps(
            create_connection_payload("cloudflare")), content_type="application/json")
        self.assertEqual(cloudflare.status_code, 201, cloudflare.content)
        sitemap = self.client.post("/api/assistant/connections", data=json.dumps(
            create_connection_payload("sitemap")), content_type="application/json")
        self.assertEqual(sitemap.status_code, 201, sitemap.content)
        self.assertIsNone(AssistantConnection.objects.get(
            pk=sitemap.json()["connection"]["id"]).credentials_encrypted)

    def test_create_validation_errors(self):
        cases = [
            ({"connector_type": "imap", "name": "x", "config": {}}, "invalid_connector_type"),
            ({"connector_type": "email", "name": "x", "config": {"host": "h"}}, "invalid_config"),
            ({"connector_type": "email", "name": "x", "config": EMAIL_CONFIG,
              "credentials": {"password": ""}}, "invalid_credentials"),
            ({"connector_type": "cloudflare", "name": "x", "config": {}, "credentials": {}},
             "invalid_credentials"),
            ({"connector_type": "sitemap", "name": "x", "config": {"site_url": "ftp://x"}},
             "invalid_config"),
            ({"connector_type": "sitemap", "name": "x", "config": {"site_url": "https://example.com"},
              "credentials": {"password": "p"}}, "invalid_credentials"),
        ]
        for body, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                response = self.client.post(
                    "/api/assistant/connections", data=json.dumps(body), content_type="application/json")
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(response.json()["code"], expected_code)

    def test_patch_updates_name_interval_and_enables(self):
        connection = self.create_email_connection()
        connection_id = connection["id"]
        patched = self.client.patch(
            f"/api/assistant/connections/{connection_id}",
            data=json.dumps({"name": "企业邮箱（改）", "poll_interval_seconds": 60, "status": "active"}),
            content_type="application/json")
        self.assertEqual(patched.status_code, 200, patched.content)
        data = patched.json()["connection"]
        self.assertEqual(data["name"], "企业邮箱（改）")
        self.assertEqual(data["poll_interval_seconds"], 60)
        self.assertEqual(data["status"], "active")

        bad = self.client.patch(
            f"/api/assistant/connections/{connection_id}",
            data=json.dumps({"status": "error"}), content_type="application/json")
        self.assertEqual(bad.status_code, 422)
        unknown = self.client.patch(
            f"/api/assistant/connections/{connection_id}",
            data=json.dumps({"state": {}}), content_type="application/json")
        self.assertEqual(unknown.status_code, 422)

    def test_patch_config_resets_dedup_state(self):
        connection = self.create_email_connection()
        connection_id = connection["id"]
        AssistantConnection.objects.filter(pk=connection_id).update(
            state={"last_seen_uidls": ["a", "b"]}, status=AssistantConnection.Status.ACTIVE)
        patched = self.client.patch(
            f"/api/assistant/connections/{connection_id}",
            data=json.dumps({"config": {**EMAIL_CONFIG, "host": "pop2.example.com"}}),
            content_type="application/json")
        self.assertEqual(patched.status_code, 200, patched.content)
        row = AssistantConnection.objects.get(pk=connection_id)
        self.assertEqual(row.config["host"], "pop2.example.com")
        self.assertEqual(row.state, {})

    def test_delete_connection(self):
        connection = self.create_email_connection()
        connection_id = connection["id"]
        deleted = self.client.delete(f"/api/assistant/connections/{connection_id}")
        self.assertEqual(deleted.status_code, 200)
        missing = self.client.get(f"/api/assistant/connections/{connection_id}/events")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["code"], "connection_not_found")

    def test_events_endpoint_lists_payloads(self):
        connection = self.create_email_connection()
        row = AssistantConnection.objects.get(pk=connection["id"])
        AssistantEvent.objects.create(
            connection=row,
            event_type=AssistantEvent.EventType.CONNECTION_ERROR,
            payload={"code": "email_connect_failed", "message": "超时"},
            idempotency_key=f"error:{row.id}:2026-11-24",
        )
        events = self.client.get(f"/api/assistant/connections/{row.id}/events").json()["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "connection.error")
        self.assertEqual(events[0]["payload"]["code"], "email_connect_failed")

    def test_overview_counts_and_daemon_placeholder(self):
        self.create_email_connection()
        overview = self.client.get("/api/assistant/overview").json()
        self.assertEqual(overview["counts"]["connections"], 1)
        self.assertEqual(overview["counts"]["connections_active"], 0)
        self.assertEqual(overview["counts"]["pending_suggestions"], 0)
        self.assertIsNone(overview["daemon"]["pid"])
        self.assertFalse(overview["daemon"]["fresh"])

    def test_assistant_center_page_renders(self):
        self.create_email_connection("页面邮箱")
        response = self.client.get("/assistant-center")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertIn('data-testid="assistant-workbench"', content)
        self.assertIn("页面邮箱", content)
        self.assertIn("中心助手", content)


class FakePop3:
    def __init__(self, *, fail_pass: bool = False):
        self.commands: list[tuple[str, object]] = []
        self.fail_pass = fail_pass

    def user(self, username: str):
        self.commands.append(("user", username))
        return b"+OK"

    def pass_(self, password: str):
        self.commands.append(("pass", password))
        if self.fail_pass:
            raise poplib.error_proto(b"-ERR invalid credentials")
        return b"+OK"

    def stat(self):
        return 3, 1024

    def quit(self):
        self.commands.append(("quit", None))
        return b"+OK"


def cloudflare_transport(expected_token: str = "cf-token"):
    def transport(method, url, headers, timeout):
        if method == "GET" and url.endswith("/zones?per_page=50"):
            if headers.get("Authorization") != f"Bearer {expected_token}":
                return 403, {}, b"{}"
            return 200, {"Content-Type": "application/json"}, json.dumps({
                "success": True,
                "result": [{"id": "zone-1", "name": "example.com"}],
            }).encode()
        return 404, {}, b""
    return transport


def sitemap_transport(*, sitemap_xml: str | None = None, broken: bool = False):
    def transport(method, url, headers, timeout):
        if url.endswith("/robots.txt"):
            return 404, {}, b"not found"
        if url.endswith("/sitemap.xml"):
            if broken:
                return 200, {}, b"<urlset><url>"
            return 200, {"Content-Type": "application/xml"}, (sitemap_xml or "").encode()
        return 404, {}, b""
    return transport


SAMPLE_SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    '<url><loc>https://example.com/a</loc><lastmod>2026-11-01</lastmod></url>'
    '<url><loc>https://example.com/b</loc></url>'
    '</urlset>'
)


class AssistantConnectionTestEndpointTests(TestCase):
    """连接测试（dry-run）：假传输层，不触网。"""

    def create_connection(self, connector_type: str) -> str:
        response = self.client.post("/api/assistant/connections", data=json.dumps(
            create_connection_payload(connector_type)), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["connection"]["id"]

    def test_email_connection_success_and_failures(self):
        connection_id = self.create_connection("email")
        row = AssistantConnection.objects.get(pk=connection_id)

        with mock.patch.object(connectors, "_default_pop3_factory",
                               lambda host, port, use_ssl: FakePop3()):
            success = service.test_connection(row)
        self.assertTrue(success["ok"])
        self.assertEqual(success["summary"]["mailbox_messages"], 3)

        with mock.patch.object(connectors, "_default_pop3_factory",
                               lambda host, port, use_ssl: FakePop3(fail_pass=True)):
            auth_failed = service.test_connection(row)
        self.assertFalse(auth_failed["ok"])
        self.assertEqual(auth_failed["error_code"], "email_auth_failed")

        def unreachable(host, port, use_ssl):
            raise OSError("refused")

        with mock.patch.object(connectors, "_default_pop3_factory", unreachable):
            connect_failed = service.test_connection(row)
        self.assertFalse(connect_failed["ok"])
        self.assertEqual(connect_failed["error_code"], "email_connect_failed")

    def test_email_test_endpoint_uses_default_factory(self):
        connection_id = self.create_connection("email")
        with mock.patch.object(connectors, "_default_pop3_factory",
                               lambda host, port, use_ssl: FakePop3()):
            result = self.client.post(
                f"/api/assistant/connections/{connection_id}/test").json()["test"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"]["mailbox_messages"], 3)

    def test_test_endpoint_reports_unreadable_credentials(self):
        connection_id = self.create_connection("email")
        AssistantConnection.objects.filter(pk=connection_id).update(credentials_encrypted=None)
        result = self.client.post(
            f"/api/assistant/connections/{connection_id}/test").json()["test"]
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "credentials_unreadable")

    def test_cloudflare_connection_with_fake_transport(self):
        connection_id = self.create_connection("cloudflare")
        row = AssistantConnection.objects.get(pk=connection_id)

        with mock.patch.object(connectors, "_urlopen_transport", cloudflare_transport()):
            result = service.test_connection(row)
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"]["zones"], 1)
        self.assertEqual(result["summary"]["zone_names"], ["example.com"])

        with mock.patch.object(connectors, "_urlopen_transport",
                               cloudflare_transport(expected_token="other")):
            denied = service.test_connection(row)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error_code"], "cloudflare_auth_failed")

    def test_sitemap_connection_with_fake_transport(self):
        connection_id = self.create_connection("sitemap")
        row = AssistantConnection.objects.get(pk=connection_id)

        with mock.patch.object(connectors, "_urlopen_transport",
                               sitemap_transport(sitemap_xml=SAMPLE_SITEMAP_XML)):
            result = service.test_connection(row)
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"]["urls"], 2)
        self.assertEqual(result["summary"]["source"], "https://example.com/sitemap.xml")

        with mock.patch.object(connectors, "_urlopen_transport", sitemap_transport(broken=True)):
            invalid = service.test_connection(row)
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error_code"], "sitemap_invalid")

    def test_connection_error_fallback_for_unknown_type(self):
        row = AssistantConnection(
            connector_type="carrier-pigeon", name="鸽", config={},
            credentials_encrypted=encrypt_credentials({"password": "x"}))
        with self.assertRaises(connectors.ConnectorError) as caught:
            connectors.test_connection(row, pop3_factory=lambda *args: FakePop3())
        self.assertEqual(caught.exception.code, "unknown_connector")
