import re
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.test import Client
from django.urls import reverse

from enterprise_portal.models import OwnerMarketTrial, OwnerMarketTrialOutcome
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku


class OwnerMarketTrialTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="trial-owner", email="trial-owner@example.test")
        cls.other = User.objects.create_user(username="trial-other", email="trial-other@example.test")
        cls.registrar = User.objects.create_user(username="trial-registrar", email="trial-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="OWN-TRIAL-1", name="本地试验 SKU")
        cls.other_sku = OwnerSku.objects.create(owner=cls.other, sku="OTHER-TRIAL-1")

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200)
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)
        self.assertIsNotNone(csrf)
        return client, csrf.group(1).decode("ascii")

    def post(self, client, csrf, fields):
        payload = dict(fields, csrfmiddlewaretoken=csrf)
        return client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                           content_type="application/x-www-form-urlencoded")

    def create_trial_fields(self, *, sku_id=None, key=None):
        return {"owner_sku_action": "market_trial_create", "request_key": key or uuid4().hex,
                "sku_id": sku_id or self.sku.pk, "country": "us", "cohort": "ribbon-test",
                "window_start": "2026-12-01", "window_end": "2026-12-31"}

    def test_owner_trial_outcome_persists_reads_back_and_retries_idempotently(self):
        client, csrf = self.verified_client(self.owner)
        fields = self.create_trial_fields()
        response = self.post(client, csrf, fields)
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertContains(response, "市场试验已保存")
        trial = OwnerMarketTrial.objects.get(owner=self.owner)
        self.assertEqual(trial.sku_id, self.sku.pk)
        self.assertEqual(trial.country, "US")
        self.assertEqual(trial.window_end.isoformat(), "2026-12-31")

        response = self.post(client, csrf, fields)
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertEqual(OwnerMarketTrial.objects.filter(owner=self.owner).count(), 1)

        outcome_key = uuid4().hex
        outcome = self.post(client, csrf, {"owner_sku_action": "market_trial_outcome", "trial_id": trial.pk,
            "request_key": outcome_key, "stage": "inquiry", "occurred_on": "2026-12-03",
            "source_note": "老板填写的线下展会记录"})
        self.assertEqual(outcome.status_code, 200, outcome.content[:400])
        self.assertContains(outcome, "老板填写的试验进展")
        self.assertContains(outcome, "未关联核验客户事件")
        saved = OwnerMarketTrialOutcome.objects.get(owner=self.owner)
        self.assertEqual(saved.trial_id, trial.pk)
        self.assertEqual(saved.provenance, "owner_entered")
        self.assertEqual(saved.source_note, "老板填写的线下展会记录")
        self.assertEqual(self.post(client, csrf, {"owner_sku_action": "market_trial_outcome", "trial_id": trial.pk,
            "request_key": outcome_key, "stage": "inquiry", "occurred_on": "2026-12-03",
            "source_note": "老板填写的线下展会记录"}).status_code, 200)
        self.assertEqual(OwnerMarketTrialOutcome.objects.filter(owner=self.owner).count(), 1)

    def test_other_owner_sku_trial_and_out_of_window_outcome_are_rejected(self):
        client, csrf = self.verified_client(self.owner)
        response = self.post(client, csrf, self.create_trial_fields(sku_id=self.other_sku.pk))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(OwnerMarketTrial.objects.exists())

        trial = OwnerMarketTrial.objects.create(owner=self.owner, sku=self.sku, country="US", cohort="",
            window_start="2026-12-01", window_end="2026-12-31", request_key=uuid4().hex,
            payload_digest="a" * 64)
        response = self.post(client, csrf, {"owner_sku_action": "market_trial_outcome", "trial_id": trial.pk,
            "request_key": uuid4().hex, "stage": "ordered", "occurred_on": "2027-01-01",
            "source_note": "越界日期记录"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(OwnerMarketTrialOutcome.objects.exists())

        foreign_trial = OwnerMarketTrial.objects.create(owner=self.other, sku=self.other_sku, country="US", cohort="",
            window_start="2026-12-01", window_end="2026-12-31", request_key=uuid4().hex,
            payload_digest="b" * 64)
        response = self.post(client, csrf, {"owner_sku_action": "market_trial_outcome", "trial_id": foreign_trial.pk,
            "request_key": uuid4().hex, "stage": "inquiry", "occurred_on": "2026-12-03",
            "source_note": "跨所有者尝试"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(OwnerMarketTrialOutcome.objects.count(), 0)

        response = self.post(client, csrf, {"owner_sku_action": "market_trial_outcome", "trial_id": "0" * 32,
            "request_key": uuid4().hex, "stage": "inquiry", "occurred_on": "2026-12-03",
            "source_note": "不存在的试验"})
        self.assertEqual(response.status_code, 400)
        other_client, _ = self.verified_client(self.other)
        other_page = other_client.get(reverse("enterprise-workbench-products"))
        self.assertNotContains(other_page, trial.pk)

    def test_registrar_and_anonymous_cannot_read_or_write_owner_trials(self):
        route = reverse("enterprise-workbench-products")
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.post(route, {"owner_sku_action": "market_trial_create"}).status_code, 403)
        self.assertEqual(Client().post(route, {"owner_sku_action": "market_trial_create"}).status_code, 403)
        self.assertFalse(OwnerMarketTrial.objects.exists())
