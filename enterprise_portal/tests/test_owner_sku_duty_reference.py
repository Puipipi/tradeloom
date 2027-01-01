import json
import re
import unittest
from datetime import date, timedelta
from decimal import Decimal
from http.client import IncompleteRead
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry
from workbench.sku import duty_reference


class DutyReferenceAdapterTests(unittest.TestCase):
    def test_incomplete_transfer_returns_manual_review_notice(self):
        opener = MagicMock()
        url = "https://example.invalid/tariff"
        response = opener.open.return_value
        response.geturl.return_value = url
        response.read.side_effect = IncompleteRead(b"partial")
        with self.assertRaisesRegex(duty_reference.DutyReferenceError, "手动核对"):
            duty_reference._get(url, accept="application/json", opener=opener)
        opener.open.assert_called_once()

    def test_code_shape_and_explicit_eu_origin(self):
        self.assertEqual(duty_reference.normalize_code("5806.32"), "580632")
        for invalid in ("580", "58-06/32", "580632;evil"):
            with self.assertRaises(duty_reference.DutyReferenceError):
                duty_reference.normalize_code(invalid)
        with self.assertRaises(duty_reference.DutyReferenceError):
            duty_reference.lookup(code="580632", market="EU", origin="")

    def test_known_unsupported_market_has_official_manual_link_without_request(self):
        with patch.object(duty_reference, "_get") as get:
            result = duty_reference.lookup(code="580632", market="JP")
        get.assert_not_called()
        self.assertFalse(result["supported"])
        self.assertEqual(result["source_url"], "https://www.customs.go.jp/english/tariff/")
        self.assertIsNone(duty_reference.unique_plain_base(result))

    def test_us_requires_exact_code_and_plain_single_base(self):
        payload = [{"htsno": "5806.32.10", "general": "6%", "description": "different code"}]
        with patch.object(duty_reference, "_get", return_value=json.dumps(payload).encode()):
            with self.assertRaises(duty_reference.DutyReferenceError):
                duty_reference.lookup(code="5806321000", market="US")
        payload = [{"htsno": "5806.32.10", "general": "Free", "description": "exact"}]
        with patch.object(duty_reference, "_get", return_value=json.dumps(payload).encode()):
            result = duty_reference.lookup(code="58063210", market="US")
        self.assertEqual(duty_reference.unique_plain_base(result), 0)
        self.assertEqual(result["candidates"][0]["raw"], "Free")
        malformed = [{"htsno": "5806x3210", "general": "5%"}]
        with patch.object(duty_reference, "_get", return_value=json.dumps(malformed).encode()):
            with self.assertRaises(duty_reference.DutyReferenceError):
                duty_reference.lookup(code="58063210", market="US")

    def test_unparsed_second_base_blocks_unique_plain_base(self):
        reference = {"candidates": [
            {"kind": "base", "rate": 4, "specific": False},
            {"kind": "base", "rate": None, "specific": True},
        ]}
        self.assertIsNone(duty_reference.unique_plain_base(reference))

    def test_uk_base_and_additional_measure_are_separate(self):
        def related(typ, ident):
            return {"data": {"type": typ, "id": ident}}

        payload = {"data": {"attributes": {"goods_nomenclature_item_id": "5806321000"}, "relationships": {
            "import_measures": {"data": [{"type": "measure", "id": "m1"},
                                           {"type": "measure", "id": "m2"},
                                           {"type": "measure", "id": "m3"}]}}}, "included": [
            {"type": "measure", "id": "m1", "attributes": {}, "relationships": {
                "measure_type": related("measure_type", "103"),
                "geographical_area": related("geographical_area", "1011"),
                "duty_expression": related("duty_expression", "rate")}},
            {"type": "measure", "id": "m2", "attributes": {}, "relationships": {
                "measure_type": related("measure_type", "extra"),
                "geographical_area": related("geographical_area", "china"),
                "duty_expression": related("duty_expression", "specific")}},
            {"type": "measure", "id": "m3", "attributes": {}, "relationships": {
                "measure_type": related("measure_type", "103"),
                "geographical_area": related("geographical_area", "1080"),
                "duty_expression": related("duty_expression", "island-rate")}},
            {"type": "measure_type", "id": "103", "attributes": {"description": "Third country duty"}},
            {"type": "measure_type", "id": "extra", "attributes": {"description": "Anti-dumping duty"}},
            {"type": "geographical_area", "id": "1011", "attributes": {"description": "ERGA OMNES"}},
            {"type": "geographical_area", "id": "1080", "attributes": {"description": "Channel Islands"}},
            {"type": "geographical_area", "id": "china", "attributes": {"description": "China"}},
            {"type": "duty_expression", "id": "rate", "attributes": {"base": "4.5%"}},
            {"type": "duty_expression", "id": "island-rate", "attributes": {"base": "1%"}},
            {"type": "duty_expression", "id": "specific", "attributes": {"base": "2 EUR / kg"}},
        ]}
        with patch.object(duty_reference, "_get", return_value=json.dumps(payload).encode()):
            result = duty_reference.lookup(code="5806321000", market="GB")
        self.assertEqual(duty_reference.unique_plain_base(result), 4.5)
        self.assertEqual([item["kind"] for item in result["candidates"]], ["base", "extra"])
        self.assertIsNone(result["candidates"][1]["rate"])

        today = date.today()
        extra = payload["included"][1]
        for key, offset in (("effective_end_date", -2), ("effective_start_date", 2)):
            with self.subTest(key=key):
                extra["attributes"] = {key: (today + timedelta(days=offset)).isoformat()}
                with patch.object(duty_reference, "_get", return_value=json.dumps(payload).encode()):
                    current = duty_reference.lookup(code="5806321000", market="GB")
                self.assertEqual([item["kind"] for item in current["candidates"]], ["base"])
        extra["attributes"] = {"effective_start_date": today.isoformat(), "effective_end_date": today.isoformat()}
        with patch.object(duty_reference, "date", wraps=date) as clock:
            clock.today.return_value = today
            with patch.object(duty_reference, "_get", return_value=json.dumps(payload).encode()):
                current = duty_reference.lookup(code="5806321000", market="GB")
        self.assertEqual([item["kind"] for item in current["candidates"]], ["base", "extra"])

    def test_eu_only_uses_exact_same_origin_taric_frame(self):
        list_page = b'<a href="measures_details.jsp?Lang=en&amp;FrameId=taric_58063210_001">detail</a>'
        detail = b'<td class="td_measure_description"><table><tr><td>Third country duty</td><td><span class="duty_rate">6%</span></td></tr></table></td>'
        with patch.object(duty_reference, "_get", side_effect=[list_page, detail]) as get:
            result = duty_reference.lookup(code="58063210", market="EU", origin="CN")
        self.assertEqual(get.call_count, 2)
        self.assertIs(get.call_args_list[0].kwargs["opener"], get.call_args_list[1].kwargs["opener"])
        self.assertEqual(duty_reference.unique_plain_base(result), 6)
        with patch.object(duty_reference, "_get") as get:
            result = duty_reference.lookup(code="58063210", market="EU", origin="GB")
        get.assert_not_called()
        self.assertFalse(result["supported"])
        complex_detail = b'<td class="td_measure_description"><table><tr><td>Third country duty</td><td><span class="duty_rate">6% + 2 EUR / kg</span></td></tr></table></td>'
        with patch.object(duty_reference, "_get", side_effect=[list_page, complex_detail]):
            result = duty_reference.lookup(code="58063210", market="EU", origin="CN")
        self.assertIsNone(duty_reference.unique_plain_base(result))

    def test_eu_rejects_conflicting_detail_scope_before_request(self):
        detail = (b'<td class="td_measure_description"><table><tr><td>Third country duty</td>'
                  b'<td class="duty_rate">6%</td></tr></table></td>')
        for suffix in ("Area=GB", "SimDate=20000101", "Taric=12345678", "FrameId=taric_12345678_002"):
            with self.subTest(suffix=suffix):
                listing = f'<a href="measures_details.jsp?FrameId=taric_58063210_001&amp;{suffix}">test</a>'
                with patch.object(duty_reference, "_get", side_effect=[listing.encode(), detail]) as get:
                    with self.assertRaises(duty_reference.DutyReferenceError):
                        duty_reference.lookup(code="58063210", market="EU", origin="CN")
                self.assertEqual(get.call_count, 1)

    def test_eu_reference_keeps_the_requested_day_across_midnight(self):
        listing = b'<a href="measures_details.jsp?FrameId=taric_58063210_001&amp;Area=CN&amp;SimDate=20261231">test</a>'
        detail = b'<td class="td_measure_description"><table><tr><td>Third country duty</td><td class="duty_rate">6%</td></tr></table></td>'
        with patch.object(duty_reference, "date", wraps=date) as clock:
            clock.today.side_effect = [date(2026, 12, 31), date(2027, 1, 1)]
            with patch.object(duty_reference, "_get", side_effect=[listing, detail]) as get:
                result = duty_reference.lookup(code="58063210", market="EU", origin="CN")
        self.assertIn("SimDate=20261231", get.call_args_list[0].args[0])
        self.assertEqual(result["as_of"], "2026-12-31")
        self.assertEqual(duty_reference.unique_plain_base(result), 6)


class OwnerDutyReferenceViewTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        cls.owner = User.objects.create_user(username="duty-owner", email="duty@example.test")
        cls.owner.groups.add(group)
        cls.other = User.objects.create_user(username="duty-other", email="other-duty@example.test")
        cls.other.groups.add(group)
        cls.sku = OwnerSku.objects.create(owner=cls.owner, sku="DUTY-TEST")
        OwnerSkuCostEntry.objects.create(sku=cls.sku, request_key="a" * 32, payload_digest="b" * 64,
                                         hs_code="58063210", price_currency="USD", price=10,
                                         cost_cny=20, freight_cny=2, commission="0.1")
        cls.other_sku = OwnerSku.objects.create(owner=cls.other, sku="PRIVATE-DUTY")
        OwnerSkuCostEntry.objects.create(sku=cls.other_sku, request_key="c" * 32, payload_digest="d" * 64,
                                         hs_code="58063210", price_currency="USD", price=10,
                                         cost_cny=20, freight_cny=2, commission="0.1")

    def test_unit_cost_uses_displayed_market_without_monthly_expense_selection(self):
        client = EmailVerifiedClient()
        client.force_login(self.owner)
        for params, market in (({}, "US"), ({"period_market": "EU", "period_month": "2026-12"}, "EU")):
            page = client.get(reverse("enterprise-workbench-products"), params)
            self.assertEqual(page.status_code, 200)
            form = page.content.decode().split('class="unit-cost-preview"', 1)[1].split('</form>', 1)[0]
            self.assertIn(f'name="period_market" value="{market}"', form)
            self.assertIn(f'<span data-unit-market>{market}</span>', form)
            self.assertEqual('name="origin" disabled' in form, market != "EU")

    def test_owner_post_is_explicit_context_bound_and_preserves_manual_inputs(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200, page.content[:300])
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        snapshot = OwnerSkuCostEntry.objects.filter(sku=self.sku).latest("created_at")
        payload = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
                   "owner_sku_duty_action": "lookup", "cost_entry_id": str(snapshot.pk),
                   "sku_id": str(self.sku.pk), "period_market": "US", "period_month": "2026-12",
                   "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
                   "duty_rate": "17.5", "fx_rate": "7.1"}
        reference = {"supported": True, "market": "US", "as_of": "2026-12-11", "source": "USITC HTS",
                     "source_url": "https://hts.usitc.gov/search?keyword=58063210", "candidates": [],
                     "warnings": ["reference only"]}
        entries_before = OwnerSkuCostEntry.objects.filter(sku=self.sku).count()
        with patch("enterprise_portal.business.lookup_duty_reference", return_value=reference) as lookup:
            response = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                                   content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 200, response.context.get("owner_sku_duty_reference_error"))
        lookup.assert_called_once_with(code="58063210", market="US", origin="")
        self.assertEqual(response.context["owner_sku_cost_duty"], "17.5")
        self.assertEqual(response.context["owner_sku_cost_fx"], "7.1")
        self.assertContains(response, "不会修改手工关税率")
        self.assertEqual(OwnerSkuCostEntry.objects.filter(sku=self.sku).count(), entries_before)
        foreign_snapshot = OwnerSkuCostEntry.objects.filter(sku=self.other_sku).latest("created_at")
        foreign_payload = {**payload, "sku_id": str(self.other_sku.pk),
                           "cost_entry_id": str(foreign_snapshot.pk)}
        with patch("enterprise_portal.business.lookup_duty_reference") as denied_lookup:
            denied = client.post(reverse("enterprise-workbench-products"), urlencode(foreign_payload),
                                 content_type="application/x-www-form-urlencoded")
        self.assertEqual(denied.status_code, 404)
        denied_lookup.assert_not_called()
        no_csrf = {key: value for key, value in payload.items() if key != "csrfmiddlewaretoken"}
        with patch("enterprise_portal.business.lookup_duty_reference") as csrf_lookup:
            denied_csrf = client.post(reverse("enterprise-workbench-products"), urlencode(no_csrf),
                                      content_type="application/x-www-form-urlencoded")
        self.assertEqual(denied_csrf.status_code, 403)
        csrf_lookup.assert_not_called()

    def test_eu_requires_origin_before_provider_dispatch(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200, page.content[:300])
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        snapshot = OwnerSkuCostEntry.objects.filter(sku=self.sku).latest("created_at")
        payload = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
                   "owner_sku_duty_action": "lookup", "cost_entry_id": str(snapshot.pk),
                   "sku_id": str(self.sku.pk), "period_market": "EU", "period_month": "2026-12",
                   "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
                   "origin": "", "duty_rate": "12", "fx_rate": "7.1"}
        with patch("enterprise_portal.business.lookup_duty_reference") as lookup:
            response = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                                   content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 400)
        lookup.assert_not_called()
        self.assertTrue(response.context.get("owner_sku_duty_reference_error"))
        self.assertEqual(response.context["owner_sku_duty_reference"]["source_url"],
                         "https://ec.europa.eu/taxation_customs/dds2/taric/taric_consultation.jsp?Lang=en")
        payload["origin"] = "GB"
        with patch.object(duty_reference, "_get") as get:
            response = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                                   content_type="application/x-www-form-urlencoded")
        get.assert_not_called()
        self.assertContains(response, "查询市场：EU · 税则编码：58063210 · 原产地：GB")
        self.assertNotContains(response, "唯一基础候选")

    def test_stale_snapshot_is_rejected_before_provider_dispatch(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        payload = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
                   "owner_sku_duty_action": "lookup", "cost_entry_id": "0",
                   "sku_id": str(self.sku.pk), "period_market": "US", "period_month": "2026-12",
                   "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
                   "duty_rate": "18", "fx_rate": "7.2"}
        with patch("enterprise_portal.business.lookup_duty_reference") as lookup:
            response = client.post(reverse("enterprise-workbench-products"), urlencode(payload),
                                   content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 400)
        lookup.assert_not_called()
        self.assertEqual(response.context["owner_sku_cost_duty"], "18")
        self.assertEqual(response.context["owner_sku_cost_fx"], "7.2")

    def test_late_tariff_reply_cannot_follow_a_new_cost_snapshot(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        url = reverse("enterprise-workbench-products")
        page = client.get(url)
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        payload = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
                   "owner_sku_duty_action": "lookup", "sku_id": str(self.sku.pk),
                   "cost_entry_id": str(OwnerSkuCostEntry.objects.get(sku=self.sku).pk),
                   "period_market": "US", "period_month": "2026-12", "duty_rate": "17.5", "fx_rate": "7.1"}

        def late_response(*args, **kwargs):
            OwnerSkuCostEntry.objects.create(sku=self.sku, request_key="e" * 32, payload_digest="f" * 64,
                                             hs_code="58063220", price_currency="USD", price=10,
                                             cost_cny=20, freight_cny=2, commission="0.1")
            return b'[{"htsno": "5806.32.10", "general": "37.625%"}]'

        with patch.object(duty_reference, "_get", side_effect=late_response) as get:
            response = client.post(url, urlencode(payload), content_type="application/x-www-form-urlencoded")
        get.assert_called_once()
        self.assertIn("税则编码：58063220", response.content.decode())
        self.assertNotIn("37.625%", response.content.decode())
        self.assertContains(response, "成本快照已更新", status_code=400)
        self.assertIsNone(response.context["owner_sku_duty_reference"])
        self.assertEqual(response.context["owner_sku_cost_duty"], "17.5")
        self.assertEqual(response.context["owner_sku_cost_fx"], "7.1")

    def test_shared_eu_cost_form_keeps_manual_and_fx_actions_compatible(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(reverse("enterprise-workbench-products"))
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        snapshot = OwnerSkuCostEntry.objects.filter(sku=self.sku).latest("created_at")
        manual = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
                  "cost_entry_id": str(snapshot.pk), "origin": "X1", "sku_id": str(self.sku.pk),
                  "period_market": "EU", "period_month": "2026-12", "owner_sku_q": "",
                  "owner_sku_active": "all", "owner_sku_page": "1", "duty_rate": "12", "fx_rate": "7"}
        result = client.post(reverse("enterprise-workbench-products"), urlencode(manual),
                             content_type="application/x-www-form-urlencoded")
        self.assertEqual(result.status_code, 200, result.content[:300])
        self.assertEqual(result.context["owner_sku_cost_result"]["values"]["price_cny"], Decimal("70"))

        fx = {"csrfmiddlewaretoken": csrf, "owner_sku_action": "unit_cost_preview",
              "owner_sku_fx_action": "fetch_reference", "cost_entry_id": str(snapshot.pk),
              "origin": "CN", "sku_id": str(self.sku.pk), "period_market": "EU",
              "period_month": "2026-12", "owner_sku_q": "", "owner_sku_active": "all",
              "owner_sku_page": "1", "duty_rate": "12", "fx_rate": "7"}
        quote = {"base": "USD", "quote": "CNY", "rate": Decimal("7.123456"),
                 "date": "2026-12-10", "source": "fixture"}
        with patch("enterprise_portal.business.fetch_reference_rate", return_value=quote) as fetch:
            response = client.post(reverse("enterprise-workbench-products-fx-reference"), urlencode(fx),
                                   content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 200, response.content[:300])
        fetch.assert_called_once_with("USD", "CNY")
        self.assertEqual(response.context["owner_sku_cost_duty"], "12")
