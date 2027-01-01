import re
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook
from unittest.mock import patch

from enterprise_portal.models import (BusinessQuoteDraft, BusinessQuoteRevision, OwnerMarketTrial,
    OwnerMarketTrialOutcome, WorkbookCustomerCandidate)
from enterprise_portal.market_trials import _strict_pareto_winner
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import (OwnerSku, OwnerSkuCostEntry, OwnerTradeRun, OwnerTradeSnapshot,
    OwnerSkuPeriod, OwnerSkuPeriodEstimate, Product, ProductRevision, ProspectCompany, ProspectSearch,
    Customer, CustomerAlias, CustomerEvent, Task)
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.products.versions import snapshot_from_product
from .test_workbooks import initialize_test_store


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
        grants = Permission.objects.filter(content_type__app_label="workbench",
            codename__in=("add_customerevent", "add_customeralias", "change_customeralias"))
        cls.owner.user_permissions.add(*grants)
        cls.other.user_permissions.add(*grants)

    def setUp(self):
        super().setUp()
        self.scratch = TemporaryDirectory(prefix="market-trial-customer-event-")
        self.addCleanup(self.scratch.cleanup)
        data = Path(self.scratch.name).resolve()
        self.staged = override_settings(TRADELOOM_DATA_ROOT=data,
            TRADELOOM_INTAKE_ROOT=initialize_test_store(data), MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static")
        self.staged.enable()
        self.addCleanup(self.staged.disable)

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

    @staticmethod
    def _workbook_bytes(user, suffix=""):
        book = Workbook()
        sheet = book.active
        sheet.append([f"Synthetic customer {user.pk}{suffix}", "SYNTHETIC-REF"+suffix, 3.25, "USD", "private synthetic cell",
                      "Trial ribbon", "roll", 10])
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    @staticmethod
    def _post_with_csrf(client, url, fields):
        token = client.cookies.get("csrftoken")
        payload = {**fields, **({"csrfmiddlewaretoken": token.value} if token else {})}
        if any(hasattr(value, "read") for value in fields.values()):
            return client.post(url, payload)
        return client.post(url, urlencode(payload), content_type="application/x-www-form-urlencoded")

    def create_source_event(self, user, *, suffix="", customer=None, days_ago=0):
        client, _csrf = self.verified_client(user)
        existing = set(WorkbookCustomerCandidate.objects.values_list("candidate_id", flat=True))
        listing = reverse("enterprise-workbench-sources")
        self.assertEqual(client.get(listing).status_code, 200)
        response = self._post_with_csrf(client, listing, {"workbook": SimpleUploadedFile("synthetic-event.xlsx",
            self._workbook_bytes(user, suffix), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        self.assertEqual(response.status_code, 302)
        mapping_url = response.url + "?tab=fields&type=commercial_source"
        self.assertEqual(client.get(mapping_url).status_code, 200)
        coordinates = {"party_text": "1:A1", "document_reference": "1:B1", "unit_price": "1:C1",
            "currency": "1:D1", "notes": "1:E1", "item_description": "1:F1", "unit": "1:G1",
            "quantity": "1:H1"}
        mapped = {f"field_{field}": coordinates.get(field, "") for field in FIELD_SCHEMAS["commercial_source"]}
        saved = self._post_with_csrf(client, mapping_url, {"action": "save", "revision": "0", "commercial_role": "sales_or_pricing",
            "price_nature": "unknown", **mapped})
        self.assertEqual(saved.status_code, 302)
        candidate_ready = self._post_with_csrf(client, saved.url, {"action": "candidate", "revision": "1"})
        self.assertEqual(candidate_ready.status_code, 302)
        self.assertEqual(self._post_with_csrf(client, saved.url, {"action": "send_customer", "revision": "1",
            "confirm_customer": "yes"}).status_code, 302)
        candidate = WorkbookCustomerCandidate.objects.exclude(candidate_id__in=existing).order_by(
            "-created_at", "-candidate_id").first().candidate
        record_url = reverse("enterprise-workbench-customer-record-event", args=[candidate.pk])
        event_data = {"event_type": "inquiry", "occurred_on": (timezone.localdate()-timedelta(days=days_ago)).isoformat()}
        self.assertEqual(self._post_with_csrf(client, record_url, event_data).status_code, 302)
        alias = CustomerAlias.objects.get(source_candidate=candidate)
        customer = customer or Customer.objects.create(display_name=f"Synthetic owner {user.pk}")
        self.assertEqual(self._post_with_csrf(client, reverse("enterprise-workbench-customer-decide-alias", args=[candidate.pk]), {
            "alias_id": alias.pk, "decision": "confirm", "customer_id": customer.pk}).status_code, 302)
        self.assertEqual(self._post_with_csrf(client, record_url, event_data).status_code, 302)
        event = CustomerEvent.objects.get(source_candidate=candidate)
        return client, candidate, customer, event

    def create_trial(self, user=None, *, start=None, end=None):
        user = user or self.owner
        today = timezone.localdate()
        return OwnerMarketTrial.objects.create(owner=user,
            sku=self.sku if user == self.owner else self.other_sku, country="US", cohort="synthetic",
            window_start=start or today.replace(day=1), window_end=end or today,
            request_key=uuid4().hex, payload_digest=uuid4().hex.ljust(64, "0"),
            basis={"sku": {"code": self.sku.sku if user == self.owner else self.other_sku.sku}})

    def link_fields(self, trial, event, *, key=None, explanation="Event applies to the selected trial."):
        return {"action": "link_customer_event", "request_key": key or uuid4().hex,
                "event_id": event.pk, "explanation": explanation, "event_page": "1"}

    def test_market_trial_pareto_rule_keeps_ties_and_tradeoffs_unranked(self):
        base = [{"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 2},
                {"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 1}]
        self.assertEqual(_strict_pareto_winner(base), 0)
        self.assertIsNone(_strict_pareto_winner([
            {"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 2},
            {"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 2}]))
        self.assertIsNone(_strict_pareto_winner([
            {"gross_margin": "0.3", "moq": "100 pieces", "inquiry_buyers": 1},
            {"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 2}]))
        self.assertIsNone(_strict_pareto_winner([
            {"gross_margin": "0.2", "moq": "100 pieces", "inquiry_buyers": 0},
            {"gross_margin": "0.1", "moq": "100 pieces", "inquiry_buyers": 0}]))

    def create_trial_fields(self, *, sku_id=None, key=None):
        return {"owner_sku_action": "market_trial_create", "request_key": key or uuid4().hex,
                "sku_id": sku_id or self.sku.pk, "country": "us", "cohort": "ribbon-test",
                "window_start": "2026-12-01", "window_end": "2026-12-31"}

    @staticmethod
    def catalog_revision(sku, *, status="confirmed"):
        now = timezone.now()
        batch = Task.objects.create(title="合成商品批次", mode="csv", status="confirmed", created_at=now, updated_at=now)
        product = Product.objects.create(task=batch, position=1, sku=sku, name="合成审核商品",
            category="", material="", size="", color="", image_filename="", created_at=now, updated_at=now)
        return ProductRevision.objects.create(product=product, version=1, status=status,
            snapshot=snapshot_from_product(product))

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

    def test_optional_confirmed_moq_and_saved_margin_are_pinned_in_owner_trial_basis(self):
        second = OwnerSku.objects.create(owner=self.owner, sku="OWN-TRIAL-2", name="第二个本地 SKU")
        first_cost = OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="a" * 32,
            payload_digest="1" * 64, price=20, price_currency="USD", cost_cny=5,
            freight_cny=1, commission=0)
        second_cost = OwnerSkuCostEntry.objects.create(sku=second, request_key="b" * 32,
            payload_digest="2" * 64, price=10, price_currency="USD", cost_cny=7,
            freight_cny=1, commission=0)
        period = OwnerSkuPeriod.objects.create(owner=self.owner, market="US", month="2026-11")
        for sku, cost in ((self.sku, first_cost), (second, second_cost)):
            OwnerSkuPeriodEstimate.objects.create(period=period, sku=sku, cost_entry=cost,
                units=10, duty_rate="0.1", fx_rate="7")
        client, csrf = self.verified_client(self.owner)
        base = {**self.create_trial_fields(), "owner_moq_confirmed": "yes",
            "owner_moq_quantity": "100", "owner_moq_unit": "pieces", "margin_period_month": "2026-11"}
        first_response = self.post(client, csrf, base)
        self.assertEqual(first_response.status_code, 200, first_response.content[:400])
        second_response = self.post(client, csrf, {**base, "sku_id": second.pk,
            "request_key": uuid4().hex})
        self.assertEqual(second_response.status_code, 200, second_response.content[:400])
        no_inquiry = client.get(reverse("enterprise-workbench-products"))
        self.assertContains(no_inquiry, "当前资料不足以作出可比较的选品优先建议。")
        self.assertNotContains(no_inquiry, "同组指标存在持平或取舍")
        event_client, _candidate, _customer, event = self.create_source_event(self.owner)
        first_trial = OwnerMarketTrial.objects.get(owner=self.owner, sku=self.sku)
        route = reverse("enterprise-owner-market-trial-events", args=[first_trial.pk])
        linked = self._post_with_csrf(event_client, route, self.link_fields(first_trial, event))
        self.assertEqual(linked.status_code, 200, linked.content[:400])
        self.assertContains(linked, "已追加关联客户事件")
        first_trial.refresh_from_db()
        self.assertEqual(first_trial.basis["market_margin"]["status"], "available")
        self.assertEqual(first_trial.basis["market_margin"]["month"], "2026-11")
        self.assertEqual(first_trial.basis["market_margin"]["cost_entry_id"], first_cost.pk)
        self.assertEqual(first_trial.basis["owner_confirmed_moq"]["quantity"], "100")
        self.assertIsNone(first_trial.basis["reviewed_product"])
        second_trial = OwnerMarketTrial.objects.get(owner=self.owner, sku=second)
        self.assertIsNone(second_trial.basis["reviewed_product"])
        from enterprise_portal.market_trials import trial_rows
        decorated = trial_rows(self.owner)
        representative = next(row for row in decorated if row.market_trial_comparison)
        self.assertEqual(representative.market_trial_comparison[0]["sku"], "OWN-TRIAL-1")
        self.assertEqual(len(representative.market_trial_comparison), 2)
        self.assertGreater(Decimal(representative.market_trial_comparison[0]["gross_margin"]),
                           Decimal(representative.market_trial_comparison[1]["gross_margin"]))
        self.assertEqual([item["inquiry_buyers"] for item in representative.market_trial_comparison], [1, 0])
        self.assertIn("OWN-TRIAL-1 在同月毛利率和已关联核验询盘买家数比较中领先", representative.market_trial_recommendation)
        self.assertIn("当前老板 SKU 尚缺关联的已审核商品版本", representative.market_trial_recommendation)
        self.assertIn("优先试单待确认", representative.market_trial_recommendation)
        self.assertNotIn("可优先试单", representative.market_trial_recommendation)
        rendered = event_client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(rendered.status_code, 200)
        self.assertContains(rendered, "OWN-TRIAL-1")
        self.assertContains(rendered, "当前老板 SKU 尚缺关联的已审核商品版本")
        self.assertNotContains(rendered, "可优先试单")
        for peer in representative.market_trial_comparison:
            percentage = Decimal(peer["gross_margin"]) * 100
            self.assertContains(rendered, f"{percentage:.2f}%")

        revision = self.catalog_revision("SHARED-AUDITED-TRIAL")
        fields = {**base, "request_key": uuid4().hex, "reviewed_product_sku": "shared-audited-trial",
            "reviewed_product_version": "1"}
        created = self.post(client, csrf, fields)
        self.assertContains(created, "老板关联商品库 SKU SHARED-AUDITED-TRIAL")
        current_trial = OwnerMarketTrial.objects.get(owner=self.owner, request_key=fields["request_key"])
        saved_review = current_trial.basis["reviewed_product"]
        self.assertEqual(saved_review["revision_id"], revision.pk)
        linked = self._post_with_csrf(event_client,
            reverse("enterprise-owner-market-trial-events", args=[current_trial.pk]),
            self.link_fields(current_trial, event))
        self.assertContains(linked, "已追加关联客户事件")
        self.assertContains(event_client.get(reverse("enterprise-workbench-products")), "可优先试单")

        ProductRevision.objects.create(product=revision.product, version=2, status="draft",
            snapshot=snapshot_from_product(revision.product))
        stale = event_client.get(reverse("enterprise-workbench-products"))
        self.assertContains(stale, "领先项所关联的审核版本已失效")
        self.assertNotContains(stale, "可优先试单")
        self.assertEqual(self.post(client, csrf, fields).status_code, 200)
        current_trial.refresh_from_db()
        self.assertEqual(current_trial.basis["reviewed_product"], saved_review)
        stale_attempt = self.post(client, csrf, {**fields, "request_key": uuid4().hex})
        self.assertContains(stale_attempt, "请选择该商品当前已确认或批准的版本", status_code=400)

    def test_catalog_review_choice_rejects_ambiguity_drafts_and_foreign_private_skus(self):
        client, csrf = self.verified_client(self.owner)
        self.catalog_revision("AMBIGUOUS")
        self.catalog_revision("AMBIGUOUS")
        self.catalog_revision("UNREVIEWED", status="draft")
        self.catalog_revision("APPROVED", status="approved")
        cases = (
            ({"reviewed_product_sku": "APPROVED"}, "须同时填写"),
            ({"reviewed_product_sku": "AMBIGUOUS", "reviewed_product_version": "1"}, "对应唯一商品"),
            ({"reviewed_product_sku": "UNREVIEWED", "reviewed_product_version": "1"}, "当前已确认或批准"),
            ({"reviewed_product_sku": "APPROVED", "reviewed_product_version": "1",
              "sku_id": self.other_sku.pk}, "找不到当前账号拥有的 SKU"),
        )
        for inputs, expected in cases:
            response = self.post(client, csrf, {**self.create_trial_fields(), **inputs})
            self.assertContains(response, expected, status_code=400)
        self.assertFalse(OwnerMarketTrial.objects.exists())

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

    def test_same_owner_event_route_revalidates_source_saves_safe_append_only_link_and_retries(self):
        client, candidate, _customer, event = self.create_source_event(self.owner)
        trial = self.create_trial()
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        page = client.get(route)
        self.assertEqual(page.status_code, 200, page.content[:500])
        self.assertContains(page, f"{event.get_event_type_display()}")
        self.assertContains(page, event.occurred_on.isoformat())
        for private_value in ("SYNTHETIC-REF", "private synthetic cell", "Trial ribbon"):
            self.assertNotContains(page, private_value)
        self.assertContains(client.get(route + "?page=2"), "更新的事件")
        key = uuid4().hex
        fields = self.link_fields(trial, event, key=key)
        response = self._post_with_csrf(client, route, fields)
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertContains(response, "不证明试验导致询盘或订单")
        outcome = OwnerMarketTrialOutcome.objects.get(owner=self.owner)
        self.assertEqual(outcome.customer_event_id, event.pk)
        self.assertEqual(outcome.stage, "inquiry")
        self.assertEqual(outcome.occurred_on, event.occurred_on)
        self.assertEqual(outcome.provenance, "customer_event_link")
        self.assertEqual(outcome.source_reference["schema"], "owner-market-trial-customer-event.v1")
        self.assertEqual(outcome.source_reference["event_id"], event.pk)
        self.assertTrue(outcome.source_reference["source_sha256"])
        self.assertTrue(outcome.source_reference["row_refs"])
        workbook_id = WorkbookCustomerCandidate.objects.get(candidate_id=candidate.pk).source.mapping.workbook_id
        self.assertEqual(outcome.source_reference["workbook_id"], str(workbook_id))
        serialized = str(outcome.source_reference)
        for private_value in ("SYNTHETIC-REF", "private synthetic cell", "Trial ribbon"):
            self.assertNotIn(private_value, serialized)
        self.assertEqual(self._post_with_csrf(client, route, fields).status_code, 200)
        self.assertEqual(self._post_with_csrf(client, route,
            self.link_fields(trial, event, key=uuid4().hex)).status_code, 200)
        self.assertEqual(OwnerMarketTrialOutcome.objects.filter(owner=self.owner).count(), 1)
        self.assertEqual(self._post_with_csrf(client, route,
            self.link_fields(trial, event, key=key, explanation="changed")).status_code, 400)
        self.assertEqual(self._post_with_csrf(client, route,
            self.link_fields(trial, event, explanation="different reason")).status_code, 400)
        self.assertEqual(OwnerMarketTrialOutcome.objects.filter(owner=self.owner).count(), 1)
        OwnerMarketTrialOutcome.objects.create(owner=self.owner, trial=trial, stage="sampled",
            occurred_on=event.occurred_on, source_note="legacy manual note", request_key=uuid4().hex,
            payload_digest="c" * 64)
        from enterprise_portal.policy import capability_policy as real_capability_policy
        def partial_capability(user):
            values = real_capability_policy(user)
            values["customer_insights"] = False
            return values
        with patch("enterprise_portal.business.capability_policy", side_effect=partial_capability):
            products = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(products.status_code, 200)
        self.assertContains(products, "legacy manual note")
        self.assertNotContains(products, event.customer.display_name)
        self.assertNotContains(products, "关联已有核验客户事件")

    def test_foreign_kind_and_out_of_window_events_are_rejected_by_actual_route(self):
        client, _candidate, _customer, event = self.create_source_event(self.owner)
        trial = self.create_trial()
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        # An event owned by another account is never present in the current owner's selector or POST scope.
        _other_client, _other_candidate, _other_customer, foreign_event = self.create_source_event(self.other)
        page = client.get(route)
        self.assertNotContains(page, "Synthetic owner " + str(self.other.pk))
        self.assertEqual(self._post_with_csrf(client, route, self.link_fields(trial, foreign_event)).status_code, 400)

        quotation = CustomerEvent.objects.create(customer=event.customer, alias=event.alias,
            source_candidate=event.source_candidate, event_type=CustomerEvent.Kind.QUOTATION,
            occurred_on=event.occurred_on, payload=event.payload, source_refs=event.source_refs,
            dedupe_key=uuid4().hex)
        self.assertEqual(self._post_with_csrf(client, route,
            self.link_fields(trial, quotation)).status_code, 400)
        yesterday = timezone.localdate() - timedelta(days=1)
        past_trial = self.create_trial(start=yesterday - timedelta(days=1), end=yesterday)
        past_route = reverse("enterprise-owner-market-trial-events", args=[past_trial.pk])
        self.assertEqual(self._post_with_csrf(client, past_route,
            self.link_fields(past_trial, event)).status_code, 400)
        self.assertFalse(OwnerMarketTrialOutcome.objects.filter(customer_event__isnull=False).exists())

    def test_explicit_conflicting_source_sku_or_country_is_rejected(self):
        client, candidate, _customer, event = self.create_source_event(self.owner)
        trial = self.create_trial()
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        import types
        handoff = WorkbookCustomerCandidate.objects.select_related("source__mapping__workbook").get(candidate_id=candidate.pk)
        original = (event, candidate, handoff.source.mapping.workbook, handoff.source.mapping,
                    candidate.mapping_revision.snapshot, [])
        for field, value in (("sku_code", "OTHER-SKU"), ("country", "CA")):
            with self.subTest(field=field):
                payload = dict(candidate.typed_payload)
                payload["fields"] = dict(payload["fields"])
                payload["fields"][field] = [{"state": "present", "type": "text", "value": value}]
                explicit_candidate = types.SimpleNamespace(pk=candidate.pk, source_sha256=candidate.source_sha256,
                                                           typed_payload=payload)
                helper_result = (event, explicit_candidate, original[2], original[3], original[4], original[5])
                with patch("enterprise_portal.market_trials.owned_customer_event_source", return_value=helper_result):
                    response = self._post_with_csrf(client, route,
                        self.link_fields(trial, event, explanation="explicit scope must match"))
                self.assertEqual(response.status_code, 400)
        self.assertFalse(OwnerMarketTrialOutcome.objects.exists())

    def test_trial_counts_unique_buyers_with_later_orders_only(self):
        from enterprise_portal.market_trials import trial_rows, _buyer_conversion
        client, candidate, customer, inquiry = self.create_source_event(self.owner, days_ago=3)
        _, _, _, second = self.create_source_event(self.owner, suffix="-2", customer=customer, days_ago=2)
        today = timezone.localdate()
        trial = self.create_trial(start=today-timedelta(days=4))
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        def order(source, days):
            return CustomerEvent.objects.create(customer=customer, alias=source.alias,
                source_candidate=source.source_candidate, event_type=CustomerEvent.Kind.ORDER,
                occurred_on=today-timedelta(days=days), payload=source.source_candidate.typed_payload,
                source_refs=source.source_refs, dedupe_key=uuid4().hex)
        def link(event):
            self.assertEqual(self._post_with_csrf(client, route, self.link_fields(trial, event)).status_code, 200)
        def metric():
            return trial_rows(self.owner)[0].buyer_conversion
        link(order(inquiry, 3))
        self.assertIsNone(metric()["percent"])
        self.assertEqual(metric()["unmatched"], 1)
        link(inquiry)
        self.assertEqual(metric()["same_day"], 1)
        link(second)
        link(order(second, 0))
        self.assertEqual(metric(), {"buyers": 1, "later": 1, "same_day": 0, "unmatched": 0, "percent": 100})
        self.assertContains(client.get(reverse("enterprise-workbench-products")), "后续下单 1 家")
        self.assertFalse(hasattr(trial_rows(self.owner, include_customer_events=False)[0], "buyer_conversion"))
        check = _buyer_conversion({"a": today, "b": today-timedelta(days=1)},
                                  {"a": today-timedelta(days=2), "b": today, "c": today})
        self.assertEqual((check["percent"], check["unmatched"]), (50, 2))

    def test_reassigned_alias_keeps_trial_history_without_a_current_verified_label(self):
        from enterprise_portal.market_trials import trial_rows

        client, _, original, event = self.create_source_event(self.owner)
        target = Customer.objects.create(display_name="Other synthetic buyer")
        trial = self.create_trial()
        products = reverse("enterprise-workbench-products")
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        data = self.link_fields(trial, event, explanation="Synthetic original trial note")
        self.assertEqual(self._post_with_csrf(client, route, data).status_code, 200)
        initial = trial.outcomes.get()
        self.assertContains(client.get(products), f"关联已核验的 {original.display_name}")
        self.assertEqual(trial_rows(self.owner)[0].buyer_conversion["buyers"], 1)

        detail = reverse("enterprise-workbench-customer-detail", args=[original.pk])
        profile = client.get(detail, {"tab": "profile"})
        self.assertContains(profile, 'value="reassign_alias"')
        self.assertContains(profile, f'value="{target.pk}"')
        moved = self._post_with_csrf(client, detail, {
            "operation": "reassign_alias", "alias_id": event.alias_id,
            "expected_customer_id": original.pk, "expected_version": event.alias.updated_at.isoformat(),
            "target_customer_id": target.pk, "confirm": "yes",
        })
        self.assertEqual(moved.status_code, 302)
        event.refresh_from_db()
        self.assertEqual((event.customer_id, event.alias.customer_id), (original.pk, target.pk))
        self.assertEqual(self._post_with_csrf(client, route, data).status_code, 400)
        self.assertEqual(trial_rows(self.owner)[0].buyer_conversion["buyers"], 0)
        saved = trial.outcomes.get()
        self.assertEqual((saved.pk, saved.source_reference), (initial.pk, initial.source_reference))
        page = client.get(products)
        self.assertContains(page, "已核对询盘 0 家")
        self.assertContains(page, "Synthetic original trial note")
        self.assertFalse(f"关联已核验的 {original.display_name}" in page.content.decode(),
                         "History still labels the reassigned event as verified despite zero eligible buyers.")
        self.assertNotContains(page, f"关联已核验的 {target.display_name}")
        self.assertContains(page, "历史关联待复核，未计入询盘转化统计")
        self.assertNotContains(page, "private synthetic cell")

    def test_order_event_is_linked_as_order_with_server_event_date(self):
        client, candidate, customer, inquiry = self.create_source_event(self.owner)
        order = CustomerEvent.objects.create(customer=customer, alias=inquiry.alias,
            source_candidate=candidate, event_type=CustomerEvent.Kind.ORDER,
            occurred_on=inquiry.occurred_on, payload=candidate.typed_payload,
            source_refs=inquiry.source_refs, dedupe_key=uuid4().hex)
        trial = self.create_trial()
        route = reverse("enterprise-owner-market-trial-events", args=[trial.pk])
        response = self._post_with_csrf(client, route, self.link_fields(trial, order))
        self.assertEqual(response.status_code, 200, response.content[:500])
        saved = OwnerMarketTrialOutcome.objects.get(owner=self.owner)
        self.assertEqual(saved.customer_event_id, order.pk)
        self.assertEqual(saved.stage, "ordered")
        self.assertEqual(saved.occurred_on, order.occurred_on)
