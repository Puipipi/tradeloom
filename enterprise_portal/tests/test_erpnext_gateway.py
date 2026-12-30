import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import resolve
from django.urls.exceptions import Resolver404

from enterprise_portal import erpnext_gateway
from workbench.erpnext.client import ErpNextClient, ErpNextConfig
from workbench.models import ErpNextDraftOperation
from enterprise_portal.email_login import VERIFIED, fingerprint


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class EnterpriseErpNextGatewayTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.anonymous = SimpleNamespace(is_authenticated=False, is_active=False, owner=False, verified=False)
        self.registrar = SimpleNamespace(pk=2, is_authenticated=True, is_active=True, owner=False, verified=True)
        self.owner = SimpleNamespace(pk=1, is_authenticated=True, is_active=True, owner=True, verified=True)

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
        self.assertEqual(create.call_args.kwargs, {"owner_id": self.owner.pk})
        operation.assert_called_once()
        self.assertEqual(operation.call_args.kwargs, {"owner_id": self.owner.pk})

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


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class EnterprisePurchaseOrderOwnershipTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner_a = User.objects.create_superuser("owner-a", "a@example.test", "test-only")
        self.owner_b = User.objects.create_superuser("owner-b", "b@example.test", "test-only")
        self.clients = {self.owner_a.pk: Client(), self.owner_b.pk: Client()}
        for user, client in ((self.owner_a, self.clients[self.owner_a.pk]),
                             (self.owner_b, self.clients[self.owner_b.pk])):
            client.force_login(user)
            session = client.session
            session[VERIFIED] = fingerprint(user)
            session.save()
        self.erp_calls = []
        self.remote_docs = {}

        def fixture_transport(method, url, _headers, body, _timeout):
            name = unquote(url.rsplit("/", 1)[-1])
            self.erp_calls.append((method, url, body))
            if method == "POST":
                payload = json.loads(body)
                remote_name = f"PO-SYNTH-{len(self.remote_docs) + 1}"
                data = {
                    "doctype": "Purchase Order", "name": remote_name,
                    "modified": "2026-12-12 12:00:00.000000", "docstatus": 0,
                    **payload,
                    "grand_total": 10,
                    "items": [{**payload["items"][0], "amount": 10}],
                }
                self.remote_docs[remote_name] = data
                return 200, {"content-type": "application/json"}, json.dumps({"data": data}).encode()
            if method == "GET":
                return 200, {"content-type": "application/json"}, json.dumps({"data": self.remote_docs[name]}).encode()
            if method == "PUT":
                update = json.loads(body)
                if update.get("modified") != self.remote_docs[name]["modified"]:
                    return 409, {"content-type": "application/json"}, b'{"exc_type":"TimestampMismatchError"}'
                self.remote_docs[name].update(update)
                self.remote_docs[name]["modified"] = "2026-12-12 12:30:00.000000"
                return 200, {"content-type": "application/json"}, json.dumps({"data": self.remote_docs[name]}).encode()
            raise AssertionError(f"unexpected synthetic ERP method: {method}")

        self.adapter = ErpNextClient(ErpNextConfig(
            "https://erp.example.test", "fixture-only", "synthetic-key", "synthetic-secret",
        ), transport=fixture_transport)

    @staticmethod
    def payload(supplier="SYNTH-SUPPLIER"):
        return {
            "supplier": supplier,
            "company": "Synthetic Company",
            "items": [{"item_code": "SYNTH-ITEM", "qty": "1", "rate": "10", "uom": "Nos"}],
        }

    def request(self, client, method, path, body=None):
        kwargs = {}
        if body is not None:
            kwargs.update(data=json.dumps(body), content_type="application/json")
        with patch("workbench.erpnext.api._client_from_settings", return_value=self.adapter):
            return getattr(client, method)(path, **kwargs)

    def test_invalid_purchase_schedule_never_reaches_adapter(self):
        url = "/enterprise/business/api/erpnext/po-drafts"
        for header, line in [("2026-04-01", None), (None, "2026-04-01"), ("2026-04-05", "2026-04-03")]:
            payload = {**self.payload(), "transaction_date": "2026-04-02", "schedule_date": header}
            payload["items"][0]["schedule_date"] = line
            response = self.request(self.clients[self.owner_a.pk], "post", url,
                                    {"idempotency_key": "bad-date", "payload": payload})
            self.assertEqual(response.status_code, 422)
        self.assertFalse(self.erp_calls)

    def test_owner_scoped_replay_and_same_key_do_not_cross_owner(self):
        url = "/enterprise/business/api/erpnext/po-drafts"
        body = {"idempotency_key": "same-raw-key", "payload": self.payload()}
        first = self.request(self.clients[self.owner_a.pk], "post", url, body)
        self.assertEqual(first.status_code, 201)
        first_id = first.json()["operation_id"]

        replay = self.request(self.clients[self.owner_a.pk], "post", url, body)
        self.assertIn(replay.status_code, (200, 202))
        self.assertEqual(replay.json()["operation_id"], first_id)

        independent = self.request(self.clients[self.owner_b.pk], "post", url, body)
        self.assertEqual(independent.status_code, 201)
        second_id = independent.json()["operation_id"]
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(
            set(ErpNextDraftOperation.objects.filter(idempotency_key="same-raw-key").values_list("owner_id", flat=True)),
            {self.owner_a.pk, self.owner_b.pk},
        )

    def test_cross_owner_and_legacy_get_put_are_hidden_without_remote_calls(self):
        url = "/enterprise/business/api/erpnext/po-drafts"
        created = self.request(self.clients[self.owner_a.pk], "post", url, {
            "idempotency_key": "owner-a-only", "payload": self.payload(),
        })
        self.assertEqual(created.status_code, 201)
        operation_id = created.json()["operation_id"]
        before = len(self.erp_calls)

        for method, path, body in (
            ("get", f"{url}/{operation_id}", None),
            ("put", f"{url}/{operation_id}", {
                "idempotency_key": "owner-b-update", "expected_modified": "2026-12-12 12:00:00.000000",
                "payload": self.payload("OTHER-SUPPLIER"),
            }),
        ):
            response = self.request(self.clients[self.owner_b.pk], method, path, body)
            self.assertEqual(response.status_code, 404)
        self.assertEqual(len(self.erp_calls), before)

        legacy = ErpNextDraftOperation.objects.create(
            instance_id="test-instance", idempotency_key="legacy-row", action="create",
            fingerprint="a" * 64, payload_sha256="b" * 64, request_payload=self.payload(),
            doctype="Purchase Order", source=ErpNextDraftOperation.Source.LOCAL_WORKBENCH,
            status=ErpNextDraftOperation.Status.OUTCOME_UNKNOWN,
        )
        response = self.request(self.clients[self.owner_a.pk], "get", f"{url}/{legacy.pk}")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(self.erp_calls), before)

    def test_enterprise_rejects_global_workflow_reference(self):
        response = self.request(self.clients[self.owner_a.pk], "post", "/enterprise/business/api/erpnext/po-drafts", {
            "idempotency_key": "workflow-rejected", "payload": self.payload(), "workflow_id": "a" * 32,
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.erp_calls, [])

    def test_scoped_update_keeps_stale_revision_conflict(self):
        url = "/enterprise/business/api/erpnext/po-drafts"
        created = self.request(self.clients[self.owner_a.pk], "post", url, {
            "idempotency_key": "owner-a-create", "payload": self.payload(),
        })
        self.assertEqual(created.status_code, 201)
        operation_id = created.json()["operation_id"]
        before = len(self.erp_calls)
        response = self.request(self.clients[self.owner_a.pk], "put", f"{url}/{operation_id}", {
            "idempotency_key": "owner-a-stale-update",
            "expected_modified": "2026-12-12 11:59:00.000000",
            "payload": self.payload("CHANGED-SUPPLIER"),
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.remote_docs["PO-SYNTH-1"]["supplier"], "SYNTH-SUPPLIER")
        self.assertGreater(len(self.erp_calls), before)
