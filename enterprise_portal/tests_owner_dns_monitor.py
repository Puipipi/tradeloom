"""Owner-private DNS monitor tests; every provider response is synthetic."""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command

from . import owner_dns_monitor as dns
from .models import EnterpriseOwnerDnsChangeEvent, EnterpriseOwnerDnsMonitor
from .testing import EmailVerifiedClient, EmailVerifiedTestCase

ZONE = "a" * 32
TOKEN = "synthetic-token-never-persisted"
def zone_response():
    return {"success": True, "result": {"id": ZONE, "name": "dns-monitor.invalid"}}


def page_response(records, page, pages, total):
    with_ids = [{**record, "id": record.get("id", f"id-{record['name']}-{record['type']}-{record['content']}")}
                for record in records]
    return {"success": True, "result": with_ids, "result_info": {
        "page": page, "per_page": 100, "count": len(with_ids), "total_pages": pages, "total_count": total}}


class FakeCloudflare:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.calls = []

    def __call__(self, url, token):
        self.calls.append((url, token))
        assert token == TOKEN
        if url.endswith("/zones/" + ZONE):
            payload = zone_response()
        else:
            index = len([call for call in self.calls if "/dns_records?" in call[0]]) - 1
            payload = self.snapshots[index]
        return 200, url, json.dumps(payload).encode()


class OwnerDnsMonitorTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        User = get_user_model()
        cls.owner = User.objects.create_user("dns-owner", email="dns-owner@example.invalid")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.other = User.objects.create_user("dns-other", email="dns-other@example.invalid")
        cls.other.groups.add(Group.objects.get(name="企业老板"))
        cls.registrar = User.objects.create_user("dns-factory", email="dns-factory@example.invalid")
        cls.registrar.groups.add(Group.objects.get(name="工厂登记员"))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.monitor, _ = dns.register(self.owner)
        self.credentials = patch.object(dns, "_configured_credentials", return_value=(ZONE, TOKEN))
        self.credentials.start()
        self.addCleanup(self.credentials.stop)

    def snapshot(self, *records):
        rows = list(records)
        return [page_response(rows, 1, 1, len(rows))]

    def test_opt_in_is_local_first_read_is_silent_and_event_is_redacted_and_owner_private(self):
        call = FakeCloudflare(self.snapshot({"name": "secret.invalid", "type": "TXT", "content": "txt-secret"}))
        with patch.object(dns, "_fetch_complete_snapshot", wraps=dns._fetch_complete_snapshot) as fetch:
            first = dns.check(self.owner, self.monitor.pk, transport=call)
            self.assertEqual(first["status"], "baseline_created")
            self.assertEqual(fetch.call_count, 1)
        self.monitor.refresh_from_db()
        self.assertTrue(self.monitor.zone_fingerprint)
        self.assertNotEqual(self.monitor.zone_fingerprint, ZONE)
        self.assertEqual(self.monitor.status, "ready")
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), 0)

        changed = FakeCloudflare(self.snapshot({"name": "secret.invalid", "type": "TXT", "content": "new-secret"}))
        result = dns.check(self.owner, self.monitor.pk, transport=changed)
        self.assertEqual(result["status"], "changed")
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), 1)
        event = EnterpriseOwnerDnsChangeEvent.objects.get()
        self.assertEqual(event.summary, {"added": 1, "removed": 1, "total": 1})
        serialized = json.dumps({"monitor": self.monitor.record_fingerprints, "event": event.summary,
                                 "before": event.previous_fingerprint, "after": event.current_fingerprint})
        self.assertNotIn("secret.invalid", serialized)
        self.assertNotIn("txt-secret", serialized)
        self.assertNotIn("new-secret", serialized)
        self.assertNotIn(TOKEN, serialized)

        replay = FakeCloudflare(self.snapshot({"name": "secret.invalid", "type": "TXT", "content": "new-secret"}))
        self.assertEqual(dns.check(self.owner, self.monitor.pk, transport=replay)["status"], "unchanged")
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), 1)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/dns-monitors/").json(), {"monitors": []})
        with self.assertRaises(dns.CheckFailure) as missing:
            dns.check(self.other, self.monitor.pk, transport=replay)
        self.assertEqual(missing.exception.code, "monitor_not_found")

    def test_a_to_b_to_a_to_b_emits_each_transition(self):
        a = {"name": "a.invalid", "type": "A", "content": "192.0.2.1"}
        b = {"name": "a.invalid", "type": "A", "content": "192.0.2.2"}
        results = []
        for record in (a, b, b, a, b):
            results.append(dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot(record)))
                           ["status"])
        self.assertEqual(results, ["baseline_created", "changed", "unchanged", "changed", "changed"])
        self.assertEqual(list(EnterpriseOwnerDnsChangeEvent.objects.order_by("revision").values_list("revision", flat=True)),
                         [2, 4, 5])

    def test_pagination_requires_complete_consistent_pages_and_fixed_host(self):
        rows = [{"name": f"r{i}.invalid", "type": "A", "content": f"192.0.2.{i % 200 + 1}"}
                for i in range(101)]
        pages = FakeCloudflare([page_response(rows[:100], 1, 2, 101), page_response(rows[100:], 2, 2, 101)])
        zone_fp, digest, record_digests = dns._fetch_complete_snapshot(ZONE, TOKEN, transport=pages)
        self.assertEqual(zone_fp, dns._keyed(ZONE, "tradeloom-owner-dns-zone-v1"))
        self.assertEqual(len(record_digests), 101)
        self.assertTrue(digest)
        self.assertTrue(all(url.startswith(dns.API_BASE + "/zones/" + ZONE) for url, _ in pages.calls))
        self.assertTrue(all(url.startswith("https://api.cloudflare.com/") for url, _ in pages.calls))

        incomplete = FakeCloudflare([page_response(rows[:100], 1, 2, 101)])
        with self.assertRaises(dns.CheckFailure):
            dns._fetch_complete_snapshot(ZONE, TOKEN, transport=incomplete)

        collision_rows = rows[:100]
        collision_rows[0]["id"] = "same-record-id"
        final_page = [dict(rows[100], id="same-record-id")]
        duplicate = FakeCloudflare([page_response(collision_rows, 1, 2, 101),
                                    page_response(final_page, 2, 2, 101)])
        with self.assertRaises(dns.CheckFailure) as repeated:
            dns._fetch_complete_snapshot(ZONE, TOKEN, transport=duplicate)
        self.assertEqual(repeated.exception.code, "cloudflare_duplicate_record")

        wrong_anchor = FakeCloudflare([page_response([], 1, 1, 0)])
        with self.assertRaises(dns.CheckFailure) as changed:
            dns._fetch_complete_snapshot(ZONE, TOKEN, "f" * 64, wrong_anchor)
        self.assertEqual(changed.exception.code, "cloudflare_zone_changed_rebind_required")
        self.assertEqual(len(wrong_anchor.calls), 1)
        self.assertNotIn("/dns_records?", wrong_anchor.calls[0][0])

    def test_zone_change_refuses_implicit_rebind_and_concurrent_old_read_is_stale(self):
        dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot()))
        with patch.object(dns, "_fetch_complete_snapshot", return_value=("2" * 64, "3" * 64, [])):
            with self.assertRaises(dns.CheckFailure) as changed:
                dns.check(self.owner, self.monitor.pk)
        self.assertEqual(changed.exception.code, "cloudflare_zone_changed_rebind_required")
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.status, "zone_changed")
        self.assertEqual(self.monitor.zone_fingerprint, dns._keyed(ZONE, "tradeloom-owner-dns-zone-v1"))

        self.monitor.status = "ready"
        self.monitor.save(update_fields=["status"])
        def stale(*args, **kwargs):
            current = EnterpriseOwnerDnsMonitor.objects.get(pk=self.monitor.pk)
            current.revision += 1
            current.save(update_fields=["revision"])
            return dns._keyed(ZONE, "tradeloom-owner-dns-zone-v1"), "4" * 64, []
        with patch.object(dns, "_fetch_complete_snapshot", side_effect=stale):
            with self.assertRaises(dns.CheckFailure) as result:
                dns.check(self.owner, self.monitor.pk)
        self.assertEqual(result.exception.code, "stale_observation")
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), 0)

    def test_latest_dns_summary_requires_saved_state_and_does_not_claim_site_health(self):
        pane = "/enterprise/console/panes/operations/?dns_monitor_result=checked"
        before = self.client.get(pane)
        self.assertContains(before, "尚未检查")
        self.assertNotContains(before, "检查已完成")
        self.assertContains(before, "不检查公网能否打开网站")
        a = {"name": "a.invalid", "type": "A", "content": "192.0.2.1"}
        b = {"name": "a.invalid", "type": "A", "content": "192.0.2.2"}
        for record, label in [(a, "首次读取完成"), (b, "新增 1 条，移除 1 条"), (b, "域名记录没有变化")]:
            dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot(record)))
            self.assertContains(self.client.get(pane), label)
        for code, text in [("provider_http_error", "请核对读取权限"),
                           ("provider_invalid_response", "返回的内容无法识别"),
                           ("stored_snapshot_invalid", "对照记录不完整")]:
            self.assertContains(self.client.get(pane.replace("checked", code)), text)

    def test_invalid_old_comparison_is_not_replaced_or_counted_as_empty(self):
        dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot()))
        self.monitor.refresh_from_db()
        prior = self.monitor.baseline_fingerprint
        for damaged in ({"unsupported": 1}, ["wrong-format"]):
            EnterpriseOwnerDnsMonitor.objects.filter(pk=self.monitor.pk).update(record_fingerprints=damaged)
            with patch.object(dns, "_fetch_complete_snapshot") as read:
                with self.assertRaises(dns.CheckFailure) as raised:
                    dns.check(self.owner, self.monitor.pk)
            self.assertEqual(raised.exception.code, "stored_snapshot_invalid")
            read.assert_not_called()
            self.monitor.refresh_from_db()
            self.assertEqual(self.monitor.status, "unavailable")
            self.assertEqual(self.monitor.record_fingerprints, damaged)
            self.assertEqual(self.monitor.baseline_fingerprint, prior)
            self.assertFalse(EnterpriseOwnerDnsChangeEvent.objects.exists())

    def test_only_verified_owner_sees_controls_and_posts_require_csrf(self):
        owner_pane = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(owner_pane, "立即检查已配置 Zone")
        self.assertContains(self.client.get("/enterprise/console/"), "立即检查已配置 Zone")
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(f"/enterprise/workbench/assistant/dns-monitors/{self.monitor.pk}/check/").status_code, 403)
        from .email_login import VERIFIED
        session = self.client.session
        session.pop(VERIFIED, None)
        session.save()
        unverified = self.client.get("/enterprise/console/panes/operations/", follow=False)
        self.assertEqual(unverified.status_code, 302)
        self.assertNotIn("立即检查已配置 Zone", unverified.content.decode())
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/dns-monitors/").status_code, 403)
        self.assertEqual(self.client.get("/enterprise/console/panes/operations/").status_code, 403)

    def test_explicit_rebind_resets_only_current_baseline_and_preserves_history(self):
        a = {"name": "a.invalid", "type": "A", "content": "192.0.2.1"}
        b = {"name": "a.invalid", "type": "A", "content": "192.0.2.2"}
        dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot(a)))
        dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot(b)))
        event_count = EnterpriseOwnerDnsChangeEvent.objects.count()
        EnterpriseOwnerDnsMonitor.objects.filter(pk=self.monitor.pk).update(status="zone_changed")
        response = self.client.post(f"/enterprise/workbench/assistant/dns-monitors/{self.monitor.pk}/rebind/")
        self.assertEqual(response.status_code, 302)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.status, "registered")
        self.assertEqual(self.monitor.zone_fingerprint, "")
        self.assertEqual(self.monitor.baseline_fingerprint, "")
        self.assertEqual(self.monitor.record_fingerprints, [])
        self.assertIsNone(self.monitor.last_checked_at)
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), event_count)
        baseline = dns.check(self.owner, self.monitor.pk, transport=FakeCloudflare(self.snapshot(b)))
        self.assertEqual(baseline["status"], "baseline_created")
        self.assertEqual(EnterpriseOwnerDnsChangeEvent.objects.count(), event_count)
