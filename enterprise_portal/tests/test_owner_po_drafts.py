import json
from urllib.parse import unquote

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from unittest.mock import patch

from enterprise_portal.email_login import VERIFIED, fingerprint
from workbench.erpnext.client import ErpNextClient, ErpNextConfig
from workbench.models import ErpNextDraftOperation


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class OwnerPurchaseOrderDraftPageTests(TestCase):
    url = "/enterprise/workbench/panes/erpnext-status/"

    def setUp(self):
        User = get_user_model()
        self.owner_a = User.objects.create_superuser("po-owner-a", "po-a@example.test", "test-only")
        self.owner_b = User.objects.create_superuser("po-owner-b", "po-b@example.test", "test-only")
        self.registrar = User.objects.create_user("po-registrar", password="test-only")
        self.calls = []
        self.documents = {}
        self.fail_next_create = False
        self.mismatch_next_warehouse = False
        self.iso_modified_next_create = False

        def transport(method, url, _headers, body, _timeout):
            name = unquote(url.rsplit("/", 1)[-1])
            self.calls.append((method, url, body))
            if method == "POST":
                if self.fail_next_create:
                    self.fail_next_create = False
                    raise OSError("synthetic transport interruption")
                payload = json.loads(body)
                remote_name = f"PO-TEST-{len(self.documents) + 1}"
                modified = "2026-12-12T12:00:00Z" if self.iso_modified_next_create else "2026-12-12 12:00:00.000000"
                self.iso_modified_next_create = False
                data = {
                    "doctype": "Purchase Order", "name": remote_name,
                    "modified": modified, "docstatus": 0,
                    "supplier_name": payload["supplier"], "grand_total": 0,
                    **payload,
                }
                data["items"] = [
                    {**row, "amount": float(row["qty"]) * float(row.get("rate", 0))}
                    for row in payload["items"]
                ]
                if self.mismatch_next_warehouse:
                    self.mismatch_next_warehouse = False
                    data["items"][0]["warehouse"] = "WRONG-WAREHOUSE"
                self.documents[remote_name] = data
                return 200, {"content-type": "application/json"}, json.dumps({"data": data}).encode()
            if method == "GET":
                return 200, {"content-type": "application/json"}, json.dumps({"data": self.documents[name]}).encode()
            if method == "PUT":
                update = json.loads(body)
                current = self.documents[name]
                if update.get("modified") != current["modified"]:
                    return 409, {"content-type": "application/json"}, b'{"exc_type":"TimestampMismatchError"}'
                current.update(update)
                current["modified"] = "2026-12-12 12:30:00.000000"
                return 200, {"content-type": "application/json"}, json.dumps({"data": current}).encode()
            raise AssertionError(f"unexpected synthetic ERP method: {method}")

        self.adapter = ErpNextClient(ErpNextConfig(
            "https://erp.example.test", "owner-po-fixture", "synthetic-key", "synthetic-secret",
        ), transport=transport)
        self.client_a = self._client_for(self.owner_a)
        self.client_b = self._client_for(self.owner_b)

    @staticmethod
    def _client_for(user, *, csrf=False):
        client = Client(enforce_csrf_checks=csrf)
        client.force_login(user)
        session = client.session
        session[VERIFIED] = fingerprint(user)
        session.save()
        return client

    def request(self, client, method="get", data=None, **extra):
        with patch("workbench.erpnext.api._client_from_settings", return_value=self.adapter), \
             patch("workbench.erpnext.api.connection_status", return_value={"status": "connected"}):
            return getattr(client, method)(self.url, data=data or {}, **extra)

    @staticmethod
    def create_data(key="owner-po-create", *, count=1, supplier="SYNTH-SUPPLIER"):
        data = {
            "action": "create", "create-idempotency_key": key,
            "create-supplier": supplier, "create-company": "SYNTH-COMPANY",
            "create-currency": "USD", "create-items-TOTAL_FORMS": str(count),
            "create-items-INITIAL_FORMS": "0", "create-items-MIN_NUM_FORMS": "1",
            "create-items-MAX_NUM_FORMS": "100",
        }
        for index in range(count):
            data.update({
                f"create-items-{index}-item_code": f"ITEM-{index + 1}",
                f"create-items-{index}-qty": "1.12345678" if index == 0 else str(index + 1),
                f"create-items-{index}-rate": "0" if index == 0 else "10.25",
                f"create-items-{index}-uom": "Nos",
                f"create-items-{index}-warehouse": f"WAREHOUSE-{index + 1}",
            })
        return data

    def post(self, client, data, **extra):
        return self.request(client, "post", data=data, **extra)

    def test_verified_owner_route_csrf_and_origin_boundaries(self):
        page = self.request(self.client_a)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "ERPNext 服务")
        self.assertContains(page, "采购订单草稿")
        self.assertContains(page, "name=\"csrfmiddlewaretoken\"")

        strict_client = self._client_for(self.owner_a, csrf=True)
        self.request(strict_client)
        rejected = self.post(strict_client, self.create_data())
        self.assertEqual(rejected.status_code, 403)
        accepted = self.post(strict_client, self.create_data(), HTTP_X_CSRFTOKEN=strict_client.cookies["csrftoken"].value,
                             HTTP_SEC_FETCH_SITE="same-origin")
        self.assertEqual(accepted.status_code, 200)

        cross_site = self.post(self.client_a, self.create_data("cross-site"), HTTP_SEC_FETCH_SITE="cross-site")
        self.assertEqual(cross_site.status_code, 403)
        registrar = self._client_for(self.registrar)
        self.assertEqual(self.request(registrar).status_code, 403)
        anonymous = Client()
        self.assertEqual(self.request(anonymous).status_code, 401)

    def test_owner_status_page_exposes_manual_read_only_stock_entry_list_and_detail(self):
        with patch("enterprise_portal.erpnext_gateway.erpnext_api.records") as records, \
             patch("enterprise_portal.erpnext_gateway.erpnext_api.record") as record:
            page = self.request(self.client_a)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="stock-entry-browser"')
        self.assertContains(page, 'data-records-url="/enterprise/business/api/erpnext/records"')
        self.assertContains(page, 'data-record-url="/enterprise/business/api/erpnext/record"')
        self.assertContains(page, "读取库存单据")
        self.assertContains(page, "stock-entry-readonly.js")
        records.assert_not_called()
        record.assert_not_called()

    def test_purchase_schedule_errors_are_shown_before_any_erp_write(self):
        data = {**self.create_data(count=3), "create-transaction_date": "2026-02-02",
                "create-schedule_date": "2026-02-01", "create-items-1-schedule_date": "2026-02-01"}
        invalid = self.post(self.client_a, data)
        self.assertContains(invalid, "计划交期不能早于订单日期")
        self.assertContains(invalid, "明细交期不能早于订单日期")
        self.assertContains(invalid, 'value="ITEM-3"')
        data.update({"create-schedule_date": "2026-02-05", "create-items-1-DELETE": "on",
                     "create-items-0-schedule_date": "2026-02-06", "create-items-2-schedule_date": "2026-02-02"})
        self.assertContains(self.post(self.client_a, data), "最早明细交期（2026-02-02）")
        self.assertFalse(self.calls)
        self.assertFalse(ErpNextDraftOperation.objects.exists())
        data["create-schedule_date"] = "2026-02-02"
        self.assertContains(self.post(self.client_a, data), "已回读确认的草稿")
        operation = ErpNextDraftOperation.objects.get()
        self.assertEqual([r["schedule_date"] for r in operation.request_payload["items"]],
                         ["2026-02-06", "2026-02-02"])

    def test_history_paging_is_owner_scoped_offline_and_reopens_older_drafts(self):
        self.post(self.client_a, self.create_data("first", supplier="OLD-REOPEN"))
        oldest = ErpNextDraftOperation.objects.get()
        for index in range(20):
            ErpNextDraftOperation.objects.create(
                owner=self.owner_a, doctype=oldest.doctype, action=oldest.action,
                instance_id=oldest.instance_id, source=oldest.source,
                idempotency_key=f"local-{index}", request_payload={"supplier": f"SUP-{index}"},
            )
        self.post(self.client_b, self.create_data("other", supplier="OTHER-PRIVATE"))
        self.assertNotContains(self.request(self.client_a), "OLD-REOPEN")
        data = {"action": "history", "history_page": "2"}
        with patch("enterprise_portal.owner_po_drafts._adapter") as adapter, \
                patch("workbench.erpnext.api.connection_status") as ping:
            older = self.client_a.post(self.url, data)
            self.assertContains(older, "OLD-REOPEN")
            self.assertContains(older, "共 21 条 · 第 2 / 2 页")
            self.assertContains(older, 'data-start="recent-heading"')
            self.assertNotContains(older, "OTHER-PRIVATE")
            self.assertNotContains(self.client_b.post(self.url, data), "OLD-REOPEN")
            self.assertEqual(self._client_for(self.registrar).post(self.url, data).status_code, 403)
            adapter.assert_not_called()
            ping.assert_not_called()
        read = self.post(self.client_a, {**data, "action": "read", "operation_id": oldest.pk})
        self.assertContains(read, 'data-start="edit-draft"')
        self.assertContains(read, "第 2 / 2 页")
        self.assertContains(read, f'name="update-{oldest.pk}-supplier"')

    def test_purchase_item_numbers_and_references_match_adapter(self):
        data = {**self.create_data(), "create-items-0-qty": "0.00000001", "create-items-0-rate": "0.00000002"}
        self.assertContains(self.post(self.client_a, data), "已回读确认的草稿")
        row = ErpNextDraftOperation.objects.get().request_payload["items"][0]
        self.assertEqual((row["qty"], row["rate"]), ("0.00000001", "0.00000002"))
        self.calls.clear()
        data.update({"create-items-0-qty": "0.000000001", "create-items-0-rate": "-1",
                     "create-items-0-warehouse": "仓库" * 71, "create-items-0-item_code": "A\tB",
                     "create-supplier": "S" * 141, "create-company": "C\nD"})
        rejected = self.post(self.client_a, data)
        self.assertEqual(set(rejected.context["create_form"].errors), {"supplier", "company"})
        self.assertEqual(set(rejected.context["create_items"].forms[0].errors),
                         {"qty", "rate", "warehouse", "item_code"})
        self.assertFalse(self.calls)

    def test_removed_row_survives_validation_and_can_be_restored(self):
        data = {**self.create_data(count=2), "create-items-0-DELETE": "on", "create-items-1-qty": "0"}
        invalid = self.post(self.client_a, data)
        self.assertContains(invalid, "数量必须大于 0")
        self.assertContains(invalid, "data-removal-note")
        self.assertContains(invalid, 'name="create-items-__prefix__-item_code"')
        self.assertContains(invalid, 'value="ITEM-1"')
        self.assertTrue(invalid.context["create_items"].forms[0]["DELETE"].value())
        self.assertFalse(self.calls)
        del data["create-items-0-DELETE"]
        data["create-items-1-qty"] = "2"
        self.assertContains(self.post(self.client_a, data), "已回读确认的草稿")
        op = ErpNextDraftOperation.objects.get()
        self.assertEqual([r["item_code"] for r in op.request_payload["items"]], ["ITEM-1", "ITEM-2"])
        read = self.post(self.client_a, {"action": "read", "operation_id": op.pk})
        self.assertContains(read, f'name="update-items-{op.pk}-__prefix__-item_code"')

    def test_multiline_create_read_update_and_owner_only_summaries(self):
        with patch("workbench.erpnext.api._client_from_settings", return_value=self.adapter), \
             patch("workbench.erpnext.api.connection_status", return_value={"status": "connected"}):
            created = self.client_a.post(self.url, self.create_data(count=2))
        self.assertEqual(created.status_code, 200)
        self.assertContains(created, "已回读确认的草稿")
        operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="owner-po-create")
        self.assertEqual(len(operation.receipt["data"]["items"]), 2)
        self.assertEqual(operation.receipt["data"]["items"][0]["warehouse"], "WAREHOUSE-1")
        self.assertEqual(operation.request_payload["items"][0]["qty"], "1.12345678")
        self.assertEqual(operation.request_payload["items"][0]["rate"], "0")
        self.assertEqual(operation.status, ErpNextDraftOperation.Status.SUCCEEDED)
        post_calls = [call for call in self.calls if call[0] == "POST"]
        self.assertEqual(len(post_calls), 1)
        replay = self.post(self.client_a, self.create_data("owner-po-create", count=2))
        self.assertEqual(replay.status_code, 200)
        self.assertContains(replay, operation.pk)
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), 1)

        before = len(self.calls)
        read = self.post(self.client_a, {"action": "read", "operation_id": operation.pk})
        self.assertEqual(read.status_code, 200)
        self.assertGreater(len(self.calls), before)
        self.assertContains(read, f'name="update-{operation.pk}-expected_modified"')
        self.assertContains(read, 'value="2026-12-12 12:00:00.000000"')
        self.assertEqual(read.content.decode().count('name="action" value="update"'), 1)

        update = {
            "action": "update", "operation_id": operation.pk,
            f"update-{operation.pk}-idempotency_key": "owner-po-update",
            f"update-{operation.pk}-expected_modified": operation.remote_modified,
            f"update-{operation.pk}-supplier": "SYNTH-UPDATED",
            f"update-{operation.pk}-company": "SYNTH-COMPANY",
            f"update-{operation.pk}-currency": "USD",
            f"update-items-{operation.pk}-TOTAL_FORMS": "1",
            f"update-items-{operation.pk}-INITIAL_FORMS": "1",
            f"update-items-{operation.pk}-MIN_NUM_FORMS": "1",
            f"update-items-{operation.pk}-MAX_NUM_FORMS": "100",
            f"update-items-{operation.pk}-0-item_code": "ITEM-1",
            f"update-items-{operation.pk}-0-qty": "2",
            f"update-items-{operation.pk}-0-rate": "10.25",
            f"update-items-{operation.pk}-0-uom": "Nos",
        }
        before = len(self.calls)
        invalid = self.post(self.client_a, {**update, f"update-{operation.pk}-transaction_date": "2026-12-12",
                             f"update-items-{operation.pk}-0-schedule_date": "2026-12-11"})
        self.assertContains(invalid, "明细交期不能早于订单日期")
        self.assertContains(invalid, 'value="SYNTH-UPDATED"')
        self.assertEqual(len(self.calls), before)
        saved = self.post(self.client_a, update)
        self.assertEqual(saved.status_code, 200)
        self.assertContains(saved, "已回读确认的草稿")
        update_operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="owner-po-update")
        self.assertEqual(update_operation.status, ErpNextDraftOperation.Status.SUCCEEDED)

        other = self.request(self.client_b)
        self.assertNotContains(other, operation.pk)
        self.assertNotContains(other, "SYNTH-SUPPLIER")

    def test_stale_update_conflict_and_uncertain_create_retry_keep_same_key(self):
        created = self.post(self.client_a, self.create_data("create-for-stale"))
        self.assertEqual(created.status_code, 200)
        operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="create-for-stale")
        self.documents[operation.remote_name]["modified"] = "2026-12-12 13:00:00.000000"
        stale = {
            "action": "update", "operation_id": operation.pk,
            f"update-{operation.pk}-idempotency_key": "stale-update-key",
            f"update-{operation.pk}-expected_modified": "2026-12-12 11:59:00.000000",
            f"update-{operation.pk}-supplier": "MUST-NOT-APPLY",
            f"update-{operation.pk}-company": "SYNTH-COMPANY",
            f"update-items-{operation.pk}-TOTAL_FORMS": "1",
            f"update-items-{operation.pk}-INITIAL_FORMS": "1",
            f"update-items-{operation.pk}-MIN_NUM_FORMS": "1",
            f"update-items-{operation.pk}-MAX_NUM_FORMS": "100",
            f"update-items-{operation.pk}-0-item_code": "ITEM-1",
            f"update-items-{operation.pk}-0-qty": "1",
            f"update-items-{operation.pk}-0-rate": "10.25",
            f"update-items-{operation.pk}-0-uom": "Nos",
            f"update-items-{operation.pk}-0-warehouse": "WAREHOUSE-1",
        }
        conflict = self.post(self.client_a, stale)
        self.assertEqual(conflict.status_code, 200)
        self.assertContains(conflict, "版本冲突")
        self.assertEqual(self.documents[operation.remote_name]["supplier"], "SYNTH-SUPPLIER")

        reread = self.post(self.client_a, {"action": "read", "operation_id": operation.pk})
        self.assertContains(reread, f'name="update-{operation.pk}-expected_modified"')
        self.assertContains(reread, "value=\"2026-12-12 13:00:00.000000\"")
        current = {
            "action": "update", "operation_id": operation.pk,
            f"update-{operation.pk}-idempotency_key": "after-reread-update",
            f"update-{operation.pk}-expected_modified": "2026-12-12 13:00:00.000000",
            f"update-{operation.pk}-supplier": "AFTER-REREAD",
            f"update-{operation.pk}-company": "SYNTH-COMPANY",
            f"update-items-{operation.pk}-TOTAL_FORMS": "1",
            f"update-items-{operation.pk}-INITIAL_FORMS": "1",
            f"update-items-{operation.pk}-MIN_NUM_FORMS": "1",
            f"update-items-{operation.pk}-MAX_NUM_FORMS": "100",
            f"update-items-{operation.pk}-0-item_code": "ITEM-1",
            f"update-items-{operation.pk}-0-qty": "1",
        }
        accepted = self.post(self.client_a, current)
        self.assertContains(accepted, "已回读确认的草稿")
        self.assertEqual(self.documents[operation.remote_name]["supplier"], "AFTER-REREAD")

        self.fail_next_create = True
        retry_data = self.create_data("uncertain-create-key")
        pending = self.post(self.client_a, retry_data)
        self.assertContains(pending, "结果待核对")
        first = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="uncertain-create-key")
        self.assertEqual(first.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
        post_count = len([call for call in self.calls if call[0] == "POST"])
        retried = self.post(self.client_a, retry_data)
        replay = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="uncertain-create-key")
        self.assertEqual(replay.pk, first.pk)
        self.assertContains(retried, "uncertain-create-key")
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), post_count)

    def test_cross_owner_operation_id_is_not_rendered_or_read(self):
        self.post(self.client_a, self.create_data("owner-a-only"))
        operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="owner-a-only")
        before = len(self.calls)
        response = self.post(self.client_b, {"action": "read", "operation_id": operation.pk})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "未找到此采购订单操作")
        self.assertNotContains(response, operation.pk)
        self.assertEqual(len(self.calls), before)

    def test_mismatching_requested_warehouse_stays_unknown_and_replay_does_not_create(self):
        self.mismatch_next_warehouse = True
        body = self.create_data("warehouse-readback-key")
        created = self.post(self.client_a, body)
        self.assertContains(created, "结果待核对")
        operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="warehouse-readback-key")
        self.assertEqual(operation.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
        self.assertEqual(operation.request_payload["items"][0]["warehouse"], "WAREHOUSE-1")
        self.assertEqual(self.documents[operation.remote_name]["items"][0]["warehouse"], "WRONG-WAREHOUSE")
        post_count = len([call for call in self.calls if call[0] == "POST"])

        replay = self.post(self.client_a, body)
        refreshed = ErpNextDraftOperation.objects.get(pk=operation.pk)
        self.assertContains(replay, "结果待核对")
        self.assertEqual(refreshed.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), post_count)

    def test_malformed_frappe_modified_stays_pending_until_valid_readback(self):
        self.iso_modified_next_create = True
        body = self.create_data("iso-modified-key")
        created = self.post(self.client_a, body)
        self.assertContains(created, "结果待核对")
        operation = ErpNextDraftOperation.objects.get(owner=self.owner_a, idempotency_key="iso-modified-key")
        self.assertEqual(operation.status, ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)
        self.assertEqual(operation.remote_name, "PO-TEST-1")
        post_count = len([call for call in self.calls if call[0] == "POST"])

        read = self.post(self.client_a, {"action": "read", "operation_id": operation.pk})
        self.assertEqual(read.status_code, 200)
        self.assertContains(read, "ERPNext 未返回可编辑的未提交草稿")
        self.assertEqual(read.content.decode().count('name="action" value="update"'), 0)
        self.assertEqual(ErpNextDraftOperation.objects.get(pk=operation.pk).status,
                         ErpNextDraftOperation.Status.OUTCOME_UNKNOWN)

        retry = self.post(self.client_a, body)
        self.assertContains(retry, "ERPNext 未返回可编辑的未提交草稿")
        self.assertEqual(len([call for call in self.calls if call[0] == "POST"]), post_count)

        self.documents[operation.remote_name]["modified"] = "2026-12-12 12:00:00.000000"
        recovered = self.post(self.client_a, {"action": "read", "operation_id": operation.pk})
        self.assertEqual(ErpNextDraftOperation.objects.get(pk=operation.pk).status,
                         ErpNextDraftOperation.Status.SUCCEEDED)
        self.assertContains(recovered, 'name="update-' + operation.pk + '-expected_modified"')
