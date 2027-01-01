from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.test import RequestFactory, TestCase
from django.urls import reverse

from workbench.models import IntakeCandidate, IntakeMappingRevision, IntakeSourceVersion, WorkbookSnapshot
from workbench.erpnext.client import ErpNextClient, ErpNextConfig

from enterprise_portal.email_login import VERIFIED, fingerprint
from enterprise_portal.models import TradeOrder, TradeStep, WebsiteNotice
from enterprise_portal.policy import permission_rows


class MobileOrderPortalTests(TestCase):
    def setUp(self):
        WebsiteNotice.objects.get_or_create(pk=1)
        self.business = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_business_data")
        self.customer = Permission.objects.get(content_type__app_label="workbench", codename="view_customer")
        self.customer_events = Permission.objects.get(content_type__app_label="workbench", codename="view_customerevent")
        self.server_ops = Permission.objects.get(content_type__app_label="enterprise_portal", codename="use_server_operations")

    def make_user(self, username, permissions=(), groups=()):
        user = User.objects.create_user(username=username, password="test-password", email=f"{username}@example.test")
        if permissions:
            user.user_permissions.add(*permissions)
        for name in groups:
            group, _ = Group.objects.get_or_create(name=name)
            user.groups.add(group)
        return user

    def log_in_verified(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[VERIFIED] = fingerprint(user)
        session.save()

    def add_order_source(self, order_key):
        digest = "a" * 64
        source = IntakeSourceVersion.objects.create(
            sha256=digest, storage_key="synthetic-mobile-order", original_name="synthetic.csv",
            byte_size=1, mime_type="text/csv",
        )
        snapshot = WorkbookSnapshot.objects.create(
            source=source, parser_version="synthetic-test", status="ready", sheet_count=1, cell_count=1,
        )
        mapping = IntakeMappingRevision.objects.create(
            snapshot=snapshot, source_sha256=digest, candidate_type="commercial_source", schema_version=1,
            revision=1, mapping={}, mapping_sha256="b" * 64, idempotency_key="synthetic-mobile-order-mapping",
        )
        fields = {
            "document_reference": ("text", order_key),
            "party_text": ("text", "合成客户"),
            "item_description": ("text", "合成商品"),
            "quantity": ("decimal", "12"),
            "unit": ("text", "件"),
            "unit_price": ("decimal", "21.50"),
            "currency": ("text", "CNY"),
        }
        IntakeCandidate.objects.create(
            mapping_revision=mapping, source_sha256=digest, candidate_type="commercial_source", schema_version=1,
            status="unconfirmed", typed_payload={"fields": {
                name: [{"state": "present", "type": value_type, "value": value}]
                for name, (value_type, value) in fields.items()
            }}, provenance={}, idempotency_key="synthetic-mobile-order-candidate",
        )

    def order_owner(self, username):
        owner_read = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry")
        return self.make_user(username, [self.business, owner_read], groups=["企业老板"])

    def lookup(self, number, **headers):
        with patch("workbench.orders_api._client_from_settings", return_value=None):
            return self.client.get(reverse("enterprise-orders-api"), {"order_key": number}, **headers)

    def test_missing_import_discovers_fresh_local_order_without_creating_or_merging(self):
        owner = self.order_owner("lookup-owner")
        self.log_in_verified(owner)
        key = "QA-X1242-UI-01"
        ops = reverse("enterprise-trade-operations")
        before = self.lookup(key).json()
        self.assertNotIn("local_order_url", before)
        self.assertFalse(TradeOrder.objects.exists())
        created = self.client.post(ops, {
            "number": key, "customer": "本机测试客户", "due": "2027-02-01", "currency": "CNY",
        })
        self.assertEqual(created.status_code, 302)
        order = TradeOrder.objects.get(owner=owner, number=key)
        response = self.lookup(key)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        body = response.json()
        url = body.pop("local_order_url")
        self.assertEqual(url, f"{ops}?order={order.pk}")
        self.assertEqual(body, before)
        self.assertEqual(body["order"]["match_status"], "missing")
        self.assertEqual(body["order"]["candidates"], [])
        self.assertNotContains(response, "本机测试客户")
        detail = self.client.get(url, follow=True)
        self.assertContains(detail, key)
        self.assertContains(detail, "本机测试客户")
        self.assertEqual(detail.context["order"].pk, order.pk)
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertFalse(TradeStep.objects.exists())
        self.assertFalse(IntakeCandidate.objects.exists())

    def test_import_wins_even_when_a_local_order_has_the_same_number(self):
        owner = self.order_owner("lookup-import")
        self.log_in_verified(owner)
        key = "IMPORT-01"
        self.add_order_source(key)
        before = self.lookup(key).json()
        self.assertEqual(before["order"]["match_status"], "exact_match")
        self.assertNotIn("local_order_url", before)
        TradeOrder.objects.create(owner=owner, number=key, customer="另一客户", due="2027-02-01", currency="CNY")
        with patch.object(TradeOrder.objects, "filter", side_effect=AssertionError("unexpected fallback")):
            self.assertEqual(self.lookup(key).json(), before)

    def test_local_discovery_is_owner_exact_and_never_a_desktop_or_cross_site_hint(self):
        from workbench.orders_api import order_followup

        key = "A&B/01"
        owner = self.order_owner("lookup-first")
        other = self.order_owner("lookup-other")
        self.log_in_verified(owner)
        foreign = TradeOrder.objects.create(owner=other, number=key, customer="隔离客户", due="2027-02-01", currency="CNY")
        self.assertNotIn("local_order_url", self.lookup(key).json())
        own = TradeOrder.objects.create(owner=owner, number=key, customer="本机客户", due="2027-02-01", currency="CNY")
        response = self.lookup(key)
        self.assertEqual(response.json()["local_order_url"], f"{reverse('enterprise-trade-operations')}?order={own.pk}")
        self.assertNotContains(response, str(foreign.pk))
        for wrong in ("A&B", "a&b/01", "本机客户"):
            self.assertNotIn("local_order_url", self.lookup(wrong).json())
        for invalid in ("", " " + key, [key, key]):
            self.assertEqual(self.lookup(invalid).status_code, 422)
        for site in ("same-site", "cross-site"):
            self.assertNotIn("local_order_url", self.lookup(key, HTTP_SEC_FETCH_SITE=site).json())
        with patch("workbench.orders_api._client_from_settings", return_value=None):
            desktop = order_followup(RequestFactory().get("/api/orders", {"order_key": key}))
        self.assertNotIn(b"local_order_url", desktop.content)
        self.log_in_verified(other)
        self.assertEqual(self.client.get(response.json()["local_order_url"]).status_code, 404)

    def test_local_order_miss_cannot_bypass_revoked_or_unverified_access(self):
        owner = self.order_owner("lookup-revoke")
        key = "READ-ONLY"
        TradeOrder.objects.create(owner=owner, number=key, customer="隔离客户", due="2027-02-01", currency="CNY")
        self.log_in_verified(owner)
        url = self.lookup(key).json()["local_order_url"]
        owner.groups.clear()
        with patch.object(TradeOrder.objects, "filter", side_effect=AssertionError("unauthorized lookup")):
            self.assertEqual(self.lookup(key).status_code, 403)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.client.logout()
            self.assertEqual(self.lookup(key).status_code, 401)

    def test_home_link_and_exact_order_query_use_existing_read_contract(self):
        owner_read = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry")
        user = self.make_user("mobile-owner", [self.business, owner_read], groups=["企业老板"])
        self.log_in_verified(user)
        self.add_order_source("MO-SYNTH-001")

        home = self.client.get("/enterprise/")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'href="/enterprise/business/orders/"')
        self.assertEqual(self.client.get("/enterprise/business/products/").status_code, 200)
        self.assertEqual(self.client.get("/enterprise/business/customers/").status_code, 200)
        self.assertEqual(self.client.get("/enterprise/business/quotations/").status_code, 200)
        page = self.client.get("/enterprise/business/orders/", {"order_key": "MO-SYNTH-001"})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Cache-Control"], "max-age=0, no-cache, no-store, must-revalidate, private")
        self.assertContains(page, "查找一笔订单")

        with patch("workbench.orders_api._client_from_settings", return_value=None) as external_client:
            response = self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"})
        external_client.assert_called_once_with()
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["order"]["order_key"], "MO-SYNTH-001")
        self.assertEqual(body["order"]["match_status"], "exact_match")
        self.assertEqual(body["order"]["inquiries"][0]["party"], "合成客户")
        self.assertEqual(body["order"]["inquiries"][0]["item_description"], "合成商品")
        self.assertEqual(body["order"]["inquiries"][0]["unit_price"], "21.50")
        self.assertEqual(body["order"]["erpnext"]["status"], "not_configured")

        user.groups.clear()
        self.assertEqual(self.client.get("/enterprise/business/orders/").status_code, 403)
        self.assertEqual(self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"}).status_code, 403)

    def test_business_and_quotation_permissions_without_owner_role_cannot_read_orders(self):
        user = self.make_user("business-and-quote", [self.business, self.customer, self.customer_events])
        self.log_in_verified(user)
        home = self.client.get("/enterprise/")
        self.assertNotContains(home, 'href="/enterprise/business/orders/"')
        self.assertEqual(self.client.get("/enterprise/business/orders/").status_code, 403)
        self.assertEqual(self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"}).status_code, 403)

    def test_erpnext_status_uses_only_verified_owner_and_emits_safe_connection_states(self):
        endpoint = "/enterprise/workbench/panes/erpnext-status/"
        owner_read = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry")
        owner = self.make_user("erp-owner", [self.business, owner_read], groups=["企业老板"])
        member = self.make_user("erp-member", [self.business, self.server_ops])
        registrar = self.make_user("erp-registrar", [self.business, owner_read], groups=["工厂登记员"])
        for user, can_read in ((owner, True), (member, False), (registrar, False)):
            row = next(row for row in permission_rows(user) if row["key"] == "erpnext_status")
            self.assertEqual(row["label"], "ERPNext 连接状态")
            self.assertIs(row["read"], can_read)
            self.assertIs(row["write"], False)
        with patch("workbench.erpnext.api.connection_status") as check:
            self.assertEqual(self.client.get(endpoint).status_code, 401)
            self.client.force_login(owner)
            self.assertEqual(self.client.get(endpoint).status_code, 401)
            self.log_in_verified(member)
            self.assertEqual(self.client.get(endpoint).status_code, 403)
            self.log_in_verified(registrar)
            self.assertEqual(self.client.get(endpoint).status_code, 403)
            self.log_in_verified(owner)
            self.assertEqual(self.client.get(endpoint, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
            self.assertEqual(self.client.get(endpoint, {"url": "https://outside.example.test"}).status_code, 400)
            self.assertEqual(self.client.post(endpoint).status_code, 400)
            check.assert_not_called()

        without_configuration = {
            "TRADELOOM_PACKAGED_ERPNEXT_CONFIG_STATUS": "not_configured",
            "TRADELOOM_ERPNEXT_BASE_URL": "", "TRADELOOM_ERPNEXT_INSTANCE_ID": "",
            "TRADELOOM_ERPNEXT_API_KEY": "", "TRADELOOM_ERPNEXT_API_SECRET": "",
        }
        with self.settings(**without_configuration):
            response = self.client.get(endpoint)
            self.assertContains(response, 'data-state="not_configured"')
            self.assertContains(response, "检查连接")
            self.assertIn("no-store", response["Cache-Control"])
            with self.settings(TRADELOOM_ERPNEXT_BASE_URL="https://erp.example.test"):
                self.assertContains(self.client.get(endpoint), 'data-state="invalid_configuration"')

            calls = []
            config = ErpNextConfig("https://erp.example.test", "fixture", "test-key", "test-secret")

            def transport(method, url, _headers, _body, timeout):
                calls.append((method, url, timeout))
                if len(calls) == 1:
                    return 200, {"content-type": "application/json"}, b'{"message":"synthetic-upstream-user"}'
                raise TimeoutError("synthetic-upstream-body")

            adapter = ErpNextClient(config, transport=transport)
            with patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
                for state in ("connected", "unavailable"):
                    response = self.client.get(endpoint)
                    self.assertContains(response, f'data-state="{state}"')
                    for private in ("erp.example.test", "synthetic-upstream-user", "synthetic-upstream-body", "test-secret"):
                        self.assertNotContains(response, private)
            self.assertEqual(calls, [("GET", "https://erp.example.test/api/method/frappe.auth.get_logged_user", 10.0)] * 2)

        owner.groups.clear()
        with patch("workbench.erpnext.api.connection_status") as check:
            self.assertEqual(self.client.get(endpoint).status_code, 403)
            check.assert_not_called()

    def test_embedded_order_panel_uses_original_layout_and_enterprise_endpoints(self):
        owner_read = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry")
        owner = self.make_user("pane-order-owner", [self.business, owner_read], groups=["企业老板"])
        path = "/enterprise/workbench/panes/orders/"
        self.client.force_login(owner)
        self.assertRedirects(self.client.get(path), "/accounts/login/?next=/enterprise/workbench/panes/orders/")

        self.log_in_verified(owner)
        response = self.client.get(path, {"order_key": "SYNTH-001"})
        self.assertTemplateUsed(response, "workbench/orders.html")
        self.assertContains(response, 'data-business-embed="true"')
        self.assertContains(response, 'data-api-url="/enterprise/business/api/orders"')
        self.assertContains(response, f'data-history-path="{path}"')
        self.assertContains(response, 'src="/static/workbench/orders.js"')
        self.assertNotContains(response, 'data-testid="main-nav"')
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(self.client.get("/api/orders", {"order_key": "SYNTH-001"}).status_code, 404)
        self.assertEqual(self.client.post(path).status_code, 405)

        registrar = self.make_user("pane-order-factory", [self.business, owner_read], groups=["工厂登记员"])
        self.log_in_verified(registrar)
        self.assertEqual(self.client.get(path).status_code, 403)

    def test_factory_registrar_is_denied_even_with_direct_business_grants(self):
        user = self.make_user(
            "factory-user", [self.business, self.customer, self.customer_events], groups=["工厂登记员"],
        )
        self.log_in_verified(user)
        self.assertEqual(self.client.get("/enterprise/business/orders/").status_code, 403)
        response = self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error_code"], "permission_denied")

    def test_operations_role_and_unverified_session_are_denied(self):
        operator = self.make_user(
            "mobile-operator", [self.business, self.customer, self.customer_events, self.server_ops],
        )
        self.log_in_verified(operator)
        self.assertEqual(self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"}).status_code, 403)

        member = self.make_user("unverified-member", [self.business, self.customer, self.customer_events])
        self.client.force_login(member)
        response = self.client.get("/enterprise/business/api/orders", {"order_key": "MO-SYNTH-001"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error_code"], "enterprise_session_required")

    def test_direct_page_url_requires_login(self):
        response = self.client.get("/enterprise/business/orders/?order_key=MO-SYNTH-001")
        self.assertEqual(response.status_code, 302)
        self.assertIn("next=%2Fenterprise%2Fbusiness%2Forders%2F%3Forder_key%3DMO-SYNTH-001", response.url)
