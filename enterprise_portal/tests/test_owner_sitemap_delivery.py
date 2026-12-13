import json
from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    EnterpriseOwnerSitemapChangeEvent,
    EnterpriseOwnerSitemapMonitor,
    OwnerSitemapDelivery,
    OwnerSitemapReviewTask,
)
from enterprise_portal.owner_sitemap_monitor import complete_review_task
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class OwnerSitemapDeliveryTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner_group, _ = Group.objects.get_or_create(name="企业老板")
        permissions = Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        )
        self.owner_group.permissions.add(*permissions)
        self.owner = self.make_owner("delivery-owner")
        self.client_a = self.verified_client(self.owner)
        self.client_b = self.verified_client(self.owner)
        monitor = EnterpriseOwnerSitemapMonitor.objects.create(
            owner=self.owner, site_origin="https://example.test", revision=9,
        )
        event = EnterpriseOwnerSitemapChangeEvent.objects.create(
            monitor=monitor, owner=self.owner, revision=8,
            previous_fingerprint="a" * 64, current_fingerprint="b" * 64,
            summary={"added": 2, "removed": 1, "modified": 3, "total": 12,
                     "sitemaps": 2, "captured_url": "https://private.example.test/path"},
        )
        self.task = OwnerSitemapReviewTask.objects.create(event=event)
        self.inbox_url = reverse("enterprise-owner-sitemap-deliveries")
        self.claim_url = reverse("enterprise-owner-sitemap-delivery-claim", args=[self.task.pk])
        self.receipt_url = reverse("enterprise-owner-sitemap-delivery-receipt", args=[self.task.pk])

    def make_owner(self, name):
        user = User.objects.create_user(username=name, email=f"{name}@example.test", password="test-password")
        user.groups.add(self.owner_group)
        return user

    def verified_client(self, user, **kwargs):
        client = EmailVerifiedClient(**kwargs)
        client.force_login(user)
        return client

    @staticmethod
    def post_json(client, url, body, *, token=None):
        headers = {"content_type": "application/json"}
        if token:
            headers["HTTP_X_CSRFTOKEN"] = token
        return client.post(url, json.dumps(body), **headers)

    def test_inbox_is_bounded_owner_only_safe_and_has_ready_readback(self):
        response = self.client_a.get(self.inbox_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(set(response.json()), {"items", "csrf_token"})
        item, = response.json()["items"]
        self.assertEqual(item["delivery_status"], "ready")
        self.assertEqual(item["event_revision"], 8)
        self.assertEqual(item["counts"], {"added": 2, "removed": 1, "modified": 3, "total": 12, "sitemaps": 2})
        self.assertNotIn("private.example.test", response.content.decode())
        self.assertEqual(self.client_a.get(self.inbox_url + "?owner=other").status_code, 403)
        self.assertEqual(self.client_a.post(self.inbox_url).status_code, 405)

    def test_inbox_prioritizes_ready_and_not_sent_ahead_of_older_ambiguous_tasks(self):
        now = timezone.now()
        for index in range(20):
            event = EnterpriseOwnerSitemapChangeEvent.objects.create(
                monitor=self.task.event.monitor, owner=self.owner, revision=100 + index,
                previous_fingerprint=f"{index:064x}", current_fingerprint=f"{index + 1:064x}",
                summary={"added": 1, "removed": 0, "modified": 0, "total": 1, "sitemaps": 1},
            )
            older = OwnerSitemapReviewTask.objects.create(event=event)
            OwnerSitemapReviewTask.objects.filter(pk=older.pk).update(
                accepted_at=now - timedelta(days=2, seconds=20 - index),
            )
            OwnerSitemapDelivery.objects.create(
                task=older, status=OwnerSitemapDelivery.Status.UNCONFIRMED,
                attempt_id=f"{index + 1:032x}", session_salt=f"{index + 1:032x}",
                session_digest=f"{index + 1:064x}", claimed_at=now,
            )

        ready_event = EnterpriseOwnerSitemapChangeEvent.objects.create(
            monitor=self.task.event.monitor, owner=self.owner, revision=200,
            previous_fingerprint="c" * 64, current_fingerprint="d" * 64,
            summary={"added": 1, "removed": 0, "modified": 0, "total": 1, "sitemaps": 1},
        )
        not_sent = OwnerSitemapReviewTask.objects.create(event=ready_event)
        OwnerSitemapDelivery.objects.create(
            task=not_sent, status=OwnerSitemapDelivery.Status.NOT_SENT,
            attempt_id="e" * 32, session_salt="f" * 32, session_digest="a" * 64, claimed_at=now,
        )
        OwnerSitemapReviewTask.objects.filter(pk=not_sent.pk).update(accepted_at=now - timedelta(days=1))
        OwnerSitemapReviewTask.objects.filter(pk=self.task.pk).update(accepted_at=now + timedelta(days=1))

        items = self.client_a.get(self.inbox_url).json()["items"]
        self.assertEqual(len(items), 20)
        self.assertEqual([item["task_id"] for item in items[:2]], [not_sent.pk, self.task.pk])
        self.assertEqual([item["delivery_status"] for item in items[:2]], ["not_sent", "ready"])

    def test_claim_is_single_attempt_and_exact_product_task_only(self):
        self.assertEqual(self.post_json(self.client_a, self.claim_url, {"agent_id": "caller"}).status_code, 400)
        response = self.post_json(self.client_a, self.claim_url, {})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["delivery_status"], "sending")
        self.assertEqual(payload["task_id"], self.task.pk)
        self.assertEqual(len(payload["attempt_id"]), 32)
        self.assertNotIn("private.example.test", response.content.decode())
        row = OwnerSitemapDelivery.objects.get(task=self.task)
        self.assertNotEqual(row.session_digest, self.client_a.session.session_key)
        self.assertEqual(self.post_json(self.client_a, self.claim_url, {}).status_code, 409)
        self.assertEqual(self.client_b.get(self.inbox_url).json()["items"][0]["delivery_status"], "sending")

    def test_receipt_is_attempt_and_session_bound_with_idempotent_matching_replay(self):
        claim = self.post_json(self.client_a, self.claim_url, {}).json()
        queued = {"attempt_id": claim["attempt_id"], "status": "queued"}
        self.assertEqual(self.post_json(self.client_b, self.receipt_url, queued).status_code, 404)
        accepted = self.post_json(self.client_a, self.receipt_url, queued)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()["delivery_status"], "queued")
        self.assertEqual(self.post_json(self.client_a, self.receipt_url, queued).status_code, 200)
        conflict = self.post_json(self.client_a, self.receipt_url,
                                  {"attempt_id": claim["attempt_id"], "status": "unconfirmed"})
        self.assertEqual(conflict.status_code, 409)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OwnerSitemapReviewTask.Status.PENDING)

    def test_not_sent_releases_only_matching_attempt_and_old_attempt_cannot_mutate_again(self):
        first = self.post_json(self.client_a, self.claim_url, {}).json()["attempt_id"]
        body = {"attempt_id": first, "status": "not_sent"}
        self.assertEqual(self.post_json(self.client_a, self.receipt_url, body).status_code, 200)
        self.assertEqual(OwnerSitemapDelivery.objects.get(task=self.task).status, OwnerSitemapDelivery.Status.NOT_SENT)
        second = self.post_json(self.client_a, self.claim_url, {}).json()["attempt_id"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.post_json(self.client_a, self.receipt_url, body).status_code, 404)
        self.assertEqual(OwnerSitemapDelivery.objects.get(task=self.task).status, OwnerSitemapDelivery.Status.SENDING)

    def test_foreign_task_registrar_and_missing_csrf_are_denied(self):
        other = self.make_owner("another-delivery-owner")
        foreign = self.verified_client(other)
        self.assertEqual(self.post_json(foreign, self.claim_url, {}).status_code, 404)
        registrar, _ = Group.objects.get_or_create(name="工厂登记员")
        self.owner.groups.add(registrar)
        self.assertEqual(self.post_json(self.client_a, self.claim_url, {}).status_code, 403)
        self.owner.groups.remove(registrar)
        checked = EmailVerifiedClient(enforce_csrf_checks=True)
        checked.force_login(self.owner)
        self.assertEqual(self.post_json(checked, self.claim_url, {}).status_code, 403)
        page = checked.get(self.inbox_url)
        token = page.json()["csrf_token"]
        self.assertEqual(self.post_json(checked, self.claim_url, {}, token=token).status_code, 200)

    def test_completed_task_cannot_be_claimed_but_claimed_receipt_does_not_complete_it(self):
        claim = self.post_json(self.client_a, self.claim_url, {}).json()
        complete_review_task(self.owner, self.task.pk, "人工仍单独完成")
        response = self.post_json(self.client_a, self.receipt_url,
                                  {"attempt_id": claim["attempt_id"], "status": "queued"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post_json(self.client_a, self.claim_url, {}).status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OwnerSitemapReviewTask.Status.COMPLETED)
