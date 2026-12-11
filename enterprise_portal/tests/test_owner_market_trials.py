import re
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.test import Client
from django.urls import reverse

from enterprise_portal.models import (BusinessQuoteDraft, BusinessQuoteRevision, OwnerMarketTrial,
    OwnerMarketTrialOutcome)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import (OwnerSku, OwnerSkuCostEntry, OwnerTradeRun, OwnerTradeSnapshot,
    ProspectCompany, ProspectSearch)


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

    def test_creation_pins_owner_cost_and_exact_saved_trade_context_then_retry_returns_same_basis(self):
        cost = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key=uuid4().hex,
            payload_digest="c" * 64, hs_code="58063200", cost_cny="12.500000", source="manual")
        run = OwnerTradeRun.objects.create(owner=self.owner, markets=["US"], sku_ids=[self.sku.pk],
            hs6_list=["580632"], years=[2025], cursor=1, status="complete")
        snapshot = OwnerTradeSnapshot.objects.create(owner=self.owner, run=run, hs6="580632",
            reporter_code=842, reporter_name="美国", partner_code=0, partner_name="世界", flow="M",
            period=2025, primary_value="12345.67", source="UN Comtrade")
        client, csrf = self.verified_client(self.owner)
        fields = self.create_trial_fields()
        fields["window_start"] = "2026-10-01"
        fields["window_end"] = "2026-10-31"
        self.assertEqual(self.post(client, csrf, fields).status_code, 200)
        trial = OwnerMarketTrial.objects.get(owner=self.owner)
        basis = trial.basis
        self.assertEqual(basis["cost"]["id"], cost.pk)
        self.assertEqual(basis["cost"]["cost_cny"], "12.500000")
        self.assertEqual(basis["trade"]["status"], "available")
        self.assertEqual(basis["trade"]["hs6"], "580632")
        self.assertEqual(basis["trade"]["records"][0]["snapshot_id"], snapshot.pk)
        self.assertTrue(basis["trade"]["context_only"])
        self.assertIsNone(basis["reviewed_product"])

        OwnerSkuCostEntry.objects.create(sku=self.sku, request_key=uuid4().hex,
            payload_digest="d" * 64, hs_code="58063200", cost_cny="99.000000", source="manual")
        self.assertEqual(self.post(client, csrf, fields).status_code, 200)
        trial.refresh_from_db()
        self.assertEqual(trial.basis, basis)

    def test_same_owner_market_quote_is_deduplicated_across_revisions_and_legacy_is_unknown(self):
        client, csrf = self.verified_client(self.owner)
        fields = self.create_trial_fields()
        fields["window_start"] = "2026-10-01"
        fields["window_end"] = "2026-10-31"
        self.assertEqual(self.post(client, csrf, fields).status_code, 200)
        trial = OwnerMarketTrial.objects.get(owner=self.owner)
        search = ProspectSearch.objects.create(owner_key=str(self.owner.pk), criteria="a" * 64,
            mode="test", product="测试商品", market="US")
        candidate = ProspectCompany.objects.create(search=search, identity="b" * 64,
            name="示例潜在客户", evidence=[{"url": "https://example.test/product"}])
        origin = {"type": "owner_market_trial_selected_prospect.v1", "owner_id": str(self.owner.pk),
            "trial_id": trial.pk, "sku_id": self.sku.pk, "sku_code": self.sku.sku,
            "country": trial.country, "window_start": trial.window_start.isoformat(),
            "window_end": trial.window_end.isoformat(), "search_id": search.pk,
            "search_criteria": search.criteria, "search_mode": search.mode, "search_product": search.product,
            "search_market": search.market, "candidate_id": candidate.pk, "candidate_label": candidate.name,
            "candidate_evidence_present": True}
        draft = BusinessQuoteDraft.objects.create(owner=self.owner, create_request_key=uuid4().hex,
            create_payload_digest="e" * 64, latest_revision=2)
        BusinessQuoteDraft.objects.filter(pk=draft.pk).update(created_at="2026-10-15T12:00:00Z")
        for number in (1, 2):
            BusinessQuoteRevision.objects.create(draft=draft, owner=self.owner, revision=number,
                request_key=uuid4().hex, payload_digest=str(number) * 64,
                snapshot={"customer_label": "手工客户称呼", "quote_date": "2026-12-03",
                          "valid_until": "2026-12-20", "origin": origin})
        foreign_draft = BusinessQuoteDraft.objects.create(owner=self.other, create_request_key=uuid4().hex,
            create_payload_digest="a" * 64, latest_revision=1)
        BusinessQuoteRevision.objects.create(draft=foreign_draft, owner=self.other, revision=1,
            request_key=uuid4().hex, payload_digest="b" * 64,
            snapshot={"customer_label": "跨账号报价不应显示", "origin": origin})
        legacy = OwnerMarketTrial.objects.create(owner=self.owner, sku=self.sku, country="US", cohort="legacy",
            window_start="2026-11-01", window_end="2026-11-30", request_key=uuid4().hex,
            payload_digest="f" * 64)
        response = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "报价已准备")
        self.assertContains(response, "未证明已发送或成交")
        self.assertContains(response, "第 2 版")
        self.assertContains(response, f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&amp;revision=2")
        self.assertEqual(response.content.count("报价已准备".encode()), 1)
        self.assertNotContains(response, "跨账号报价不应显示")
        self.assertNotContains(response, "初次创建日期在试验窗口外")
        self.assertContains(response, "历史记录没有保存创建时依据")
        self.assertTrue(OwnerMarketTrial.objects.get(pk=legacy.pk).basis is None)
