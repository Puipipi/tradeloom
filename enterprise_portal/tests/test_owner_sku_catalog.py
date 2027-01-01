from decimal import Decimal
import re
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from urllib.parse import urlencode

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.owner_sku_catalog import _normalize_cost_patch
from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuImport, Product, Task


class OwnerSkuCatalogRouteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        )
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="sku-owner", email="sku-owner@example.test")
        cls.other_owner = User.objects.create_user(username="sku-other", email="sku-other@example.test")
        cls.registrar = User.objects.create_user(username="sku-registrar", email="sku-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(reverse("enterprise-workbench-products"))
        self.assertEqual(page.status_code, 200)
        match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)
        self.assertIsNotNone(match, "the actual pane form must expose its CSRF token")
        token = match.group(1).decode("ascii")
        self.assertIn("csrftoken", client.cookies, "the actual pane GET must set the CSRF cookie")
        return client, token

    @staticmethod
    def post_form(client, route, csrf, fields):
        payload = dict(fields)
        payload["csrfmiddlewaretoken"] = csrf
        return client.post(route, urlencode(payload), content_type="application/x-www-form-urlencoded")

    @staticmethod
    def csv_upload(content):
        return SimpleUploadedFile("owner-skus.csv", content, content_type="text/csv")


    def test_ledger_tabs_save_one_cell_reject_stale_and_refresh_only_changes(self):
        route = reverse("enterprise-workbench-products")
        sku = OwnerSku.objects.create(owner=self.owner, sku="ROW-1", name="Ribbon", material="Cotton")
        second = OwnerSku.objects.create(owner=self.owner, sku="ROW-2")
        client, csrf = self.verified_client(self.owner)
        page = client.get(route, {"period_month": "2026-12", "period_market": "US"})
        for tab in ("sku", "trade", "advice"):
            self.assertContains(page, f'data-pd-tab="{tab}"')
            self.assertContains(page, f'data-pd-view="{tab}"')
        self.assertContains(page, 'data-testid="sku-table"')
        self.assertContains(page, 'data-f="cost_cny"')
        self.assertContains(page, '/static/workbench/products-tabs.js')
        self.assertContains(page, '/static/workbench/sku-ledger.js')
        self.assertContains(page, 'id="existing-product-catalog"')
        self.assertContains(page, 'id="owner-market-trials"')
        rows = page.context["owner_sku_rows"]
        policy = page.context["enterprise_policy_revision"]
        common = {"policy_revision": policy, "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
                  "period_market": "US", "period_month": "2026-12"}
        stamps = ",".join(f'{row["sku"].pk}:{row["revision"]}:{row["estimate_stamp"]}' for row in rows)
        refresh = {**common, "owner_sku_action": "ledger_refresh", "revisions": stamps}
        self.assertEqual(self.post_form(client, route, csrf, refresh).json()["changes"], [])
        patch = {**common, "owner_sku_action": "ledger_cell", "field": "cost_cny", "value": "0",
                 "request_key": rows[0]["request_key"], "revision": rows[0]["revision"], "owner_sku_id": sku.pk}
        self.assertEqual(self.post_form(client, route, csrf, {**patch, "policy_revision": "0"*64}).status_code, 403)
        result = self.post_form(client, route, csrf, patch)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["value"], "0")
        self.assertIn("成本记录", result.json()["details"])
        self.assertNotContains(result, "ROW-2")
        self.assertEqual(self.post_form(client, route, csrf, patch).status_code, 409)
        self.assertEqual(sku.cost_entries.count(), 1)
        changed = self.post_form(client, route, csrf, refresh).json()["changes"]
        self.assertEqual([item["id"] for item in changed], [sku.pk])
        self.assertIn('data-f="cost_cny"', changed[0]["row"])
        self.assertIn(result.json()["revision"], changed[0]["row"])
        patch.update(field="hs_code", value="5806.32", request_key=result.json()["request_key"],
                     revision=result.json()["revision"])
        self.assertEqual(self.post_form(client, route, csrf, patch).status_code, 200)
        sku.refresh_from_db()
        self.assertEqual((sku.name, sku.material), ("Ribbon", "Cotton"))
        self.assertEqual(sku.cost_entries.count(), 2)
        self.assertEqual(sku.cost_entries.first().cost_cny, Decimal(0))
        self.assertEqual(sku.cost_entries.first().hs_code, "5806.32")
        self.assertFalse(second.cost_entries.exists())
        suggestion = self.post_form(client, route, csrf, {"owner_sku_action": "ledger_advice", "policy_revision": policy,
                                        "period_market": "US", "period_month": "2026-12"})
        self.assertIn("跨市场选品建议", suggestion.json()["html"])

    def test_jpy_manual_quote_uses_tile_scale_without_changing_prices_or_legacy_inputs(self):
        from workbench.models import OwnerSkuMarketRate

        sku = OwnerSku.objects.create(owner=self.owner, sku="JP-1")
        OwnerSkuCostEntry.objects.create(sku=sku, hs_code="580632", price=1000, price_currency="JPY",
                                         cost_cny=20, freight_cny=1, units=2, commission=0,
                                         request_key=uuid4().hex, payload_digest="e" * 64)
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)
        rate = {"policy_revision": client.get(route).context["enterprise_policy_revision"],
                "owner_sku_action":"ledger_rate", "period_month":"2026-12", "period_market":"JP",
                "visible":sku.pk, "rate_revision":"new", "hs_code":"", "kind":"fx100", "rate":"4.1494"}
        for change in ({"rate":"4.14945"}, {"period_market":"US"}, {"hs_code":"580632"}):
            self.assertEqual(self.post_form(client, route, csrf, {**rate, **change}).status_code, 400)
        info = self.post_form(client, route, csrf, rate).json()
        self.assertIn('data-kind="fx100"', info["html"])
        self.assertIn('100 JPY 兑人民币', info["html"])
        self.assertIn('value="4.1494"', info["html"])
        self.assertEqual(OwnerSkuMarketRate.objects.get(owner=self.owner).rate, Decimal("0.041494"))
        duty = {**rate, "hs_code":"580632", "kind":"duty", "rate":"0"}
        result = self.post_form(client, route, csrf, duty).json()
        self.assertEqual(result["results"][sku.pk]["profit"], "20.49")
        self.assertIn("40.99 元", result["html"])
        self.assertEqual(self.post_form(client, route, csrf, rate).status_code, 400)
        other, token = self.verified_client(self.other_owner)
        old = {**rate, "kind":"fx", "rate":"0.041494", "visible":"",
               "policy_revision":other.get(route).context["enterprise_policy_revision"]}
        self.assertIn('value="4.1494"', self.post_form(other, route, token, old).json()["html"])

    def test_dashboard_explicit_tariffs_fx_recalculation_and_owner_scope(self):
        from unittest.mock import patch
        from workbench.models import OwnerSkuMarketRate
        from workbench.sku.fx_reference import FxReferenceError

        sku = OwnerSku.objects.create(owner=self.owner, sku="SKU-TEST")
        OwnerSkuCostEntry.objects.create(sku=sku, hs_code="5806.32", price=10, price_currency="USD",
                                         cost_cny=40, freight_cny=5, units=3, commission=Decimal("0.10"),
                                         request_key=uuid4().hex, payload_digest="e" * 64)
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)
        page = client.get(route)
        self.assertContains(page, 'class="sku-stat"', count=6)
        self.assertContains(page, 'class="sku-fxchip"', count=7)
        self.assertContains(page, 'id="sku-fx"')
        self.assertContains(page, 'id="sku-duty-open"')
        self.assertContains(page, 'id="sku-period-month"')
        self.assertContains(page, "5806.32（1 个 SKU）")
        self.assertEqual(page.context["dashboard"]["pending"], 1)
        common = {"policy_revision": page.context["enterprise_policy_revision"], "period_market": "US",
                  "period_month": "2026-12", "visible": sku.pk}
        rate = {**common, "owner_sku_action": "ledger_rate", "kind": "fx", "rate": "7",
                "hs_code": "", "rate_revision": "new"}
        self.assertEqual(self.post_form(client, route, csrf, rate).json()["results"], {})
        duty = {**rate, "kind": "duty", "rate": "20%", "hs_code": "580632"}
        response = self.post_form(client, route, csrf, duty)
        self.assertEqual(response.json()["results"][sku.pk]["profit"], "9.00")
        self.assertIn("27.00 元", response.json()["html"])
        trial = {**common, "owner_sku_action": "ledger_market", "trial_hs": "580632", "trial_points": "25"}
        result = self.post_form(client, route, csrf, trial).json()
        self.assertIn("月毛利从 27.00 元变为 -6.75 元", result["html"])
        self.assertIn("加税后亏损 1 款", result["html"])
        self.assertEqual(result["results"], response.json()["results"])
        self.assertEqual(OwnerSkuMarketRate.objects.get(owner=self.owner, hs_code="580632").rate, Decimal("0.20"))
        for invalid in ({"trial_hs": "999999"}, {"trial_points": "-5"}, {"trial_points": "NaN"},
                        {"period_market": "GB"}, {"trial_points": "1001"}):
            self.assertEqual(self.post_form(client, route, csrf, {**trial, **invalid}).status_code, 400)
        self.assertEqual(self.post_form(client, route, csrf, duty).status_code, 400)
        self.assertEqual(self.post_form(client, route, csrf, {**duty, "rate": ""}).status_code, 400)
        japan = self.post_form(client, route, csrf, {**common, "period_market": "JP",
                                                  "owner_sku_action": "ledger_market"})
        self.assertEqual(japan.json()["results"], {})
        self.assertIn("还没配税率", japan.json()["html"])

        def fixture(base, quote):
            self.assertNotEqual(base, "USD")  # Keep the explicit manual rate.
            if base != "JPY":
                raise FxReferenceError("unavailable")
            return {"rate": Decimal("0.041494"), "date": "2026-01-02", "source": "fixture"}

        with patch("enterprise_portal.owner_sku_rates.fetch_reference_rate", side_effect=fixture):
            refreshed = self.post_form(client, route, csrf, {**common, "owner_sku_action": "ledger_fx"})
        self.assertIn("4.1494", refreshed.json()["html"])
        self.assertIn("fixture", refreshed.json()["html"])
        self.assertIn("保留手工汇率 USD", refreshed.json()["note"])
        self.assertIn("EUR、GBP、AUD、HKD", refreshed.json()["note"])
        self.assertNotIn("JPY", refreshed.json()["note"])
        self.assertEqual(OwnerSkuMarketRate.objects.filter(owner=self.owner).count(), 3)
        japan_rate = self.post_form(client, route, csrf, {**duty, "period_market": "JP", "rate": "0"})
        self.assertEqual(japan_rate.json()["results"], {})  # USD must not silently become JPY.
        self.assertEqual(sku.cost_entries.count(), 1)
        other, _ = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(route), "4.1494")

    def test_bulk_hs_stamps_exact_active_owner_subseries_and_preserves_history(self):
        route = reverse("enterprise-workbench-products")
        fields = {"owner": self.owner, "series": "Ribbon", "sub_category": "Velvet Ribbon"}
        first = OwnerSku.objects.create(sku="R1", **fields)
        second = OwnerSku.objects.create(sku="R2", **fields)
        inactive = OwnerSku.objects.create(sku="R3", active=False, **fields)
        other = OwnerSku.objects.create(sku="R4", **{**fields, "owner": self.other_owner})
        sibling = OwnerSku.objects.create(sku="R5", **{**fields, "series": "Trim"})
        OwnerSkuCostEntry.objects.create(sku=first, cost_cny=12, price=30, price_currency="CNY",
                                         request_key=uuid4().hex, payload_digest="a" * 64)
        OwnerSkuCostEntry.objects.create(sku=second, hs_code="111111", cost_cny=10,
                                         request_key=uuid4().hex, payload_digest="b" * 64)
        client, csrf = self.verified_client(self.owner)
        page = client.get(route)
        self.assertContains(page, "建议 5806.32（未确认）")
        self.assertFalse(first.cost_entries.first().hs_code)
        common = {"policy_revision": page.context["enterprise_policy_revision"], "period_market": "US",
                  "period_month": "2026-12"}
        preview = self.post_form(client, route, csrf, {**common, "owner_sku_action": "ledger_groups"})
        group = preview.json()["groups"][0]
        self.assertEqual((group["series"], group["count"], group["blank"]), ("Ribbon", 2, 1))
        patch = {**common, "owner_sku_action": "ledger_hs", "series": "Ribbon", "sub": "Velvet Ribbon",
                 "mode": "blank", "stamp": group["stamp"], "hs_code": "5806.32"}
        self.assertEqual(self.post_form(client, route, csrf, patch).json()["changed"], 1)
        self.assertEqual(first.cost_entries.count(), 2)
        current = first.cost_entries.first()
        self.assertEqual((current.hs_code, current.cost_cny, current.price, current.price_currency),
                         ("5806.32", Decimal(12), Decimal(30), "CNY"))
        self.assertEqual(second.cost_entries.first().hs_code, "111111")
        self.assertEqual(self.post_form(client, route, csrf, {**patch, "mode": "all"}).status_code, 409)
        for sku in (inactive, other, sibling):
            self.assertFalse(sku.cost_entries.exists())

    def test_ledger_patch_requires_csrf_owner_and_strict_fields(self):
        route = reverse("enterprise-workbench-products")
        sku = OwnerSku.objects.create(owner=self.owner, sku="FOREIGN-SKU")
        client, csrf = self.verified_client(self.owner)
        context = client.get(route).context
        row = context["owner_sku_rows"][0]
        payload = {"policy_revision": context["enterprise_policy_revision"],
                   "owner_sku_action": "ledger_cell", "field": "cost_cny", "value": "8.55",
                   "owner_sku_id": sku.pk, "request_key": row["request_key"], "revision": row["revision"],
                   "owner_sku_q": "", "owner_sku_active": "all", "owner_sku_page": "1",
                   "period_market": "", "period_month": "2026-12"}
        self.assertEqual(self.post_form(client, route, "", payload).status_code, 403)
        self.assertEqual(self.post_form(client, route, csrf, {**payload, "field": "owner"}).status_code, 400)
        self.assertEqual(self.post_form(client, route, csrf, {**payload, "value": ""}).status_code, 400)
        self.assertEqual(self.post_form(client, route, csrf, {**payload, "force": "1"}).status_code, 403)
        other, other_csrf = self.verified_client(self.other_owner)
        foreign = {**payload, "policy_revision": other.get(route).context["enterprise_policy_revision"]}
        self.assertEqual(self.post_form(other, route, other_csrf, foreign).status_code, 403)
        self.owner.groups.clear()
        self.assertEqual(self.post_form(client, route, csrf, payload).status_code, 403)
        self.assertFalse(sku.cost_entries.exists())

    def test_owner_csv_import_reads_back_persisted_costs_and_preserves_existing_catalog(self):
        now = timezone.now()
        task = Task.objects.create(title="既有批次哨兵", mode="test", status="completed",
                                   created_at=now, updated_at=now)
        old_product = Product.objects.create(task=task, position=0, sku="UNCHANGED-001",
            name="既有批次商品", category="丝带", material="涤纶", size="38mm", color="红色",
            image_filename="", image_stored_name="", missing_fields=[], created_at=now, updated_at=now)
        before = (Product.objects.count(), old_product.sku, old_product.name, old_product.task_id)
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)
        page = client.get(route)
        self.assertContains(page, 'data-testid="owner-sku-catalog"')
        self.assertContains(page, "既有批次商品")

        content = (
            "SKU,商品名称,售价USD,采购价CNY,头程CNY,佣金%,HS编码,在售\n"
            "OWN-001,Owner-only ribbon,0,12.50,,0,5806.32,是\n"
        ).encode("utf-8-sig")
        import_key = uuid4().hex
        response = client.post(route, {
            "csrfmiddlewaretoken": csrf,
            "owner_sku_action": "import",
            "sku_import_key": import_key,
            "sku_csv": self.csv_upload(content),
        })
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertContains(response, "新增 1")

        sku = OwnerSku.objects.get(owner=self.owner, sku="OWN-001")
        entry = OwnerSkuCostEntry.objects.get(sku=sku)
        self.assertEqual(entry.price, Decimal("0"))
        self.assertEqual(entry.price_currency, "USD")
        self.assertEqual(entry.cost_cny, Decimal("12.50"))
        self.assertIsNone(entry.freight_cny)
        self.assertEqual(entry.commission, Decimal("0"))
        self.assertEqual(entry.hs_code, "5806.32")
        self.assertEqual(OwnerSkuImport.objects.get(owner=self.owner).added, 1)

        replay = client.post(route, {
            "csrfmiddlewaretoken": csrf,
            "owner_sku_action": "import",
            "sku_import_key": import_key,
            "sku_csv": self.csv_upload(content),
        })
        self.assertEqual(replay.status_code, 200, replay.content[:500])
        self.assertContains(replay, "新增 1")
        self.assertEqual(OwnerSku.objects.filter(owner=self.owner).count(), 1)
        self.assertEqual(OwnerSkuCostEntry.objects.filter(sku=sku).count(), 1)

        # A fresh verified session reads the persisted owner records back from PostgreSQL.
        reopened, _ = self.verified_client(self.owner)
        readback = reopened.get(route)
        self.assertContains(readback, "OWN-001")
        self.assertContains(readback, "Owner-only ribbon")
        self.assertContains(readback, "12.500000")
        self.assertContains(readback, "USD")

        old_product.refresh_from_db()
        self.assertEqual((Product.objects.count(), old_product.sku, old_product.name, old_product.task_id), before)

    def test_csv_price_currency_header_reconciles_after_row_parse_only_for_present_amounts(self):
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)

        def import_csv(text):
            return client.post(route, {
                "csrfmiddlewaretoken": csrf,
                "owner_sku_action": "import",
                "sku_import_key": uuid4().hex,
                "sku_csv": self.csv_upload(text.encode("utf-8-sig")),
            })

        # The blank-SKU row contains conflicting values and spans physical lines.
        # It stays skipped; the real row error reports its physical CSV line.
        conflict = import_csv(
            "sku,售价USD,price_currency,name\n"
            ',17,EUR,"ignored\ncontinued"\n'
            "CONFLICT-FORWARD,17,EUR,Conflict\n"
        )
        self.assertEqual(conflict.status_code, 400)
        self.assertContains(conflict, "CSV 第 4 行", status_code=400)
        self.assertContains(conflict, "售价列币种表头冲突", status_code=400)
        self.assertFalse(OwnerSku.objects.filter(owner=self.owner).exists())
        self.assertFalse(OwnerSkuImport.objects.filter(owner=self.owner).exists())

        reverse_conflict = import_csv(
            "sku,price_currency,售价USD\n"
            "CONFLICT-REVERSE,EUR,17\n"
        )
        self.assertEqual(reverse_conflict.status_code, 400)
        self.assertContains(reverse_conflict, "CSV 第 2 行", status_code=400)
        self.assertFalse(OwnerSku.objects.filter(owner=self.owner).exists())

        reverse_order = import_csv(
            "sku,price_currency,售价USD\n"
            "INFER-REVERSE,,17\n"
            "ZERO-REVERSE,USD,0\n"
            "NO-AMOUNT,EUR,\n"
        )
        self.assertEqual(reverse_order.status_code, 200, reverse_order.content[:500])
        expected = {
            "INFER-REVERSE": (Decimal("17"), "USD"),
            "ZERO-REVERSE": (Decimal("0"), "USD"),
            "NO-AMOUNT": (None, "EUR"),
        }
        for sku_code, (price, currency) in expected.items():
            sku = OwnerSku.objects.get(owner=self.owner, sku=sku_code)
            latest = sku.cost_entries.get()
            self.assertEqual(latest.price, price)
            self.assertEqual(latest.price_currency, currency)

        forward_order = import_csv(
            "sku,售价USD,price_currency\n"
            "INFER-FORWARD,17,\n"
        )
        self.assertEqual(forward_order.status_code, 200, forward_order.content[:500])
        inferred = OwnerSku.objects.get(owner=self.owner, sku="INFER-FORWARD").cost_entries.get()
        self.assertEqual((inferred.price, inferred.price_currency), (Decimal("17"), "USD"))

        legacy = import_csv(
            "sku,price,price_currency\n"
            "LEGACY-EUR,17,EUR\n"
            "BLANK-PRICE-EUR,25,EUR\n"
        )
        self.assertEqual(legacy.status_code, 200, legacy.content[:500])
        legacy_entry = OwnerSku.objects.get(owner=self.owner, sku="LEGACY-EUR").cost_entries.get()
        self.assertEqual((legacy_entry.price, legacy_entry.price_currency), (Decimal("17"), "EUR"))

        blank_price = import_csv(
            "sku,售价USD,price_currency\n"
            "BLANK-PRICE-EUR,,\n"
        )
        self.assertEqual(blank_price.status_code, 200, blank_price.content[:500])
        blank_latest = OwnerSku.objects.get(owner=self.owner, sku="BLANK-PRICE-EUR").cost_entries.order_by(
            "-created_at", "-id").first()
        self.assertEqual(blank_latest.price, Decimal("25"))
        self.assertEqual(blank_latest.price_currency, "EUR")

    def test_new_variant_identity_normalizes_width_and_never_overwrites_the_base(self):
        client, csrf = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        self.assertContains(client.get(route), "按带宽和色号生成子码")
        base = OwnerSku.objects.create(owner=self.owner, sku="RLX2610", name="原款")
        def create(**changes):
            data = dict(owner_sku_action="save", request_key=uuid4().hex, sku="rlx2610", active="yes",
                        name="模拟", variant_mm="63", variant_color="r01", variant_process="")
            return self.post_form(client, route, csrf, dict(data, **changes))
        key = uuid4().hex
        for _ in range(2):
            self.assertContains(create(request_key=key), "本款编号为 RLX2610-W63-CR01")
        self.assertContains(create(variant_mm="063.00", variant_color="Ｒ01"), "同编码", status_code=400)
        self.assertContains(create(variant_mm="50"), "RLX2610-W50-CR01")
        self.assertContains(create(variant_color="02", variant_process="植绒"), "RLX2610-W63-C02-P植绒")
        self.assertContains(create(variant_color=""), "请填写色号", status_code=400)
        self.assertContains(create(variant_mm="6.3cm"), "按毫米", status_code=400)
        self.assertContains(create(owner_sku_id=base.pk), "只在登记新商品", status_code=400)
        base.refresh_from_db()
        self.assertEqual((base.name, base.sku), ("原款", "RLX2610"))
        self.assertEqual(OwnerSku.objects.filter(owner=self.owner).count(), 4)

    def test_manual_edit_appends_cost_snapshot_and_blank_never_overwrites_zero_or_value(self):
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)
        key = uuid4().hex
        created = self.post_form(client, route, csrf, {
                "owner_sku_action": "save", "request_key": key, "sku": "MANUAL-01",
                "name": "Manual SKU", "series": "Ribbon", "sub_category": "", "size": "38mm",
                "material": "Polyester", "active": "yes", "price": "25", "price_currency": "USD",
                "cost_cny": "0", "freight_cny": "2.5", "units": "", "commission": "15%", "hs_code": "",
        })
        self.assertEqual(created.status_code, 200, created.content.decode("utf-8"))
        sku = OwnerSku.objects.get(owner=self.owner, sku="MANUAL-01")
        first = sku.cost_entries.get()
        self.assertEqual(first.price, Decimal("25"))
        self.assertEqual(first.cost_cny, Decimal("0"))
        self.assertEqual(first.commission, Decimal("0.15"))
        self.assertIsNone(first.units)
        with self.assertRaises(ValidationError):
            first.save()
        with self.assertRaises(ValidationError):
            sku.cost_entries.filter(pk=first.pk).update(price=Decimal("99"))

        edited = self.post_form(client, route, csrf, {
            "owner_sku_action": "save", "owner_sku_id": sku.pk, "request_key": uuid4().hex,
            "sku": "MANUAL-01", "name": "Edited SKU", "series": "Ribbon", "sub_category": "",
            "size": "38mm", "material": "Polyester", "active": "yes", "price": "",
            "price_currency": "", "cost_cny": "0", "freight_cny": "", "units": "",
            "commission": "", "hs_code": "",
        })
        self.assertEqual(edited.status_code, 200, edited.content[:500])
        sku.refresh_from_db()
        latest = sku.cost_entries.order_by("-created_at", "-id").first()
        self.assertEqual(sku.name, "Edited SKU")
        self.assertEqual(sku.cost_entries.count(), 2)
        self.assertEqual(latest.price, Decimal("25"))
        self.assertEqual(latest.price_currency, "USD")
        self.assertEqual(latest.cost_cny, Decimal("0"))
        self.assertEqual(latest.freight_cny, Decimal("2.5"))
        self.assertEqual(latest.commission, Decimal("0.15"))

    def test_rebate_pair_validation_zero_snapshot_carry_forward_and_legacy_replay(self):
        normalized_zero = _normalize_cost_patch({"export_rebate_basis_cny": 0,
                                                 "export_rebate_rate": Decimal("0")})
        self.assertEqual(normalized_zero["export_rebate_basis_cny"], Decimal("0"))
        self.assertEqual(normalized_zero["export_rebate_rate"], Decimal("0"))
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)
        key = uuid4().hex
        legacy_payload = {
            "owner_sku_action": "save", "request_key": key, "sku": "REBATE-01",
            "name": "", "series": "", "sub_category": "", "size": "", "material": "",
            "active": "yes", "price": "25", "price_currency": "USD", "cost_cny": "10",
            "freight_cny": "2", "units": "", "commission": "15%", "hs_code": "",
        }
        created = self.post_form(client, route, csrf, legacy_payload)
        self.assertEqual(created.status_code, 200, created.content[:500])
        sku = OwnerSku.objects.get(owner=self.owner, sku="REBATE-01")
        legacy_entry = sku.cost_entries.get()
        self.assertIsNone(legacy_entry.export_rebate_basis_cny)
        self.assertIsNone(legacy_entry.export_rebate_rate)

        replay = self.post_form(client, route, csrf, {**legacy_payload,
            "export_rebate_basis_cny": "", "export_rebate_rate": ""})
        self.assertEqual(replay.status_code, 200, replay.content[:500])
        self.assertEqual(sku.cost_entries.count(), 1)

        partial = self.post_form(client, route, csrf, {**legacy_payload, "owner_sku_id": sku.pk,
            "request_key": uuid4().hex,
            "price": "", "export_rebate_basis_cny": "100", "export_rebate_rate": ""})
        self.assertEqual(partial.status_code, 400)
        self.assertContains(partial, "同时填写", status_code=400)
        self.assertEqual(sku.cost_entries.count(), 1)

        entered = self.post_form(client, route, csrf, {**legacy_payload, "owner_sku_id": sku.pk,
            "request_key": uuid4().hex,
            "price": "", "export_rebate_basis_cny": "100", "export_rebate_rate": "0"})
        self.assertEqual(entered.status_code, 200, entered.content[:500])
        zero = sku.cost_entries.order_by("-created_at", "-id").first()
        self.assertEqual(zero.export_rebate_basis_cny, Decimal("100"))
        self.assertEqual(zero.export_rebate_rate, Decimal("0"))

        updated = self.post_form(client, route, csrf, {**legacy_payload, "owner_sku_id": sku.pk,
            "request_key": uuid4().hex,
            "price": "30", "export_rebate_basis_cny": "", "export_rebate_rate": ""})
        self.assertEqual(updated.status_code, 200, updated.content[:500])
        latest = sku.cost_entries.order_by("-created_at", "-id").first()
        self.assertEqual(latest.price, Decimal("30"))
        self.assertEqual(latest.export_rebate_basis_cny, Decimal("100"))
        self.assertEqual(latest.export_rebate_rate, Decimal("0"))

    def test_invalid_csv_is_atomic_and_other_owner_and_registrar_cannot_read_or_write(self):
        route = reverse("enterprise-workbench-products")
        owner, csrf = self.verified_client(self.owner)
        invalid = (
            "SKU,商品名称,采购价CNY\n"
            "ATOMIC-001,Would be rejected,2.5\n"
            "ATOMIC-002,Bad number,not-a-number\n"
        ).encode("utf-8-sig")
        rejected = owner.post(route, {
            "csrfmiddlewaretoken": csrf, "owner_sku_action": "import",
            "sku_import_key": uuid4().hex, "sku_csv": self.csv_upload(invalid),
        })
        self.assertEqual(rejected.status_code, 400)
        self.assertFalse(OwnerSku.objects.filter(owner=self.owner, sku__startswith="ATOMIC-").exists())
        self.assertFalse(OwnerSkuImport.objects.filter(owner=self.owner).exists())

        owned = OwnerSku.objects.create(owner=self.owner, sku="PRIVATE-OWNER-ONLY", name="Private")
        other, other_csrf = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(route), "PRIVATE-OWNER-ONLY")
        denied = self.post_form(other, route, other_csrf, {"owner_sku_action": "save", "request_key": uuid4().hex,
            "owner_sku_id": owned.pk, "sku": owned.sku, "name": "Changed by other owner", "series": "",
            "sub_category": "", "size": "", "material": "", "active": "yes",
        })
        self.assertEqual(denied.status_code, 400)
        owned.refresh_from_db()
        self.assertEqual(owned.name, "Private")

        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(route).status_code, 403)
        registrar_post = registrar.post(route, {
            "csrfmiddlewaretoken": "fixture-token", "owner_sku_action": "save", "request_key": uuid4().hex,
            "sku": "REGISTRAR-SHOULD-FAIL", "name": "No access", "series": "", "sub_category": "",
            "size": "", "material": "", "active": "yes",
        }, content_type="application/x-www-form-urlencoded")
        self.assertEqual(registrar_post.status_code, 403)
        self.assertFalse(OwnerSku.objects.filter(owner=self.registrar, sku="REGISTRAR-SHOULD-FAIL").exists())

    def test_owner_catalog_search_finds_and_edits_inactive_rows_beyond_first_200(self):
        rows = [OwnerSku(owner=self.owner, sku=f"SKU-{index:03d}", name=f"Catalog item {index}")
                for index in range(220)]
        rows.append(OwnerSku(owner=self.owner, sku="TARGET-220", name="Owner target", active=False))
        OwnerSku.objects.bulk_create(rows)
        other_duplicate = OwnerSku.objects.create(owner=self.other_owner, sku="TARGET-220",
                                                   name="Other owner's private SKU")
        route = reverse("enterprise-workbench-products")
        client, csrf = self.verified_client(self.owner)

        # The target sorts after the former 200-row cap. Search is SQL-filtered and owner-scoped.
        page = client.get(route, {"owner_sku_q": "TARGET-220", "owner_sku_active": "inactive"})
        self.assertEqual(page.status_code, 200, page.content[:500])
        self.assertContains(page, "Owner target")
        self.assertNotContains(page, "Other")
        self.assertEqual([row["sku"].pk for row in page.context["owner_sku_rows"]],
                         [OwnerSku.objects.get(owner=self.owner, sku="TARGET-220").pk])
        self.assertEqual(page.context["owner_sku_page"].paginator.count, 1)

        edit_row = page.context["owner_sku_rows"][0]
        edited = self.post_form(client, route, csrf, {
            "owner_sku_action": "save", "owner_sku_id": edit_row["sku"].pk,
            "request_key": edit_row["request_key"], "sku": "TARGET-220", "name": "Owner target edited",
            "series": "", "sub_category": "", "size": "", "material": "", "active": "no",
            "owner_sku_q": "TARGET-220", "owner_sku_active": "inactive", "owner_sku_page": "1",
        })
        self.assertEqual(edited.status_code, 200, edited.content[:500])
        self.assertContains(edited, "Owner target edited")
        self.assertNotContains(edited, "Other")
        other_duplicate.refresh_from_db()
        self.assertEqual(other_duplicate.name, "Other owner's private SKU")

        active_only = client.get(route, {"owner_sku_q": "TARGET-220", "owner_sku_active": "active"})
        self.assertEqual(active_only.status_code, 200, active_only.content[:500])
        self.assertEqual(active_only.context["owner_sku_page"].paginator.count, 0)

    def test_owner_catalog_page_links_preserve_search_status_and_product_filters(self):
        OwnerSku.objects.bulk_create([
            OwnerSku(owner=self.owner, sku=f"PAGE-{index:03d}", name=f"Page item {index}")
            for index in range(30)
        ])
        client, _ = self.verified_client(self.owner)
        route = reverse("enterprise-workbench-products")
        page = client.get(route, {"owner_sku_q": "PAGE", "owner_sku_active": "active",
                                  "q": "product-query", "state": "draft", "page": "1"})
        self.assertEqual(page.status_code, 200, page.content[:500])
        self.assertContains(page, "owner_sku_page=2")
        self.assertContains(page, "owner_sku_q=PAGE")
        self.assertContains(page, "owner_sku_active=active")
        self.assertContains(page, "q=product-query")
        self.assertContains(page, "state=draft")
        next_page = client.get(route, {"owner_sku_q": "PAGE", "owner_sku_active": "active",
                                       "owner_sku_page": "2", "q": "product-query",
                                       "state": "draft", "page": "1"})
        self.assertEqual(next_page.status_code, 200, next_page.content[:500])
        self.assertEqual(next_page.context["owner_sku_page"].number, 2)
        sku = OwnerSku.objects.get(owner=self.owner, sku="PAGE-025")
        self.assertContains(next_page, f'<option value="{sku.pk}">PAGE-025 · Page item 25</option>', html=True)
        self.assertNotContains(next_page, "PAGE-000")
