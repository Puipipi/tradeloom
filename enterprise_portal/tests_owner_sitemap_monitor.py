"""Synthetic-only owner sitemap monitoring tests; no DNS or HTTP egress."""
import gzip
import json
import socket
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command

from . import owner_sitemap_monitor as sitemap
from .models import (EnterpriseOwnerSitemapChangeEvent, EnterpriseOwnerSitemapMonitor,
                     EnterpriseOwnerSitemapReview, OwnerSitemapReviewTask)
from .owner_sitemap_scheduler import run_due_checks
from .testing import EmailVerifiedClient, EmailVerifiedTestCase

ORIGIN = "https://www.example.com"
PUBLIC = (socket.AF_INET, socket.SOCK_STREAM, 6, ("93.184.216.34", 443))
PUBLIC_DNS = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
PRIVATE_DNS = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))


def xml_urlset(entries):
    rows = "".join(f"<url><loc>{loc}</loc>{f'<lastmod>{lastmod}</lastmod>' if lastmod else ''}</url>"
                   for loc, lastmod in entries)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="{sitemap.SITEMAP_NS}">{rows}</urlset>'.encode()


def xml_index(children):
    rows = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f'<sitemapindex xmlns="{sitemap.SITEMAP_NS}">{rows}</sitemapindex>'.encode()


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, host, address, timeout):
        self.calls.append((url, host, address, timeout))
        result = self.responses.get(url)
        if result is None:
            return 404, {}, b"", url
        return result[0], result[1], result[2], url


class OwnerSitemapMonitorTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        User = get_user_model()
        cls.owner = User.objects.create_user("sitemap-owner", email="sitemap-owner@example.invalid")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.other = User.objects.create_user("sitemap-other", email="sitemap-other@example.invalid")
        cls.other.groups.add(Group.objects.get(name="企业老板"))
        cls.registrar = User.objects.create_user("sitemap-factory", email="sitemap-factory@example.invalid")
        cls.registrar.groups.add(Group.objects.get(name="工厂登记员"))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.monitor, _ = sitemap.register(self.owner, ORIGIN)
        self.assertFalse(self.monitor.automatic_checks_enabled)

    def test_review_saved_public_page_is_owner_only_never_fetches_or_echoes_content(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.urls import reverse
        url = reverse("enterprise-owner-page-review")
        self.assertContains(self.client.get("/enterprise/console/panes/operations/"),url)
        def submit(html, name="public.html"):
            return self.client.post(url,{"page":SimpleUploadedFile(name,html)})
        page = b"""<html><head><title>PrivateSample</title><meta NAME=googlebot content="follow,NOINDEX">
          <link rel="canonical" href="https://example.invalid/PrivateSample">
          <script src="https://example.invalid/secret"></script></head>
          <body><img src="x"><img alt=""><img alt="red"><template><img></template></body></html>"""
        with patch.object(sitemap,"_resolve_public",side_effect=AssertionError), patch("socket.getaddrinfo",side_effect=AssertionError):
            result = submit(page)
        self.assertContains(result,"发现禁止收录标记")
        self.assertContains(result,"共 3 张，缺少说明属性 1 张，说明留空 1 张")
        self.assertContains(result,"返回运营管理")
        self.assertNotContains(result,"PrivateSample")
        self.assertNotContains(result,"example.invalid/secret")
        self.assertIn("no-store",result["Cache-Control"])
        self.assertContains(submit(b'<head><meta name="robots" content="none"></head>'),"发现禁止收录标记")
        self.assertContains(submit(b'<html><head><meta name="robots" content="nofollow"></head></html>'),"未发现禁止收录标记")
        for body in (b"",b"not html",b"\xff",b"X"*(1024*1024+1)):
            self.assertContains(submit(body),"返回运营管理",status_code=400)
        self.assertEqual(submit(page,"unrelated.pdf").status_code,400)
        self.assertEqual(self.client.get(url).status_code,405)
        self.assertFalse(EnterpriseOwnerSitemapChangeEvent.objects.exists())
        self.client.force_login(self.registrar)
        self.assertEqual(submit(page).status_code,403)

    def direct_responses(self, entries, *, robots_status=200, gzip_xml=False):
        body = xml_urlset(entries)
        headers = {"content-type": "application/xml", "content-encoding": "identity"}
        url = ORIGIN + "/sitemap.xml"
        if gzip_xml:
            headers["content-encoding"] = "gzip"
            body = gzip.compress(body)
        return FakeTransport({
            ORIGIN + "/robots.txt": (robots_status, {"content-type": "text/plain"}, b"", ORIGIN + "/robots.txt"),
            url: (200, headers, body, url),
        })

    def checked(self, fake, monitor=None):
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC) as resolver:
            result = sitemap.check(self.owner, (monitor or self.monitor).pk,
                                   transport=fake, resolver=resolver)
        resolver.assert_called_once_with("www.example.com", sitemap.MAX_DNS_SECONDS)
        return result

    @patch.object(sitemap, "_resolve_public", return_value=PUBLIC)
    @patch.object(sitemap, "_pinned_https_get")
    def test_checked_banner_requires_a_successful_check_for_the_current_site(self, fetch, resolve):
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        route = f"/enterprise/workbench/assistant/sitemap-monitors/{self.monitor.pk}/"
        checked = "/enterprise/console/panes/operations/?sitemap_result=checked"
        message = "检查已完成；请查看站点状态和变更摘要。"

        def assert_no_completion(state):
            with self.subTest(state=state):
                self.assertNotContains(self.client.get(checked), message)

        assert_no_completion("registered")
        fake = self.direct_responses([(ORIGIN + "/product/a", "2026-01-01")])
        fetch.side_effect = lambda url, *_: fake.responses[url]
        csrf = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value}
        success = self.client.post(route + "check/", csrf)
        self.assertRedirects(success, checked, fetch_redirect_response=False)
        self.assertContains(self.client.get(success.url), message)

        self.monitor.refresh_from_db()
        for field, empty in (("baseline_fingerprint", ""), ("last_checked_at", None)):
            EnterpriseOwnerSitemapMonitor.objects.filter(pk=self.monitor.pk).update(**{field: empty})
            assert_no_completion(field)
            self.monitor.save(update_fields=[field])

        resolve.side_effect = sitemap.SitemapFailure("site_dns_timeout")
        failure = self.client.post(route + "check/", csrf)
        self.assertContains(self.client.get(failure.url), "站点 DNS 检查超时，未保存快照。")
        assert_no_completion("unavailable")

        rebound = self.client.post(route + "rebind/", {
            **csrf, "site_origin": "https://new.example.com", "confirm": "yes",
        })
        self.assertContains(self.client.get(rebound.url), "新站点已绑定；请明确检查并建立新基线。")
        assert_no_completion("rebound")
        self.client.force_login(self.other)
        assert_no_completion("no monitor")

    def test_robots_sitemapindex_baseline_diff_order_and_idempotence(self):
        index_url = ORIGIN + "/index.xml"
        a_url, b_url = ORIGIN + "/maps/a.xml", ORIGIN + "/maps/b.xml"
        a_loc, b_loc, c_loc = ORIGIN + "/product/a", ORIGIN + "/product/b", ORIGIN + "/product/c"

        def indexed(a_entries, b_entries, child_order=(a_url, b_url)):
            return FakeTransport({
                ORIGIN + "/robots.txt": (200, {"content-type": "text/plain"},
                    f"User-agent: *\nSitemap: {index_url}\n".encode(), ORIGIN + "/robots.txt"),
                index_url: (200, {"content-type": "application/xml"}, xml_index(child_order), index_url),
                a_url: (200, {"content-type": "application/xml"}, xml_urlset(a_entries), a_url),
                b_url: (200, {"content-type": "application/xml"}, xml_urlset(b_entries), b_url),
            })

        baseline = self.checked(indexed([(a_loc, "2026-01-01")], [(b_loc, "2026-01-02")]))
        self.assertEqual(baseline["status"], "baseline_created")
        self.assertEqual(baseline["entry_count"], 2)
        self.assertEqual(baseline["sitemap_count"], 3)
        self.assertEqual(EnterpriseOwnerSitemapChangeEvent.objects.count(), 0)

        reordered_transport = indexed([(a_loc, "2026-01-01")], [(b_loc, "2026-01-02")],
                                      child_order=(b_url, a_url))
        reordered = self.checked(reordered_transport)
        self.assertEqual(reordered["status"], "unchanged")
        self.assertEqual(EnterpriseOwnerSitemapChangeEvent.objects.count(), 0)

        changed = self.checked(indexed([(a_loc, "2026-02-01"), (c_loc, "2026-02-03")], []))
        self.assertEqual(changed["status"], "changed")
        event = EnterpriseOwnerSitemapChangeEvent.objects.get(owner=self.owner, monitor=self.monitor)
        self.assertEqual(event.summary, {"added": 1, "removed": 1, "modified": 1, "total": 2, "sitemaps": 3})
        self.monitor.refresh_from_db()
        stored = json.dumps(self.monitor.entry_hashes)
        self.assertNotIn(a_loc, stored)
        self.assertNotIn(b_loc, stored)
        self.assertNotIn(c_loc, stored)
        self.assertNotIn("previous_fingerprint", self.client.get(
            "/enterprise/workbench/assistant/sitemap-monitors/").content.decode())

        replay = self.checked(indexed([(a_loc, "2026-02-01"), (c_loc, "2026-02-03")], []))
        self.assertEqual(replay["status"], "unchanged")
        self.assertEqual(EnterpriseOwnerSitemapChangeEvent.objects.count(), 1)
        self.assertFalse(any(url.endswith(("/product/a", "/product/b", "/product/c"))
                             for url, _host, _address, _timeout in reordered_transport.calls))

    def test_fallback_gzip_xml_namespace_and_utf8_entity_refusal(self):
        loc = ORIGIN + "/page"
        gzipped = self.checked(self.direct_responses([(loc, "2026-03-10")], robots_status=404, gzip_xml=True))
        self.assertEqual(gzipped["status"], "baseline_created")

        self.monitor.refresh_from_db()
        old_fp = self.monitor.current_fingerprint
        bad = FakeTransport({
            ORIGIN + "/robots.txt": (200, {}, b"", ORIGIN + "/robots.txt"),
            ORIGIN + "/sitemap.xml": (200, {}, b'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE x [<!ENTITY e "x">]>'
                                                     + f'<urlset xmlns="{sitemap.SITEMAP_NS}"/>'.encode(),
                                      ORIGIN + "/sitemap.xml"),
        })
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC):
            with self.assertRaises(sitemap.SitemapFailure) as refused:
                sitemap.check(self.owner, self.monitor.pk, transport=bad)
        self.assertEqual(refused.exception.code, "sitemap_xml_entities_refused")
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_fingerprint, old_fp)
        self.assertEqual(EnterpriseOwnerSitemapChangeEvent.objects.count(), 0)

    def test_same_origin_public_dns_pinning_and_limits_fail_closed(self):
        with patch.object(sitemap.socket, "getaddrinfo", return_value=[PUBLIC_DNS]):
            self.assertEqual(sitemap._resolve_public("public.example", 1), PUBLIC)
        with patch.object(sitemap.socket, "getaddrinfo", return_value=[PUBLIC_DNS, PRIVATE_DNS]):
            with self.assertRaises(sitemap.SitemapFailure) as blocked:
                sitemap._resolve_public("mixed.example", 1)
        self.assertEqual(blocked.exception.code, "site_not_public")

        cross = FakeTransport({
            ORIGIN + "/robots.txt": (200, {}, f"Sitemap: https://evil.example/sitemap.xml\n".encode(),
                                      ORIGIN + "/robots.txt"),
        })
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC):
            with self.assertRaises(sitemap.SitemapFailure) as refused:
                sitemap.check(self.owner, self.monitor.pk, transport=cross)
        self.assertEqual(refused.exception.code, "sitemap_cross_origin_refused")
        self.assertEqual(len(cross.calls), 1)

        child_index = ORIGIN + "/index.xml"
        other = ORIGIN + "/nested.xml"
        nested = FakeTransport({
            ORIGIN + "/robots.txt": (200, {}, f"Sitemap: {child_index}\n".encode(), ORIGIN + "/robots.txt"),
            child_index: (200, {}, xml_index([other]), child_index),
            other: (200, {}, xml_index([]), other),
        })
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC):
            with self.assertRaises(sitemap.SitemapFailure) as refused_nested:
                sitemap.check(self.owner, self.monitor.pk, transport=nested)
        self.assertEqual(refused_nested.exception.code, "sitemap_nested_index_refused")

    def test_authentication_owner_isolation_csrf_and_rebind_history(self):
        self.assertContains(self.client.get("/enterprise/console/panes/operations/"), "立即检查站点地图")
        self.assertContains(self.client.get("/enterprise/console/"), "站点地图变更监控")
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(f"/enterprise/workbench/assistant/sitemap-monitors/{self.monitor.pk}/check/").status_code, 403)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/sitemap-monitors/").json(), {"monitors": []})
        with self.assertRaises(sitemap.SitemapFailure) as missing:
            sitemap.check(self.other, self.monitor.pk, transport=FakeTransport({}), resolver=lambda *_: PUBLIC)
        self.assertEqual(missing.exception.code, "sitemap_monitor_not_found")
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/sitemap-monitors/").status_code, 403)

        self.client.force_login(self.owner)
        loc = ORIGIN + "/historical"
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC):
            sitemap.check(self.owner, self.monitor.pk, transport=self.direct_responses([(loc, "2026-01-01")]))
            sitemap.check(self.owner, self.monitor.pk, transport=self.direct_responses([(loc, "2026-01-02")]))
        old_events = EnterpriseOwnerSitemapChangeEvent.objects.count()
        response = self.client.post(f"/enterprise/workbench/assistant/sitemap-monitors/{self.monitor.pk}/rebind/",
                                    {"site_origin": "https://new.example.com", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.site_origin, "https://new.example.com")
        self.assertEqual(self.monitor.baseline_fingerprint, "")
        self.assertEqual(self.monitor.entry_hashes, [])
        self.assertEqual(EnterpriseOwnerSitemapChangeEvent.objects.count(), old_events)
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC):
            next_baseline = sitemap.check(self.owner, self.monitor.pk,
                transport=FakeTransport({"https://new.example.com/robots.txt": (404, {}, b"", "https://new.example.com/robots.txt"),
                                         "https://new.example.com/sitemap.xml": (200, {}, xml_urlset([]),
                                                                                 "https://new.example.com/sitemap.xml")}))
        self.assertEqual(next_baseline["status"], "baseline_created")

    def test_product_review_projection_and_immutable_owner_disposition(self):
        product = ORIGIN + "/product/new"
        self.checked(self.direct_responses([(product, "2026-01-01")]))
        self.checked(self.direct_responses([(product, "2026-02-01"), (ORIGIN + "/product/added", "2026-02-01")]))
        event = EnterpriseOwnerSitemapChangeEvent.objects.get(owner=self.owner, monitor=self.monitor)
        self.checked(self.direct_responses([(product, "2026-02-01")]))
        page = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(page, f"来源修订 {event.revision}")
        self.assertContains(page, "按实际页面核对相关商品资料")
        self.assertContains(page, "检查被移除页面的商品链接")
        url = f"/enterprise/workbench/assistant/sitemap-events/{event.pk}/review/"
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(url, {"disposition": "reviewed"}).status_code, 403)
        self.assertEqual(self.client.post(url, {"disposition": "reviewed"}).status_code, 302)
        recorded = EnterpriseOwnerSitemapReview.objects.get(event=event)
        self.assertEqual(recorded.disposition, "reviewed")
        self.assertEqual(self.client.post(url, {"disposition": "reviewed"}).status_code, 302)
        self.assertEqual(EnterpriseOwnerSitemapReview.objects.filter(event=event).count(), 1)
        self.assertEqual(self.client.post(url, {"disposition": "dismissed"}).status_code, 409)
        self.assertEqual(EnterpriseOwnerSitemapReview.objects.filter(event=event).get().disposition, "reviewed")
        removed_event = EnterpriseOwnerSitemapChangeEvent.objects.exclude(pk=event.pk).get(
            owner=self.owner, monitor=self.monitor)
        removed_url = f"/enterprise/workbench/assistant/sitemap-events/{removed_event.pk}/review/"
        self.assertEqual(self.client.post(removed_url, {"disposition": "dismissed"}).status_code, 302)
        self.assertEqual(self.client.get("/enterprise/console/panes/operations/").status_code, 200)
        recorded_page = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(recorded_page, "此变更已记录复核")
        self.assertContains(recorded_page, "此变更已记录忽略")
        self.assertContains(recorded_page, f"来源修订 {event.revision}")
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {"disposition": "reviewed"}).status_code, 404)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.post(url, {"disposition": "reviewed"}).status_code, 403)

    def _changed_event(self):
        product = ORIGIN + "/private-fixture-page"
        self.checked(self.direct_responses([(product, "2026-01-01")]))
        result = self.checked(self.direct_responses([(product, "2026-02-01"),
                                                     (ORIGIN + "/new-fixture-page", "2026-02-01")]))
        return EnterpriseOwnerSitemapChangeEvent.objects.get(
            owner=self.owner, monitor=self.monitor, revision=result["revision"])

    def test_owner_acceptance_queues_manual_task_with_exact_event_and_owner_isolation(self):
        event = self._changed_event()
        accept_url = f"/enterprise/workbench/assistant/sitemap-events/{event.pk}/accept/"
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(accept_url).status_code, 403)
        csrf_client.get("/enterprise/console/panes/operations/")
        csrf = csrf_client.cookies["csrftoken"].value
        self.assertEqual(csrf_client.post(accept_url, {"csrfmiddlewaretoken": csrf,
                                                        "agent_id": "forged-native-actor"}).status_code, 400)
        accepted = csrf_client.post(accept_url, {"csrfmiddlewaretoken": csrf})
        self.assertEqual(accepted.status_code, 302)
        task = OwnerSitemapReviewTask.objects.get(event=event)
        self.assertEqual(task.event_id, event.pk)
        self.assertEqual(task.event.revision, event.revision)
        self.assertEqual(task.status, OwnerSitemapReviewTask.Status.PENDING)
        self.assertEqual(EnterpriseOwnerSitemapReview.objects.get(event=event).disposition, "reviewed")

        replay = self.client.post(accept_url)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(OwnerSitemapReviewTask.objects.filter(event=event).count(), 1)
        page = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(page, "负责人手动复核队列")
        self.assertContains(page, f"站点地图修订 {event.revision}")
        self.assertContains(page, "系统没有变更链接清单")
        self.assertContains(page, "此变更的建议已接受。手动复核待完成。")

        # The task uses only the frozen event revision and counts, not the monitor's mutable origin.
        sitemap.rebind(self.owner, self.monitor.pk, "https://new.example.com")
        rebound_page = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(rebound_page, "https://new.example.com")
        page_html = rebound_page.content.decode("utf-8")
        task_queue = page_html.split("负责人手动复核队列", 1)[1].split("最近站点地图变更摘要", 1)[0]
        self.assertNotIn(ORIGIN, task_queue)
        self.assertContains(rebound_page, f"站点地图修订 {event.revision}")

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(accept_url).status_code, 404)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/sitemap-monitors/").json(), {"monitors": []})
        other_page = self.client.get("/enterprise/console/panes/operations/")
        self.assertNotContains(other_page, task.pk)
        self.assertFalse(OwnerSitemapReviewTask.objects.filter(event__owner=self.other).exists())
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.post(accept_url).status_code, 403)

    def test_prior_legacy_review_or_dismissal_blocks_new_task_and_completion_replay_keeps_first_note(self):
        event = self._changed_event()
        review_url = f"/enterprise/workbench/assistant/sitemap-events/{event.pk}/review/"
        accept_url = f"/enterprise/workbench/assistant/sitemap-events/{event.pk}/accept/"
        self.assertEqual(self.client.post(review_url, {"disposition": "reviewed"}).status_code, 302)
        self.assertEqual(self.client.post(accept_url).status_code, 302)
        self.assertEqual(OwnerSitemapReviewTask.objects.filter(event=event).count(), 0)

        result = self.checked(self.direct_responses([(ORIGIN + "/removed-fixture-page", "2026-03-01")]))
        other_event = EnterpriseOwnerSitemapChangeEvent.objects.get(
            owner=self.owner, monitor=self.monitor, revision=result["revision"])
        self.assertEqual(self.client.post(
            f"/enterprise/workbench/assistant/sitemap-events/{other_event.pk}/review/",
            {"disposition": "dismissed"}).status_code, 302)
        self.assertEqual(self.client.post(
            f"/enterprise/workbench/assistant/sitemap-events/{other_event.pk}/accept/").status_code, 302)
        self.assertEqual(OwnerSitemapReviewTask.objects.filter(event=other_event).count(), 0)

        pending = self._changed_event()
        self.assertEqual(self.client.post(
            f"/enterprise/workbench/assistant/sitemap-events/{pending.pk}/accept/").status_code, 302)
        task = OwnerSitemapReviewTask.objects.get(event=pending)
        complete_url = f"/enterprise/workbench/assistant/sitemap-review-tasks/{task.pk}/complete/"
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(complete_url).status_code, 403)
        self.assertEqual(self.client.post(complete_url, {"completion_note": "x" * 501}).status_code, 400)
        task.refresh_from_db()
        self.assertEqual(task.status, OwnerSitemapReviewTask.Status.PENDING)
        self.assertEqual(self.client.post(complete_url, {"completion_note": "已核对，无需修改。"}).status_code, 302)
        task.refresh_from_db()
        first_completed_at = task.completed_at
        self.assertEqual(task.status, OwnerSitemapReviewTask.Status.COMPLETED)
        self.assertEqual(task.completion_note, "已核对，无需修改。")
        self.assertEqual(self.client.post(complete_url, {"completion_note": "stale replacement"}).status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.completion_note, "已核对，无需修改。")
        self.assertEqual(task.completed_at, first_completed_at)
        completed_page = self.client.get("/enterprise/console/panes/operations/")
        self.assertContains(completed_page, "最近已完成任务")
        self.assertContains(completed_page, "已核对，无需修改。")

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(complete_url).status_code, 404)

    def test_hourly_opt_in_is_owner_only_revision_bound_and_rebind_disables_it(self):
        route = f"/enterprise/workbench/assistant/sitemap-monitors/{self.monitor.pk}/automatic-checks/"
        self.assertContains(self.client.get("/enterprise/console/panes/operations/"), "每小时自动检查站点地图")
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(route, {"enabled": "yes", "revision": self.monitor.revision}).status_code, 403)
        self.assertEqual(self.client.post(route, {"enabled": "yes"}).status_code, 400)
        self.monitor.refresh_from_db()
        self.assertFalse(self.monitor.automatic_checks_enabled)
        enabled = self.client.post(route, {"enabled": "yes", "revision": str(self.monitor.revision)})
        self.assertEqual(enabled.status_code, 302)
        self.monitor.refresh_from_db()
        self.assertTrue(self.monitor.automatic_checks_enabled)
        enabled_revision = self.monitor.revision
        stale = self.client.post(route, {"enabled": "no", "revision": str(enabled_revision - 1)})
        self.assertIn("sitemap_settings_stale", stale.url)
        self.monitor.refresh_from_db()
        self.assertTrue(self.monitor.automatic_checks_enabled)

        def opt_out_during_read(*args, **kwargs):
            sitemap.set_automatic_checks(self.owner, self.monitor.pk, False, enabled_revision)
            return {"https://www.example.com/page": ""}, 1

        self.monitor.refresh_from_db()
        captured = self.monitor.revision
        with patch.object(sitemap, "_resolve_public", return_value=PUBLIC), \
                patch.object(sitemap, "_read_entries", side_effect=opt_out_during_read):
            with self.assertRaises(sitemap.SitemapFailure) as stale_result:
                sitemap.check(self.owner, self.monitor.pk, expected_revision=captured, require_automatic=True)
        self.assertEqual(stale_result.exception.code, "stale_observation")
        self.monitor.refresh_from_db()
        self.assertFalse(self.monitor.automatic_checks_enabled)
        self.assertFalse(self.monitor.baseline_fingerprint)
        with patch.object(sitemap, "_resolve_public") as resolver:
            with self.assertRaises(sitemap.SitemapFailure) as not_opted_in:
                sitemap.check(self.owner, self.monitor.pk, expected_revision=captured,
                              require_automatic=True)
        self.assertEqual(not_opted_in.exception.code, "stale_observation")
        resolver.assert_not_called()

        self.monitor.automatic_checks_enabled = True
        self.monitor.save(update_fields=["automatic_checks_enabled"])
        self.monitor.refresh_from_db()
        old_revision = self.monitor.revision
        sitemap.rebind(self.owner, self.monitor.pk, "https://new.example.com")
        self.monitor.refresh_from_db()
        self.assertFalse(self.monitor.automatic_checks_enabled)
        with patch.object(sitemap, "_resolve_public") as resolver:
            with self.assertRaises(sitemap.SitemapFailure) as rebound:
                sitemap.check(self.owner, self.monitor.pk, expected_revision=old_revision,
                              require_automatic=True)
        self.assertEqual(rebound.exception.code, "stale_observation")
        resolver.assert_not_called()

    def test_hourly_scheduler_checks_only_due_opted_in_eligible_owners_and_obeys_stop(self):
        from django.utils import timezone
        now = timezone.now()
        self.monitor.automatic_checks_enabled = True
        self.monitor.last_checked_at = now - timedelta(hours=2)
        self.monitor.save(update_fields=["automatic_checks_enabled", "last_checked_at"])
        not_due, _ = sitemap.register(self.other, ORIGIN)
        not_due.automatic_checks_enabled = True
        not_due.last_checked_at = now - timedelta(minutes=30)
        not_due.save(update_fields=["automatic_checks_enabled", "last_checked_at"])
        ineligible = EnterpriseOwnerSitemapMonitor.objects.create(
            owner=self.registrar, site_origin=ORIGIN, automatic_checks_enabled=True,
        )
        calls = []

        def checker(owner, monitor_id, **kwargs):
            calls.append((owner.pk, monitor_id, kwargs))

        result = run_due_checks(now=now, checker=checker)
        self.assertEqual(result, {"checked": 1, "failed": 0, "disabled": 1})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], self.owner.pk)
        self.assertEqual(calls[0][1], self.monitor.pk)
        self.assertEqual(calls[0][2], {"expected_revision": self.monitor.revision, "require_automatic": True})
        ineligible.refresh_from_db()
        self.assertFalse(ineligible.automatic_checks_enabled)

        stopped_calls = []
        result = run_due_checks(now=now, checker=lambda *args, **kwargs: stopped_calls.append(args),
                                is_stopping=lambda: True)
        self.assertEqual(result, {"checked": 0, "failed": 0, "disabled": 0})
        self.assertEqual(stopped_calls, [])

        stop_after_first = [False]
        ordered_calls = []
        def stop_after_one(owner, monitor_id, **kwargs):
            ordered_calls.append(monitor_id)
            stop_after_first[0] = True
        result = run_due_checks(now=now, checker=stop_after_one,
                                is_stopping=lambda: stop_after_first[0])
        self.assertEqual(result, {"checked": 1, "failed": 0, "disabled": 0})
        self.assertEqual(ordered_calls, [self.monitor.pk])
