from datetime import timedelta
from decimal import Decimal
import re
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.core import signing
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, BusinessQuoteRevision, OwnerMarketTrial, QuoteWorkingCopy
from enterprise_portal.owner_quotes import OwnerQuoteError, create_quote, normalize_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, ProspectCompany, ProspectSearch


class OwnerQuoteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
                                           codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="quote-owner", email="quote-owner@example.test")
        cls.other_owner = User.objects.create_user(username="quote-other", email="quote-other@example.test")
        cls.registrar = User.objects.create_user(username="quote-registrar", email="quote-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="QUOTE-OWN-1", name="Owner ribbon")
        cls.other_sku = OwnerSku.objects.create(owner=cls.other_owner, sku="QUOTE-OTHER-1", name="Other ribbon")

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(reverse("enterprise-owner-quote-drafts"))
        if user == self.registrar:
            self.assertEqual(page.status_code, 403)
            return client, ""
        self.assertEqual(page.status_code, 200, page.content[:500])
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode("ascii")
        self.assertIn("csrftoken", client.cookies)
        return client, token

    def payload(self, **changes):
        today = timezone.localdate()
        quote_end = today + timedelta(days=7)
        result = {
            "customer_label": "试制客户 A", "item_label": "38mm 涤纶带", "quote_unit": "卷",
            "quote_currency": "CNY", "quote_date": today.isoformat(), "valid_until": quote_end.isoformat(),
            "basis_evidence": "老板手工录入的测试成本凭据 REF-001", "basis_date": today.isoformat(),
            "basis_valid_until": quote_end.isoformat(), "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "10", "cost_1": "2.50", "margin_1": "20",
            "quantity_2": "100", "cost_2": "2.20", "margin_2": "25",
            "quantity_3": "", "cost_3": "", "margin_3": "",
            "quantity_4": "", "cost_4": "", "margin_4": "",
            "quantity_5": "", "cost_5": "", "margin_5": "",
        }
        result.update(changes)
        return result

    @staticmethod
    def post(client, fields):
        return client.post(reverse("enterprise-owner-quote-drafts"), urlencode(fields),
                           content_type="application/x-www-form-urlencoded")

    def test_incomplete_quote_recovery_across_login_and_successful_submission(self):
        client, csrf = self.verified_client(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        key = uuid4().hex
        form = {"action": "keep_input", "request_key": key, "csrfmiddlewaretoken": csrf, "copy_version": "0",
                **self.payload(customer_label="", item_label="待续手工报价", quantity_1="")}
        self.assertEqual(self.post(client, form).json(), {"version": 1})
        self.assertEqual(self.post(client, form).json(), {"version": 1})
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        copy = QuoteWorkingCopy.objects.get()
        self.assertNotIn("csrfmiddlewaretoken", copy.fields)
        client.logout()
        client, csrf = self.verified_client(self.owner)
        self.assertContains(client.get(route), "待续手工报价")
        resume = client.get(route, {"resume": copy.pk})
        self.assertContains(resume, 'value="待续手工报价"')
        self.assertContains(resume, 'name="copy_version" value="1"')
        self.assertContains(resume, "已带回暂存内容")
        retry = {**form, "action": "create", "copy_version": "1", "csrfmiddlewaretoken": csrf}
        self.assertContains(self.post(client, retry), 'value="待续手工报价"', status_code=400)
        self.assertTrue(QuoteWorkingCopy.objects.exists())
        submit = {**retry, "customer_label": "补填名称", "quantity_1": "8"}
        self.assertEqual(self.post(client, submit).status_code, 302)
        self.assertEqual(self.post(client, submit).status_code, 302)
        self.assertFalse(QuoteWorkingCopy.objects.exists())
        self.assertEqual(self.post(client, {**form, "csrfmiddlewaretoken": csrf}).status_code, 409)
        self.assertEqual(BusinessQuoteRevision.objects.count(), 1)
        self.assertEqual(client.get(route, {"resume": copy.pk}).status_code, 404)

    def test_quote_working_copy_access_expiry_and_limits(self):
        client, csrf = self.verified_client(self.owner)
        other, _ = self.verified_client(self.other_owner)
        registrar, _ = self.verified_client(self.registrar)
        route = reverse("enterprise-owner-quote-drafts")
        form = {"action": "keep_input", "request_key": uuid4().hex, "copy_version": "0",
                **self.payload(item_label="只给本人看的内容")}
        self.assertEqual(self.post(client, form).status_code, 403)
        form["csrfmiddlewaretoken"] = csrf
        for name in ("source_token", "manual_basis_confirmed", "revision_id", "other"):
            self.assertEqual(self.post(client, {**form, name: "x"}).status_code, 400)
        self.assertEqual(self.post(client, {**form, "item_label": "x" * 201}).status_code, 400)
        self.assertEqual(self.post(client, form).status_code, 200)
        copy = QuoteWorkingCopy.objects.get()
        self.assertNotContains(other.get(route), "只给本人看的内容")
        self.assertEqual(other.get(route, {"resume": copy.pk}).status_code, 404)
        self.assertEqual(registrar.get(route, {"resume": copy.pk}).status_code, 403)
        with patch("enterprise_portal.quote_working.MAX_COPIES", 1):
            self.assertEqual(self.post(client, {**form, "request_key": uuid4().hex}).status_code, 409)
        QuoteWorkingCopy.objects.update(touched=timezone.now() - timedelta(days=8))
        self.assertEqual(client.get(route, {"resume": copy.pk}).status_code, 404)
        self.assertNotContains(client.get(route), "只给本人看的内容")
        self.assertEqual(self.post(client, {**form, "request_key": uuid4().hex}).status_code, 200)
        self.assertFalse(QuoteWorkingCopy.objects.filter(pk=copy.pk).exists())

    def test_quote_autosave_version_conflicts_discard_and_revision_recovery(self):
        client, csrf = self.verified_client(self.owner)
        draft, _, _ = create_quote(self.owner, self.payload(), uuid4().hex)
        route = reverse("enterprise-owner-quote-drafts")
        form = {"action": "keep_input", "request_key": uuid4().hex, "copy_version": "0",
                "draft_id": str(draft.pk), "expected_revision": "1", "csrfmiddlewaretoken": csrf,
                **self.payload(item_label="第一次修改")}
        self.assertEqual(self.post(client, form).json()["version"], 1)
        changed = {**form, "copy_version": "1", "item_label": "第二次修改"}
        self.assertEqual(self.post(client, changed).json()["version"], 2)
        stale = {**changed, "item_label": "旧窗口修改"}
        self.assertEqual(self.post(client, stale).status_code, 409)
        self.assertEqual(self.post(client, {**stale, "action": "revise"}).status_code, 409)
        copy = QuoteWorkingCopy.objects.get()
        resume = client.get(route, {"resume": copy.pk})
        self.assertContains(resume, 'value="第二次修改"')
        self.assertContains(resume, 'name="copy_version" value="2"')
        self.assertContains(resume, '<details open><summary>基于当前版本')
        other = {**form, "action": "revise", "request_key": uuid4().hex}
        self.assertEqual(self.post(client, other).status_code, 302)
        conflict = client.get(route, {"resume": copy.pk})
        self.assertContains(conflict, "查看最新版本 2")
        self.assertNotContains(conflict, 'name="action" value="revise"')
        self.assertEqual(self.post(client, changed).status_code, 409)
        discard = {"action": "discard_input", "request_key": form["request_key"],
                   "copy_version": "1", "csrfmiddlewaretoken": csrf}
        self.assertContains(self.post(client, discard), "本次没有丢弃", status_code=409)
        self.assertTrue(QuoteWorkingCopy.objects.exists())
        self.assertEqual(self.post(client, {**discard, "copy_version": "2"}).status_code, 302)
        self.assertFalse(QuoteWorkingCopy.objects.exists())
        self.assertEqual(BusinessQuoteRevision.objects.count(), 2)

    def test_older_quotes_are_reachable_without_loading_other_accounts(self):
        client, _ = self.verified_client(self.owner)
        route = reverse("enterprise-owner-quote-drafts")
        old, _, _ = create_quote(self.owner, self.payload(item_label="旧款样带"), uuid4().hex)
        for _ in range(50):
            create_quote(self.owner, self.payload(), uuid4().hex)
        create_quote(self.other_owner, self.payload(item_label="同行私有样带"), uuid4().hex)
        first = client.get(route)
        self.assertContains(first, "共 51 份")
        self.assertContains(first, '?quotes_page=2')
        self.assertNotContains(first, "旧款样带")
        self.assertNotContains(first, "同行私有样带")
        last = client.get(route, {"quotes_page": "2"})
        self.assertContains(last, "旧款样带")
        self.assertContains(last, f'?draft={old.pk}&amp;quotes_page=2')
        self.assertContains(last, f'编号 {str(old.pk)[:8]}')
        self.assertNotContains(last, "同行私有样带")
        self.assertContains(client.get(route, {"draft": old.pk, "quotes_page": "2"}), "第 2 / 2 页")
        self.assertContains(client.get(route, {"quotes_page": "bad"}), "第 1 / 2 页")

    def test_revise_errors_keep_input_but_never_rebase_a_stale_form(self):
        client, csrf = self.verified_client(self.owner)
        draft, _, _ = create_quote(self.owner, self.payload(), uuid4().hex)
        fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": uuid4().hex,
                  "draft_id": str(draft.pk), "expected_revision": "1",
                  **self.payload(item_label="还没保存的修改", margin_1="101")}
        response = self.post(client, fields)
        self.assertContains(response, '<details open><summary>基于当前版本', status_code=400)
        self.assertContains(response, 'value="还没保存的修改"', status_code=400)
        self.assertContains(response, 'name="margin_1" inputmode="decimal" value="101"', status_code=400)
        self.assertEqual(draft.revisions.count(), 1)
        corrected = {**fields, "margin_1": "23"}
        self.assertEqual(self.post(client, corrected).status_code, 302)
        stale = self.post(client, {**corrected, "request_key": uuid4().hex, "item_label": "旧窗口另填的商品"})
        self.assertContains(stale, "查看最新版本 2", status_code=409)
        self.assertContains(stale, 'value="旧窗口另填的商品"', status_code=409)
        self.assertNotContains(stale, 'name="action" value="revise"', status_code=409)
        self.assertEqual(draft.revisions.count(), 2)
        self.assertEqual(self.post(client, {**corrected, "draft_id": "broken"}).status_code, 404)
        self.assertEqual(client.get(reverse("enterprise-owner-quote-drafts"), {"draft": "broken"}).status_code, 404)

    def test_market_trial_form_lists_owned_sku_and_can_create_trial(self):
        client, csrf = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        page = client.get(route)
        option = f'<option value="{self.sku.pk}">{self.sku.sku} · {self.sku.name}</option>'
        self.assertContains(page, option)
        self.assertNotContains(page, f'<option value="{self.other_sku.pk}">')

        today = timezone.localdate()
        fields = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "market_trial_create",
                  "request_key": uuid4().hex, "sku_id": str(self.sku.pk), "country": "CA",
                  "cohort": "Form verification", "window_start": today.isoformat(),
                  "window_end": (today + timedelta(days=7)).isoformat()}
        response = client.post(route, urlencode(fields), content_type="application/x-www-form-urlencoded")
        trial = OwnerMarketTrial.objects.get(owner=self.owner, sku=self.sku, cohort="Form verification")
        self.assertContains(response, reverse("enterprise-owner-market-trial-prospecting", args=[trial.pk]))

    def test_workbench_entry_create_readback_append_only_revision_and_idempotence(self):
        route = reverse("enterprise-owner-quote-drafts")
        client, csrf = self.verified_client(self.owner)
        overview = client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, 'href="/enterprise/business/quotation-drafts/"')
        history = client.get(reverse("enterprise-quotations"))
        self.assertContains(history, 'href="/enterprise/business/quotation-drafts/"')

        first_key = uuid4().hex
        create_fields = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": first_key,
                         **self.payload()}
        created = self.post(client, create_fields)
        self.assertEqual(created.status_code, 302, created.content[:500])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = BusinessQuoteRevision.objects.get(draft=draft, revision=1)
        self.assertEqual(first.snapshot["customer_identity"], "owner_entered_unlinked_label")
        self.assertEqual(first.snapshot["calculation"]["tiers"][0]["unit_price"], "3.13")
        self.assertEqual(first.snapshot["calculation"]["tiers"][0]["tier_total"], "31.30")
        self.assertEqual(first.snapshot["calculation"]["tiers"][1]["unit_price"], "2.94")
        self.assertEqual(first.snapshot["calculation"]["fx"], "none; basis currency must equal quote currency")

        readback = client.get(created["Location"])
        self.assertContains(readback, "试制客户 A")
        self.assertContains(readback, "38mm 涤纶带")
        self.assertContains(readback, "追加式版本记录")
        update_key = uuid4().hex
        changed = self.payload(item_label="38mm 涤纶带（修订）")
        update_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": update_key,
                         "draft_id": str(draft.pk), "expected_revision": "1", **changed}
        revised = self.post(client, update_fields)
        self.assertEqual(revised.status_code, 302, revised.content[:500])
        self.assertEqual(BusinessQuoteRevision.objects.filter(draft=draft).count(), 2)
        self.assertEqual(BusinessQuoteRevision.objects.get(draft=draft, revision=2).snapshot["item_label"], "38mm 涤纶带（修订）")
        replay = self.post(client, update_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(BusinessQuoteRevision.objects.filter(draft=draft).count(), 2)
        stale_fields = {**update_fields, "request_key": uuid4().hex, "expected_revision": "1"}
        self.assertEqual(self.post(client, stale_fields).status_code, 409)
        first.refresh_from_db()
        self.assertEqual(first.snapshot["item_label"], "38mm 涤纶带")

    def test_owner_boundary_session_csrf_and_bad_revision_query(self):
        owner, csrf = self.verified_client(self.owner)
        create = self.post(owner, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": uuid4().hex,
                                   **self.payload()})
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}").status_code, 404)
        self.assertEqual(owner.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision=NaN").status_code, 404)
        self.assertEqual(owner.post(reverse("enterprise-owner-quote-drafts"), {"action": "create"}).status_code, 403)
        registrar, _ = self.verified_client(self.registrar)
        self.assertEqual(registrar.get(reverse("enterprise-owner-quote-drafts")).status_code, 403)

    def test_explicit_basis_currency_expiry_precision_and_decimal_bounds(self):
        base = self.payload()
        near_limit = normalize_quote({**base, "cost_1": "1000000000000", "quantity_1": "1000000000000",
                                      "margin_1": "99.99999999", "cost_2": "", "quantity_2": "", "margin_2": ""})
        self.assertGreater(len(near_limit["calculation"]["tiers"][0]["tier_total"].replace(".", "")), 28)
        for changes in (
            {"basis_currency": "USD"},
            {"basis_valid_until": (timezone.localdate() + timedelta(days=1)).isoformat()},
            {"price_precision": "١"},
            {"price_precision": "99999999999999999999"},
            {"margin_1": "100"},
        ):
            with self.subTest(changes=changes), self.assertRaises(OwnerQuoteError):
                normalize_quote({**base, **changes})

    def _market_source(self, owner=None, *, name="Ribbon buyer prospect", evidence=None):
        owner = owner or self.owner
        sku = self.sku if owner == self.owner else self.other_sku
        trial = OwnerMarketTrial.objects.create(owner=owner, sku=sku, country="US", cohort="",
            window_start="2026-12-01", window_end="2026-12-31", request_key=uuid4().hex,
            payload_digest="c" * 64)
        search = ProspectSearch.objects.create(owner_key=str(owner.pk), criteria=uuid4().hex + "a" * 32,
            mode="retailer", product="ribbon", market="US")
        facts = [{"kind": "catalog", "quote": "private raw evidence must not be copied"}] if evidence is None else evidence
        candidate = ProspectCompany.objects.create(search=search, identity=uuid4().hex, name=name, evidence=facts)
        return trial, search, candidate

    def test_trial_search_stays_bound_through_a_batch_and_quote_save(self):
        trial, _, _ = self._market_source()
        other_trial, _, _ = self._market_source()
        client, csrf = self.verified_client(self.owner)
        route = reverse("enterprise-owner-market-trial-prospecting", args=[trial.pk])
        self.assertContains(client.get(reverse("enterprise-workbench-products")), route)
        self.assertEqual(client.get(route).status_code, 405)
        self.assertEqual(client.post(route, {"mode": "retailer"}).status_code, 403)
        with patch("enterprise_portal.prospecting.service.advance") as advance:
            fields = {"csrfmiddlewaretoken": csrf, "mode": "retailer"}
            started = client.post(route, fields)
            self.assertEqual(started.status_code, 302)
            search = ProspectSearch.objects.get(market_trial=trial, mode="retailer")
            self.assertEqual((search.owner_key, search.product, search.market), (str(self.owner.pk), "Owner ribbon", "US"))
            self.assertRedirects(client.post(route, fields), started.url, fetch_redirect_response=False)
            self.assertEqual(client.post(route, {**fields, "mode": "intermediary"}).status_code, 302)
            self.assertEqual(set(trial.prospect_searches.values_list("mode", flat=True)), {"intermediary", "retailer"})
            advance.assert_not_called()
            continued = client.post(started.url, {"csrfmiddlewaretoken": csrf, "action": "continue_trial"})
            self.assertRedirects(continued, started.url, fetch_redirect_response=False)
            advance.assert_called_once_with(search.pk, owner=self.owner)

        prospect = ProspectCompany.objects.create(search=search, identity=uuid4().hex, name="Linked buyer",
            evidence=[{"kind": "catalog", "url": "https://buyer.example.test/catalog", "quote": "Ribbon catalog"}])
        quote = reverse("enterprise-owner-quote-market-start", args=[trial.pk]) + f"?candidate={prospect.pk}"
        other_quote = reverse("enterprise-owner-quote-market-start", args=[other_trial.pk]) + f"?candidate={prospect.pk}"
        self.assertContains(client.get(started.url), quote)
        self.assertEqual(client.get(other_quote).status_code, 404)
        self.assertNotContains(client.get(reverse("enterprise-owner-quote-market-start", args=[other_trial.pk])), "Linked buyer")
        preview = client.get(quote)
        self.assertContains(preview, 'value="Linked buyer"')
        token = re.search(rb'name="source_token" value="([^"]+)"', preview.content)[1].decode("ascii")
        submitted = self.post(client, {"csrfmiddlewaretoken": csrf, "action": "create", "source_token": token,
                                       "request_key": uuid4().hex, **self.payload(customer_label="Linked buyer")})
        self.assertEqual(submitted.status_code, 302)
        origin = BusinessQuoteRevision.objects.get(owner=self.owner).snapshot["origin"]
        self.assertEqual((origin["trial_id"], origin["search_trial_id"], origin["search_id"]), (trial.pk, trial.pk, search.pk))

    def test_trial_search_rejects_foreign_trial_and_registrar(self):
        trial, _, _ = self._market_source()
        foreign, _, _ = self._market_source(self.other_owner)
        client, csrf = self.verified_client(self.owner)
        foreign_route = reverse("enterprise-owner-market-trial-prospecting", args=[foreign.pk])
        self.assertEqual(client.post(foreign_route, {"csrfmiddlewaretoken": csrf, "mode": "retailer"}).status_code, 404)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        route = reverse("enterprise-owner-market-trial-prospecting", args=[trial.pk])
        self.assertEqual(registrar.post(route, {"mode": "retailer"}).status_code, 403)
        self.assertEqual(client.post(route, {"csrfmiddlewaretoken": csrf, "mode": "unsupported"}).status_code, 400)
        self.assertFalse(ProspectSearch.objects.filter(market_trial__isnull=False).exists())

    def test_market_trial_click_select_prefill_save_readback_revision_and_replay(self):
        trial, search, candidate = self._market_source()
        client, csrf = self.verified_client(self.owner)
        products = client.get(reverse("enterprise-workbench-products"))
        self.assertContains(products, reverse("enterprise-owner-quote-market-start", args=[trial.pk]))

        start_url = reverse("enterprise-owner-quote-market-start", args=[trial.pk])
        chooser = client.get(start_url)
        self.assertEqual(chooser.status_code, 200)
        self.assertContains(chooser, "Ribbon buyer prospect")
        self.assertNotContains(chooser, "private raw evidence must not be copied")
        selected = client.get(f"{start_url}?candidate={candidate.pk}")
        self.assertContains(selected, 'name="customer_label" required maxlength="160" value="Ribbon buyer prospect"')
        self.assertContains(selected, 'name="item_label" required maxlength="200" value="Owner ribbon"')
        self.assertContains(selected, "已选潜在客户来源")
        token_match = re.search(rb'name="source_token" value="([^"]+)"', selected.content)
        self.assertIsNotNone(token_match)
        source_token = token_match.group(1).decode("ascii")

        request_key = re.search(rb'name="request_key" value="([^"]+)"', selected.content).group(1).decode("ascii")
        create_fields = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": request_key,
            "source_token": source_token, **self.payload(customer_label="Ribbon buyer prospect", item_label="Owner ribbon")}
        created = self.post(client, create_fields)
        self.assertEqual(created.status_code, 302, created.content[:500])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = draft.revisions.get(revision=1)
        origin = first.snapshot["origin"]
        self.assertEqual(origin["trial_id"], trial.pk)
        self.assertEqual(origin["sku_id"], self.sku.pk)
        self.assertEqual(origin["search_id"], search.pk)
        self.assertEqual(origin["search_criteria"], search.criteria)
        self.assertEqual(origin["candidate_id"], candidate.pk)
        self.assertTrue(origin["candidate_evidence_present"])

        readback = client.get(created["Location"])
        self.assertContains(readback, "原始来源：已选择的潜在客户")
        self.assertContains(readback, "这里保留创建时选择的潜客来源")
        self.assertContains(readback, "ribbon / US")

        candidate.name = "Changed later"
        candidate.evidence = [{"kind": "directory", "quote": "another private source"}]
        candidate.save(update_fields=["name", "evidence"])
        replay = self.post(client, create_fields)
        self.assertEqual(replay.status_code, 302, replay.content[:500])
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)
        self.assertEqual(draft.revisions.count(), 1)

        revise_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": uuid4().hex,
            "draft_id": str(draft.pk), "expected_revision": "1", **self.payload(item_label="Owner ribbon revised")}
        revised = self.post(client, revise_fields)
        self.assertEqual(revised.status_code, 302, revised.content[:500])
        second = draft.revisions.get(revision=2)
        self.assertEqual(second.snapshot["origin"], origin)
        self.assertEqual(first.snapshot["item_label"], "Owner ribbon")

    def test_market_quote_rejects_replaced_evidence_before_save(self):
        trial, _, candidate = self._market_source()
        client, csrf = self.verified_client(self.owner)
        start = reverse("enterprise-owner-quote-market-start", args=[trial.pk]) + f"?candidate={candidate.pk}"
        first_preview = client.get(start)
        first_token = re.search(rb'name="source_token" value="([^"]+)"', first_preview.content)[1].decode("ascii")
        fields = {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": uuid4().hex,
                  "source_token": first_token, **self.payload()}

        candidate.evidence = [{"kind": "directory", "quote": "replacement private evidence"}]
        candidate.save(update_fields=["evidence"])
        stale = self.post(client, fields)
        self.assertContains(stale, "重新选择", status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

        new_preview = client.get(start)
        self.assertNotContains(new_preview, "replacement private evidence")
        new_token = re.search(rb'name="source_token" value="([^"]+)"', new_preview.content)[1].decode("ascii")
        self.assertNotEqual(first_token, new_token)
        self.assertEqual(self.post(client, {**fields, "source_token": new_token}).status_code, 302)
        origin = BusinessQuoteRevision.objects.get(owner=self.owner, revision=1).snapshot["origin"]
        self.assertRegex(origin["candidate_evidence_digest"], r"^[0-9a-f]{64}$")
        self.assertNotIn("evidence", origin)
        self.assertNotIn("replacement private evidence", str(origin))

    def test_market_quote_replays_a_saved_draft_without_an_evidence_digest(self):
        trial, _, candidate = self._market_source()
        client, csrf = self.verified_client(self.owner)
        start = reverse("enterprise-owner-quote-market-start", args=[trial.pk]) + f"?candidate={candidate.pk}"
        preview = client.get(start)
        token = re.search(rb'name="source_token" value="([^"]+)"', preview.content)[1].decode("ascii")
        salt = "tradeloom.owner-quote.market-prospect.v1"
        origin = signing.loads(token, salt=salt)
        origin.pop("candidate_evidence_digest")
        old_token = signing.dumps(origin, salt=salt, compress=True)
        payload = self.payload()
        request_key = uuid4().hex
        draft, _, _ = create_quote(self.owner, payload, request_key, origin=origin)
        candidate.evidence = [{"kind": "directory", "quote": "replacement private evidence"}]
        candidate.save(update_fields=["evidence"])

        response = self.post(client, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": request_key,
                                      "source_token": old_token, **payload})
        expected = f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision=1"
        self.assertRedirects(response, expected, fetch_redirect_response=False)
        self.assertEqual(draft.revisions.get(revision=1).snapshot["origin"], origin)
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)

    def test_market_quote_selector_and_source_token_enforce_owner_and_preserve_retry(self):
        trial, _, candidate = self._market_source()
        foreign_trial, _, foreign_candidate = self._market_source(self.other_owner)
        _, _, empty_candidate = self._market_source(name="No evidence", evidence=[])
        client, csrf = self.verified_client(self.owner)
        start_url = reverse("enterprise-owner-quote-market-start", args=[trial.pk])
        self.assertEqual(client.get(reverse("enterprise-owner-quote-market-start", args=[foreign_trial.pk])).status_code, 404)
        self.assertEqual(client.get(f"{start_url}?candidate={foreign_candidate.pk}").status_code, 404)
        self.assertEqual(client.get(f"{start_url}?candidate={empty_candidate.pk}").status_code, 404)
        chooser = client.get(start_url)
        self.assertNotContains(chooser, "No evidence")
        selected = client.get(f"{start_url}?candidate={candidate.pk}")
        token = re.search(rb'name="source_token" value="([^"]+)"', selected.content).group(1).decode("ascii")
        foreign_client, foreign_csrf = self.verified_client(self.other_owner)
        cross_owner = self.post(foreign_client, {"csrfmiddlewaretoken": foreign_csrf, "action": "create",
            "request_key": uuid4().hex, "source_token": token, **self.payload()})
        self.assertEqual(cross_owner.status_code, 400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        key = uuid4().hex
        invalid = self.post(client, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": key,
            "source_token": token, **self.payload(customer_label="Ribbon buyer prospect", item_label="Owner ribbon", cost_1="")})
        self.assertEqual(invalid.status_code, 400)
        self.assertContains(invalid, "Ribbon buyer prospect", status_code=400)
        self.assertContains(invalid, 'name="source_token" value="', status_code=400)
        self.assertContains(invalid, 'name="customer_label" required maxlength="160" value="Ribbon buyer prospect"', status_code=400)
        retry_key = re.search(rb'name="request_key" value="([^"]+)"', invalid.content).group(1).decode("ascii")
        self.assertEqual(retry_key, key)
        self.assertContains(invalid, 'name="quantity_1" inputmode="decimal" value="10"', status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

        bad_token = token[:-1] + ("A" if token[-1] != "A" else "B")
        tampered = self.post(client, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": uuid4().hex,
            "source_token": bad_token, **self.payload()})
        self.assertEqual(tampered.status_code, 400)
        self.assertContains(tampered, "重新选择", status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

        stale = client.get(f"{start_url}?candidate={candidate.pk}")
        stale_token = re.search(rb'name="source_token" value="([^"]+)"', stale.content).group(1).decode("ascii")
        candidate.name = "Renamed after preview"
        candidate.save(update_fields=["name"])
        stale_post = self.post(client, {"csrfmiddlewaretoken": csrf, "action": "create", "request_key": uuid4().hex,
            "source_token": stale_token, **self.payload()})
        self.assertEqual(stale_post.status_code, 400)
        self.assertContains(stale_post, "重新选择", status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
