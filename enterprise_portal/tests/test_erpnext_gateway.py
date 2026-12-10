import json
from types import SimpleNamespace
from unittest.mock import patch

from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve
from django.urls.exceptions import Resolver404

from enterprise_portal import erpnext_gateway
from workbench.erpnext.client import ErpNextClient, ErpNextConfig


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class EnterpriseErpNextGatewayTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.anonymous = SimpleNamespace(is_authenticated=False, is_active=False, owner=False, verified=False)
        self.registrar = SimpleNamespace(is_authenticated=True, is_active=True, owner=False, verified=True)
        self.owner = SimpleNamespace(is_authenticated=True, is_active=True, owner=True, verified=True)

    def request(self, method, path, user, **kwargs):
        request = getattr(self.factory, method)(path, **kwargs)
        request.user = user
        return request

    def auth_patches(self):
        return (
            patch("enterprise_portal.erpnext_gateway.is_verified_enterprise_session",
                  side_effect=lambda request: request.user.verified),
            patch("enterprise_portal.erpnext_gateway.is_enterprise_owner",
                  side_effect=lambda user: user.owner),
        )

    def test_stock_entry_reads_are_fixed_to_stock_entry_and_verified_owner(self):
        calls = []

        def fixture_transport(method, url, _headers, body, _timeout):
            calls.append((method, url, body))
            return 200, {"content-type": "application/json"}, json.dumps({"data": [{
                "name": "STE-SYNTH-1", "purpose": "Material Transfer", "company": "Fixture Co",
                "posting_date": "2026-12-10", "stock_entry_type": "Material Transfer",
                "from_warehouse": "Stores - FIX", "to_warehouse": "WIP - FIX", "private_note": "drop",
            }]}).encode()

        adapter = ErpNextClient(ErpNextConfig(
            "https://erp.example.test", "fixture-only", "synthetic-key", "synthetic-secret",
        ), transport=fixture_transport)
        with self.auth_patches()[0] as verified, self.auth_patches()[1] as owner, \
             patch("workbench.erpnext.api._client_from_settings", return_value=adapter):
            for user, expected in ((self.anonymous, 401), (self.registrar, 403)):
                response = erpnext_gateway.records(self.request("get", "/enterprise/business/api/erpnext/records?doctype=Stock+Entry", user))
                self.assertEqual(response.status_code, expected)
            response = erpnext_gateway.records(self.request(
                "get", "/enterprise/business/api/erpnext/records?doctype=Stock+Entry", self.owner,
            ))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(json.loads(response.content)["records"][0]["data"], {
                "name": "STE-SYNTH-1", "purpose": "Material Transfer", "company": "Fixture Co",
                "posting_date": "2026-12-10", "stock_entry_type": "Material Transfer",
                "from_warehouse": "Stores - FIX", "to_warehouse": "WIP - FIX",
            })
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertEqual(erpnext_gateway.records(self.request(
                "get", "/enterprise/business/api/erpnext/records?doctype=Item", self.owner,
            )).status_code, 422)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "GET")
        self.assertIn("/api/resource/Stock%20Entry", calls[0][1])
        self.assertNotIn("private_note", calls[0][1])

    def test_purchase_order_draft_calls_use_verified_owner_enterprise_gate(self):
        body = {"idempotency_key": "synthetic-operation", "payload": {"supplier": "SYNTH-SUPPLIER"}}
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.erpnext_gateway.erpnext_api.po_drafts") as create, \
             patch("enterprise_portal.erpnext_gateway.erpnext_api.po_draft_operation") as operation:
            create.return_value = JsonResponse({"ok": True, "doctype": "Purchase Order"}, status=201)
            operation.return_value = JsonResponse({"ok": True, "operation_id": "a" * 32})
            anon = erpnext_gateway.po_drafts(self.request(
                "post", "/enterprise/business/api/erpnext/po-drafts", self.anonymous,
                data=json.dumps(body), content_type="application/json",
            ))
            registrar = erpnext_gateway.po_drafts(self.request(
                "post", "/enterprise/business/api/erpnext/po-drafts", self.registrar,
                data=json.dumps(body), content_type="application/json",
            ))
            created = erpnext_gateway.po_drafts(self.request(
                "post", "/enterprise/business/api/erpnext/po-drafts", self.owner,
                data=json.dumps(body), content_type="application/json",
            ))
            read = erpnext_gateway.po_draft_operation(self.request(
                "get", "/enterprise/business/api/erpnext/po-drafts/" + "a" * 32, self.owner,
            ), "a" * 32)

        self.assertEqual(anon.status_code, 401)
        self.assertEqual(registrar.status_code, 403)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(json.loads(created.content)["doctype"], "Purchase Order")
        self.assertIn("no-store", created["Cache-Control"])
        self.assertEqual(read.status_code, 200)
        create.assert_called_once()
        operation.assert_called_once()

    def test_old_unauthenticated_po_routes_are_removed_from_both_urlconfs(self):
        for path in ("/api/erpnext/po-drafts", "/api/erpnext/po-drafts/" + "a" * 32):
            with self.subTest(path=path), self.assertRaises(Resolver404):
                resolve(path, urlconf="config.enterprise_urls")

    def test_cross_site_requests_and_wrong_methods_do_not_reach_adapter(self):
        request = self.request("get", "/enterprise/business/api/erpnext/records?doctype=Stock+Entry", self.owner,
                               HTTP_SEC_FETCH_SITE="cross-site")
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.erpnext_gateway.erpnext_api.records") as read:
            self.assertEqual(erpnext_gateway.records(request).status_code, 403)
            self.assertEqual(erpnext_gateway.po_drafts(self.request("get", "/enterprise/business/api/erpnext/po-drafts", self.owner)).status_code, 405)
        read.assert_not_called()
