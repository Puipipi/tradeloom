from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.db import connection, connections
from django.test import Client, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal import customer_operations
from enterprise_portal.models import OwnerCustomerFollowupPrediction
from enterprise_portal.policy import permission_rows
from workbench.customers.service import CustomerError, FOLLOWUP_RULE_ID, FOLLOWUP_RULE_VERSION
from workbench.models import (
    Customer, CustomerAction, CustomerAlias, CustomerAliasDecision, CustomerEvent, CustomerMerge,
    CustomerMetricSnapshot, CustomerPrediction,
    IntakeCandidate, IntakeMappingRevision, IntakeSourceVersion, WorkbookSnapshot,
)


class EnterpriseCustomerOperationsTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        roles = {name: Group.objects.create(name=name) for name in ("企业老板", "工厂登记员", "服务运维员")}
        roles["企业老板"].permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=["view_business_data", "view_all_enterpriseentry"],
        ))
        cls.grants = {
            permission.codename: permission for permission in Permission.objects.filter(
                content_type__app_label="workbench", codename__in=[
                    "add_customerevent", "add_customeralias", "change_customeralias", "add_customer", "change_customeraction",
                    "change_customer",
                ],
            )
        }
        cls.owner = User.objects.create_user("operations-owner")
        cls.owner.groups.add(roles["企业老板"])
        cls.owner.user_permissions.add(*cls.grants.values())
        cls.reader = User.objects.create_user("operations-read-only-owner")
        cls.reader.groups.add(roles["企业老板"])
        cls.alias_owner = User.objects.create_user("operations-alias-owner")
        cls.alias_owner.groups.add(roles["企业老板"])
        cls.alias_owner.user_permissions.add(cls.grants["change_customeralias"])
        cls.merge_owner = User.objects.create_user("operations-merge-owner")
        cls.merge_owner.groups.add(roles["企业老板"])
        cls.merge_owner.user_permissions.add(cls.grants["change_customer"])
        cls.nonowners = []
        for index, role in enumerate((None, "工厂登记员", "服务运维员")):
            user = User.objects.create_user(f"operations-non-owner-{index}")
            if role:
                user.groups.add(roles[role], roles["企业老板"])
            user.user_permissions.add(*cls.grants.values(), *Permission.objects.filter(
                content_type__app_label="workbench", codename__in=[
                    "view_customer", "view_customeralias", "view_customerevent",
                ],
            ))
            cls.nonowners.append(user)
        cls.root = Customer.objects.create(display_name="现有总客户")
        cls.branch = Customer.objects.create(display_name="归并客户", merged_into=cls.root)
        cls.other = Customer.objects.create(display_name="其他客户")
        cls.candidate = cls.make_candidate("合成单据客户")
        cls.actions = [
            cls.make_action(cls.branch, "suggested"),
            cls.make_action(cls.branch, "suggested"),
            cls.make_action(cls.branch, "suggested", rule_id="not-projected"),
            cls.make_action(cls.branch, "suggested", prediction_customer=cls.other),
        ]

    @staticmethod
    def make_candidate(party, *, bad_hash=False, stale=False, malformed=False):
        token = uuid4().hex
        digest = sha256(token.encode()).hexdigest()
        source = IntakeSourceVersion.objects.create(
            sha256=digest, storage_key=token, original_name="source-filename-sentinel", byte_size=1, mime_type="test",
        )
        snapshot = WorkbookSnapshot.objects.create(source=source, parser_version="qa", status="ready")
        mapping = IntakeMappingRevision.objects.create(
            snapshot=snapshot, source_sha256=digest, candidate_type="commercial_source", schema_version=1,
            revision=1, mapping={}, mapping_sha256=digest, idempotency_key=token,
        )
        party_items = [{"state": "present", "type": "text", "value": party}]
        if malformed:
            party_items *= 2
        candidate = IntakeCandidate.objects.create(
            mapping_revision=mapping, source_sha256="0" * 64 if bad_hash else digest,
            candidate_type="commercial_source", schema_version=1,
            typed_payload={"schema_version": 1, "candidate_type": "commercial_source", "fields": {
                "party_text": party_items,
                "document_reference": [{"state": "present", "type": "text", "value": "QA-BILL-003"}],
                "notes": [{"state": "present", "type": "text", "value": "source-notes-sentinel"}],
            }},
            provenance={"sentinel": "provenance-sentinel"}, idempotency_key=token,
        )
        if stale:
            IntakeMappingRevision.objects.create(
                snapshot=snapshot, source_sha256=digest, candidate_type="commercial_source", schema_version=1,
                revision=2, mapping={}, mapping_sha256=digest, idempotency_key=uuid4().hex,
            )
        return candidate

    @classmethod
    def make_action(cls, customer, status, *, rule_id=FOLLOWUP_RULE_ID, prediction_customer=None):
        prediction = CustomerPrediction.objects.create(
            customer=prediction_customer or customer, prediction_type="silence_followup", predicted_on=cls.today,
            rule_id=rule_id, rule_version=FOLLOWUP_RULE_VERSION, result="recommended",
            input_snapshot={"sentinel": "prediction-input-sentinel"}, inputs_hash=uuid4().hex,
        )
        return CustomerAction.objects.create(
            customer=customer, prediction=prediction, action_type="follow_up", status=status,
            suggestion="建议跟进：已沉默 24 天，历史下单间隔中位数 7.5 天，覆盖 3 笔订单。",
            note="old-action-note-sentinel", due_on=cls.today,
        )

    def record_url(self, candidate=None):
        return reverse("enterprise-workbench-customer-record-event", args=[(candidate or self.candidate).pk])

    def alias_url(self, candidate=None):
        return reverse("enterprise-workbench-customer-decide-alias", args=[(candidate or self.candidate).pk])

    def action_url(self, action=None, customer=None):
        return reverse("enterprise-workbench-customer-update-followup", args=[
            (customer or self.root).pk, (action or self.actions[0]).pk,
        ])

    def event_fields(self, offset=0):
        return {"event_type": "order", "occurred_on": (self.today + timedelta(days=offset)).isoformat()}

    def test_existing_customer_candidate_loop_with_csrf_and_idempotency(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        candidates = reverse("enterprise-workbench-customer-candidates")
        listing = client.get(candidates)
        self.assertContains(listing, "QA-BILL-003")
        self.assertContains(listing, "合成单据客户")
        for marker in ("source-filename-sentinel", "source-notes-sentinel", "provenance-sentinel"):
            self.assertNotContains(listing, marker)
        selection = candidates + f"?candidate={self.candidate.pk}"
        self.assertContains(client.get(selection), "登记事件")
        csrf = client.cookies["csrftoken"].value
        event = {**self.event_fields(), "csrfmiddlewaretoken": csrf}
        self.assertEqual(client.post(self.record_url(), self.event_fields()).status_code, 403)
        response = client.post(self.record_url(), event, follow=True)
        self.assertContains(response, "待确认别名")
        self.assertNotContains(response, "登记事件</button>")
        alias = CustomerAlias.objects.get(source_candidate=self.candidate)
        target = {"alias_id": alias.pk, "decision": "confirm", "customer_id": self.root.pk}
        response = client.post(self.alias_url(), {**target, "csrfmiddlewaretoken": csrf}, follow=True)
        self.assertContains(response, "别名已确认")
        self.assertContains(response, "登记事件")
        self.assertEqual(client.post(self.alias_url(), {**target, "csrfmiddlewaretoken": csrf}).status_code, 409)
        self.assertContains(client.post(self.record_url(), event, follow=True), "事件已登记。")
        self.assertContains(client.post(self.record_url(), event, follow=True), "该事件已登记。")
        self.assertEqual(CustomerEvent.objects.get(source_candidate=self.candidate).customer_id, self.root.pk)
        self.assertEqual(client.post(self.record_url(), {**self.event_fields(-1), "csrfmiddlewaretoken": csrf}).status_code, 409)

    def test_pending_alias_can_find_namesakes_beyond_first_fifty(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 302)
        Customer.objects.bulk_create([Customer(display_name="测试同名主体") for _ in range(51)])
        target = Customer.objects.filter(display_name="测试同名主体").order_by("pk").last()
        CustomerAlias.objects.create(customer=target, raw_text="别名乙", normalized_text="别名乙", decision="confirmed")
        def find(q, page=1):
            return self.client.get(reverse("enterprise-workbench-customer-candidates"),
                                   {"candidate": self.candidate.pk, "page": page, "q": q})
        self.assertContains(find("测试同名主体"), "下一页")
        for response in (find("测试同名主体", 2), find("别名乙"), find(target.pk[-8:].upper())):
            self.assertContains(response, "测试同名主体 · " + target.pk[-8:])
        detail = self.client.get(reverse("enterprise-workbench-customer-detail", args=[self.root.pk]))
        self.assertContains(detail, "测试同名主体 · " + target.pk[-8:])
        self.assertContains(detail, "当前客户编号末 8 位为 " + self.root.pk[-8:])

    def test_event_permission_does_not_grant_new_alias(self):
        self.client.force_login(self.owner)
        self.owner.user_permissions.remove(self.grants["add_customeralias"])
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 403)
        self.assertFalse(CustomerAlias.objects.exists())
        CustomerAlias.objects.create(
            raw_text="合成单据客户", normalized_text="合成单据客户",
            customer=self.root, decision=CustomerAlias.Decision.CONFIRMED,
        )
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 302)
        self.assertTrue(CustomerEvent.objects.filter(source_candidate=self.candidate).exists())

    def test_new_customer_extra_permission_and_rejection(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 302)
        alias = CustomerAlias.objects.get(source_candidate=self.candidate)
        data = {"alias_id": alias.pk, "decision": "confirm", "display_name": "合成新客户"}
        self.client.force_login(self.alias_owner)
        self.assertEqual(self.client.post(self.alias_url(), data).status_code, 403)
        self.assertEqual(self.client.post(self.alias_url(), {
            "alias_id": alias.pk, "decision": "reject",
        }).status_code, 302)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.alias_url(), data).status_code, 409)
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 409)
        candidate = self.make_candidate("合成新单据客户")
        self.assertEqual(self.client.post(self.record_url(candidate), self.event_fields()).status_code, 302)
        other_alias = CustomerAlias.objects.get(source_candidate=candidate)
        self.assertEqual(self.client.post(self.alias_url(candidate), {
            **data, "alias_id": other_alias.pk,
        }).status_code, 302)
        self.assertEqual(self.client.post(self.record_url(candidate), self.event_fields()).status_code, 302)
        self.assertEqual(CustomerEvent.objects.get(source_candidate=candidate).customer.display_name, "合成新客户")

    def test_invalid_candidates_future_class_and_cross_alias(self):
        self.client.force_login(self.owner)
        for candidate in (
            self.make_candidate("过期候选", stale=True),
            self.make_candidate("错误摘要", bad_hash=True),
            self.make_candidate("多个客户名称", malformed=True),
        ):
            path = reverse("enterprise-workbench-customer-candidates")
            self.assertNotContains(self.client.get(path), candidate.pk)
            self.assertEqual(self.client.get(path, {"candidate": candidate.pk}).status_code, 404)
            self.assertIn(self.client.post(self.record_url(candidate), self.event_fields()).status_code, {409, 422})
        self.assertEqual(self.client.post(self.record_url(), self.event_fields(1)).status_code, 422)
        self.assertEqual(self.client.post(self.record_url(), {**self.event_fields(), "event_type": "unknown"}).status_code, 400)
        foreign = CustomerAlias.objects.create(raw_text="其他别名", normalized_text="其他别名")
        self.assertEqual(self.client.post(self.alias_url(), {
            "alias_id": foreign.pk, "decision": "confirm", "customer_id": self.root.pk,
        }).status_code, 409)
        self.assertFalse(CustomerEvent.objects.exists())

    def test_split_owner_does_not_project_or_mutate_legacy_followup_actions(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        page = client.get(detail, {"q": "合成", "page": 2, "events": 3})
        directory = client.get(reverse("enterprise-workbench-customers"))
        root_row = next(row for row in directory.context["customers"] if row["id"] == self.root.pk)
        self.assertEqual(root_row["open_actions"], 0)
        self.assertNotContains(page, "old-action-note-sentinel")
        self.assertNotContains(page, "prediction-input-sentinel")
        csrf = client.cookies["csrftoken"].value
        accepted = {"expected_status": "suggested", "decision": "accept"}
        self.assertEqual(client.post(self.action_url(), accepted).status_code, 403)
        accepted["csrfmiddlewaretoken"] = csrf
        self.assertEqual(client.post(self.action_url() + "?page=2&events=3", accepted).status_code, 403)
        self.assertEqual(client.post(self.action_url(), accepted).status_code, 403)
        self.assertEqual(client.post(self.action_url(), {
            **accepted, "expected_status": "accepted", "decision": "complete",
        }).status_code, 403)
        self.assertEqual(client.post(self.action_url(self.actions[1]), {**accepted, "decision": "dismiss"}).status_code, 403)
        for path in (
            self.action_url(self.actions[2]), self.action_url(self.actions[3]),
            self.action_url(customer=self.other),
        ):
            self.assertEqual(client.post(path, accepted).status_code, 403)
        self.actions[0].refresh_from_db()
        self.actions[1].refresh_from_db()
        self.assertEqual((self.actions[0].status, self.actions[1].status), ("suggested", "suggested"))
        self.assertEqual(self.actions[0].note, "old-action-note-sentinel")

    def test_evaluation_generates_visible_recommendation_and_preserves_processed_state(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        detail = reverse("enterprise-workbench-customer-detail", args=[self.other.pk])
        prediction_count = CustomerPrediction.objects.filter(customer=self.other).count()
        params = "?q=fixture&page=2&events=3"
        page = client.get(detail + params)
        self.assertContains(page, "刷新负责人订单建议")
        self.assertContains(page, f'action="{detail}?q=fixture&amp;page=2&amp;events=3"')
        # Seed registered orders with private source content.
        alias = CustomerAlias.objects.create(
            customer=self.other, raw_text="合成订单客户", normalized_text="合成订单客户", decision="confirmed",
        )
        for days in (50, 40, 30):
            candidate = self.make_candidate(alias.raw_text)
            CustomerEvent.objects.create(
                customer=self.other, alias=alias, source_candidate=candidate,
                event_type="order", occurred_on=self.today - timedelta(days=days),
                dedupe_key=uuid4().hex, payload={"private": "source-input-notes-fixture"},
            )
        fields = {"as_of": self.today.isoformat()}
        self.assertEqual(client.post(detail, fields).status_code, 403)
        fields["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        with self.assertLogs("tradeloom.operations.audit", level="INFO") as logged:
            result = client.post(detail + params, fields, follow=True)
        self.assertRedirects(result, detail + params)
        self.assertContains(result, "订单数据不足")
        self.assertNotContains(result, "source-input-notes-fixture")
        self.assertNotContains(result, "input_event_ids")
        prediction = OwnerCustomerFollowupPrediction.objects.get(owner=self.owner, customer=self.other)
        self.assertIn(f"target_id={prediction.pk} result=insufficient_data", logged.output[0])
        self.assertNotIn("source-input-notes-fixture", logged.output[0])
        self.assertEqual(CustomerAction.objects.filter(customer=self.other).count(), 0)
        before = CustomerMetricSnapshot.objects.filter(customer=self.other).count()
        result = client.post(detail, fields, follow=True)
        self.assertContains(result, "订单数据不足")
        self.assertNotContains(result, "private-action-note-fixture")
        self.assertEqual(CustomerAction.objects.filter(customer=self.other).count(), 0)
        self.assertEqual(CustomerPrediction.objects.filter(customer=self.other).count(), prediction_count)
        self.assertEqual(OwnerCustomerFollowupPrediction.objects.filter(owner=self.owner, customer=self.other).count(), 1)
        self.assertEqual(CustomerMetricSnapshot.objects.filter(customer=self.other).count(), before)

    def test_evaluation_misses_and_date_validation_for_verified_first_admin(self):
        admin = User.objects.create_user("first-installed-admin", is_staff=True, is_superuser=True)
        self.client.force_login(admin)
        detail = reverse("enterprise-workbench-customer-detail", args=[self.other.pk])
        self.assertContains(self.client.get(detail), "刷新负责人订单建议")
        prediction_count = CustomerPrediction.objects.filter(customer=self.other).count()
        historic = self.today - timedelta(days=1)
        page = self.client.post(detail, {"as_of": historic.isoformat()}, follow=True)
        self.assertContains(page, "订单数据不足，暂无跟进建议")
        self.assertTrue(OwnerCustomerFollowupPrediction.objects.filter(
            owner=admin, customer=self.other, predicted_on=historic, result="insufficient_data",
        ).exists())

        alias = CustomerAlias.objects.create(
            customer=self.other, raw_text="近期订单客户", normalized_text="近期订单客户", decision="confirmed",
        )
        for days in (20, 10, 0):
            CustomerEvent.objects.create(
                customer=self.other, alias=alias, source_candidate=self.make_candidate(alias.raw_text),
                event_type="order", occurred_on=self.today - timedelta(days=days), dedupe_key=uuid4().hex,
            )
        page = self.client.post(detail, {"as_of": self.today.isoformat()}, follow=True)
        self.assertContains(page, "订单数据不足")
        self.assertTrue(OwnerCustomerFollowupPrediction.objects.filter(owner=admin, customer=self.other, result="insufficient_data").exists())
        self.assertFalse(CustomerAction.objects.filter(customer=self.other).exists())
        for invalid in ((self.today + timedelta(days=1)).isoformat(), "2025-02-30", "20251127"):
            self.assertContains(
                self.client.post(detail, {"as_of": invalid}), "日期不能晚于今天", status_code=400,
            )
        self.assertEqual(self.client.post(detail, {"as_of": [historic, self.today]}).status_code, 400)
        self.assertEqual(self.client.post(detail, {"as_of": self.today, "note": "no"}).status_code, 400)
        merged = reverse("enterprise-workbench-customer-detail", args=[self.branch.pk])
        self.assertEqual(self.client.post(merged, {"as_of": self.today}).status_code, 409)
        self.assertEqual(CustomerPrediction.objects.filter(customer=self.other).count(), prediction_count)
        self.assertEqual(OwnerCustomerFollowupPrediction.objects.filter(owner=admin, customer=self.other).count(), 2)
        self.assertEqual(self.client.post(f"/api/customers/{self.other.pk}/evaluate", {
            "as_of": self.today.isoformat(),
        }).status_code, 404)

    def test_requires_verified_session_owner_and_current_specific_permission(self):
        path = reverse("enterprise-workbench-customers")
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        writes = [
            (detail, {"as_of": self.today.isoformat()}),
            (self.record_url(), self.event_fields()),
            (self.alias_url(), {"alias_id": "0" * 32, "decision": "reject"}),
            (self.action_url(), {"expected_status": "suggested", "decision": "accept"}),
        ]
        unverified = Client()
        unverified.force_login(self.owner)
        for url, data in writes:
            self.assertIn(unverified.post(url, data).status_code, {302, 403})
        for user in (self.reader, *self.nonowners):
            self.client.force_login(user)
            for url, data in writes:
                self.assertEqual(self.client.post(url, data).status_code, 403)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(detail), "刷新负责人订单建议")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(path), "处理商业候选")
        self.owner.user_permissions.remove(self.grants["add_customerevent"], self.grants["change_customeraction"])
        self.assertEqual(self.client.post(detail, {"as_of": self.today.isoformat()}).status_code, 403)
        self.assertEqual(self.client.post(self.record_url(), self.event_fields()).status_code, 403)
        self.assertEqual(self.client.get(self.record_url()).status_code, 405)
        self.assertFalse(CustomerEvent.objects.exists())

    def history_orders(self):
        alias = CustomerAlias.objects.create(
            customer=self.branch, raw_text="历史订单客户", normalized_text="历史订单客户", decision="confirmed",
        )
        for days in (100, 85, 70, 10):
            CustomerEvent.objects.create(
                customer=self.branch, alias=alias, source_candidate=self.make_candidate(alias.raw_text),
                event_type="order", occurred_on=self.today - timedelta(days=days), dedupe_key=uuid4().hex,
                payload={"source": "private-history-fixture"},
            )

    def test_history_backtest_is_read_only_and_uses_canonical_customer_events(self):
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        self.client.force_login(self.reader)
        initial = self.client.get(detail)
        self.assertContains(initial, "运行回测")
        self.assertNotContains(initial, "回填结果</button>")
        self.assertContains(initial, f'value="{(self.today - timedelta(days=180)).isoformat()}"')
        self.assertContains(initial, 'max="366" value="30"')
        fields = {"operation": "backtest", "start": (self.today - timedelta(days=25)).isoformat(),
                  "end": (self.today - timedelta(days=5)).isoformat(), "step_days": "366"}
        empty = self.client.post(detail, fields)
        self.assertContains(empty, "数据不足")
        self.assertContains(empty, "观察不足 2 次")
        self.history_orders()
        before = [model.objects.count() for model in (CustomerAction, CustomerMetricSnapshot, CustomerPrediction)]
        result = self.client.post(detail + "?q=fixture&page=2&events=3", fields)
        self.assertNotContains(result, "观察期内有订单")
        self.assertContains(result, "观察不足 2 次")
        self.assertContains(result, "评估 2 次")
        self.assertContains(result, f'action="{detail}?q=fixture&amp;page=2&amp;events=3"')
        self.assertNotContains(result, "private-history-fixture")
        self.assertEqual(before, [model.objects.count() for model in (CustomerAction, CustomerMetricSnapshot, CustomerPrediction)])
        with patch("enterprise_portal.customer_operations.owner_followup_backtest",
                   return_value={"customer_id": self.other.pk}):
            self.assertEqual(self.client.post(detail, fields).status_code, 409)

    def test_confirmed_reconciliation_redirects_and_updates_only_pending_customer_family(self):
        self.history_orders()
        historical = self.actions[0].prediction
        historical.predicted_on = self.today - timedelta(days=25)
        historical.input_snapshot = {
            "metrics": {"silence_days": {"value": "12.5", "extra": "private-metric-sentinel"}},
            "rule": {"threshold_days": 9}, "extra": "prediction-input-sentinel",
        }
        historical.save(update_fields=["predicted_on", "input_snapshot"])
        opaque_rule = self.actions[2].prediction
        opaque_rule.input_snapshot = {"rule": {"threshold_days": "private-threshold-sentinel"}}
        opaque_rule.save(update_fields=["input_snapshot"])
        unrelated = self.actions[3].prediction
        unrelated.predicted_on = historical.predicted_on
        unrelated.save(update_fields=["predicted_on"])
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(detail)
        self.assertNotContains(page, "prediction-input-sentinel")
        self.assertContains(page, "确认回填已有推测")
        fields = {"operation": "reconcile", "as_of": self.today.isoformat(), "confirm": "yes"}
        self.assertEqual(client.post(detail, fields).status_code, 403)
        fields["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        result = client.post(detail + "?events=3", fields, follow=True)
        self.assertRedirects(result, detail + "?events=3")
        self.assertContains(result, "已回填 0 条")
        self.assertNotContains(result, "prediction-input-sentinel")
        self.assertNotContains(result, "private-metric-sentinel")
        self.assertNotContains(result, "private-threshold-sentinel")
        self.assertNotContains(result, opaque_rule.rule_id)
        historical.refresh_from_db()
        unrelated.refresh_from_db()
        self.assertEqual(historical.outcome, "pending")
        self.assertIsNone(historical.resolved_at)
        self.assertEqual(unrelated.outcome, "pending")
        self.assertContains(client.post(detail, fields, follow=True), "已回填 0 条")
        self.assertNotContains(client.get(detail), "prediction-input-sentinel")
        self.actions[0].refresh_from_db()
        self.assertEqual(self.actions[0].status, "suggested")

    def test_denied_history_has_no_customer_reads_and_invalid_fields_have_no_writes(self):
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        today = self.today.isoformat()
        backtest = {"operation": "backtest", "start": today, "end": today}
        reconcile = {"operation": "reconcile", "as_of": today, "confirm": "yes"}
        unverified = Client()
        unverified.force_login(self.owner)
        anonymous = Client()
        with CaptureQueriesContext(connection) as queries:
            for fields in (backtest, reconcile):
                self.assertIn(anonymous.post(detail, fields).status_code, {302, 403})
                self.assertIn(unverified.post(detail, fields).status_code, {302, 403})
            for user in self.nonowners:
                self.client.force_login(user)
                for fields in (backtest, reconcile):
                    self.assertEqual(self.client.post(detail, fields).status_code, 403)
            self.client.force_login(self.reader)
            self.assertEqual(self.client.post(detail, reconcile).status_code, 403)
        self.assertFalse(any(model._meta.db_table in query["sql"] for query in queries
                             for model in (Customer, CustomerEvent, CustomerPrediction)))
        self.client.force_login(self.owner)
        for fields, status in (
            ({**backtest, "end": "2026-02-30"}, 400), ({**backtest, "start": [today, today]}, 400),
            ({**backtest, "step_days": "0"}, 422), ({**backtest, "step_days": "367"}, 422),
            ({**backtest, "end": (self.today - timedelta(days=1)).isoformat()}, 422),
            ({**backtest, "start": "2000-01-01", "step_days": "1"}, 422),
            ({**reconcile, "as_of": (self.today + timedelta(days=1)).isoformat()}, 400),
            ({**reconcile, "confirm": "no"}, 400), ({"operation": "reconcile", "as_of": today}, 400),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(self.client.post(detail, fields).status_code, status)
        merged = reverse("enterprise-workbench-customer-detail", args=[self.branch.pk])
        self.assertEqual(self.client.post(merged, backtest).status_code, 409)
        self.assertEqual(self.client.post(merged, reconcile).status_code, 409)
        self.assertFalse(CustomerPrediction.objects.exclude(outcome="pending").exists())

    def test_reconciliation_uses_fresh_authority_and_rolls_back_partial_service_failure(self):
        self.client.force_login(self.owner)
        detail = reverse("enterprise-workbench-customer-detail", args=[self.root.pk])
        reconcile = {"operation": "reconcile", "as_of": self.today.isoformat(), "confirm": "yes"}
        with patch.object(Customer.objects, "select_for_update", side_effect=self._revoke_during_customer_lock):
            self.assertEqual(self.client.post(detail, reconcile).status_code, 403)
        first, second = (action.prediction for action in self.actions[:2])
        first.predicted_on = self.today - timedelta(days=60)
        second.predicted_on = self.today - timedelta(days=50)
        first.save(update_fields=["predicted_on"])
        second.save(update_fields=["predicted_on"])
        save = CustomerPrediction.save

        def fail_second(instance, *args, **kwargs):
            if instance.pk == second.pk:
                raise CustomerError("customer_changed", 409)
            return save(instance, *args, **kwargs)

        self.owner.user_permissions.add(self.grants["change_customeraction"])
        with patch.object(CustomerPrediction, "save", fail_second):
            self.assertEqual(self.client.post(detail, reconcile).status_code, 302)
        self.assertFalse(CustomerPrediction.objects.exclude(outcome="pending").exists())

    def _revoke_during_customer_lock(self):
        self.owner.user_permissions.remove(self.grants["change_customeraction"])
        return Customer.objects.all().select_for_update()

    def test_confirmed_alias_reassignment_changes_only_future_customer_attribution(self):
        self.history_orders()
        alias = CustomerAlias.objects.get(customer=self.branch)
        source = customer_detail_url(self.root)
        fields = reassign_fields(alias, self.other)
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(source)
        self.assertContains(page, "改派别名")
        self.assertContains(page, f'value="{alias.updated_at.isoformat()}"')
        self.assertContains(page, "别名改派只影响新登记的事件")
        self.assertEqual(client.post(source, fields).status_code, 403)
        fields["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        result = client.post(source + "?q=fixture&events=2", fields, follow=True)
        self.assertRedirects(result, source + "?q=fixture&events=2")
        alias.refresh_from_db()
        self.assertEqual(alias.customer_id, self.other.pk)
        self.assertEqual(CustomerEvent.objects.filter(customer=self.branch, alias=alias).count(), 4)
        decision = CustomerAliasDecision.objects.get(alias=alias, decision="reassigned")
        self.assertEqual((decision.from_customer_id, decision.to_customer_id), (self.branch.pk, self.other.pk))
        self.assertEqual(client.post(source, fields).status_code, 409)
        new = self.make_candidate(alias.raw_text)
        result = client.post(self.record_url(new), {
            **self.event_fields(), "csrfmiddlewaretoken": fields["csrfmiddlewaretoken"],
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(CustomerEvent.objects.get(source_candidate=new).customer_id, self.other.pk)

    def test_merge_preserves_original_history_and_aggregates_it_into_the_exact_target(self):
        self.history_orders()
        alias = CustomerAlias.objects.create(customer=self.root, raw_text="源客户别名", normalized_text="源客户别名",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        self.client.force_login(self.owner)
        target = customer_detail_url(self.other)
        fields = merge_fields(self.root)
        old_event_ids = set(CustomerEvent.objects.filter(customer=self.branch).values_list("pk", flat=True))
        old_prediction_ids = set(CustomerPrediction.objects.filter(customer=self.branch).values_list("pk", flat=True))
        initial = self.client.get(target)
        self.assertContains(initial, "把另一个客户合并到当前客户")
        self.assertNotContains(initial, f'<option value="{self.branch.pk}">')
        result = self.client.post(target, fields, follow=True)
        self.assertRedirects(result, target)
        self.assertContains(result, "现有总客户 已合并到当前客户")
        self.assertContains(result, "合成确认说明")
        self.assertEqual(result.context["event_page"].paginator.count, 4)
        alias.refresh_from_db()
        self.root.refresh_from_db()
        self.assertEqual(alias.customer_id, self.other.pk)
        self.assertEqual(self.root.merged_into_id, self.other.pk)
        self.assertEqual(set(CustomerEvent.objects.filter(customer=self.branch).values_list("pk", flat=True)), old_event_ids)
        self.assertEqual(set(CustomerPrediction.objects.filter(customer=self.branch).values_list("pk", flat=True)), old_prediction_ids)
        self.assertContains(self.client.post(target, fields, follow=True), "已按相同方向合并")
        self.assertEqual(CustomerMerge.objects.count(), 1)
        self.assertEqual(self.client.post(target, {**fields, "note": "变更说明"}).status_code, 409)
        stale_target = self.client.post(customer_detail_url(self.root), merge_fields(self.other))
        self.assertContains(stale_target, f'href="{reverse("enterprise-workbench-customers")}"', status_code=409)
        candidate = self.make_candidate(alias.raw_text)
        self.assertEqual(self.client.post(self.record_url(candidate), self.event_fields()).status_code, 302)
        self.assertEqual(CustomerEvent.objects.get(source_candidate=candidate).customer_id, self.other.pk)

    def test_identity_permissions_split_and_malformed_or_stale_operations_leave_rows_intact(self):
        alias = CustomerAlias.objects.create(customer=self.root, raw_text="现有别名", normalized_text="现有别名",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        source, target = customer_detail_url(self.root), customer_detail_url(self.other)
        reassignment, merge = reassign_fields(alias, self.other), merge_fields(self.root)
        for user, can_reassign, can_merge in ((self.alias_owner, True, False), (self.merge_owner, False, True)):
            self.client.force_login(user)
            rows = {row["key"]: row for row in permission_rows(user)}
            self.assertEqual(rows["customer_alias_reassign"]["write"], can_reassign)
            self.assertEqual(rows["customer_merge"]["write"], can_merge)
            page = self.client.get(source)
            (self.assertContains if can_reassign else self.assertNotContains)(page, "改派别名</button>")
            (self.assertContains if can_merge else self.assertNotContains)(page, "确认合并</button>")
            if not can_reassign:
                self.assertEqual(self.client.post(source, reassignment).status_code, 403)
            if not can_merge:
                self.assertEqual(self.client.post(target, merge).status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        for url, fields in ((source, reassignment), (target, merge)):
            self.assertIn(unverified.post(url, fields).status_code, {302, 403})
            for user in (self.reader, *self.nonowners):
                self.client.force_login(user)
                self.assertEqual(self.client.post(url, fields).status_code, 403)
        self.client.force_login(self.owner)
        for url, fields, status in (
            (source, {**reassignment, "target_customer_id": self.root.pk}, 400),
            (source, {**reassignment, "alias_id": "not-an-id"}, 400),
            (source, {**reassignment, "expected_version": "old"}, 409),
            (source, {**reassignment, "expected_customer_id": self.other.pk}, 409),
            (source, {**reassignment, "target_customer_id": self.branch.pk}, 409),
            (target, {**merge, "source_customer_id": self.other.pk}, 400),
            (target, {**merge, "confirm": "no"}, 400),
            (target, {**merge, "note": "a" * 501}, 400),
            (target, {**merge, "source_customer_id": [self.root.pk, self.branch.pk]}, 400),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(self.client.post(url, fields).status_code, status)
        self.assertFalse(CustomerMerge.objects.exists())
        self.assertFalse(CustomerAliasDecision.objects.exists())

    def test_identity_transaction_rolls_back_failed_audit_and_rechecks_permission_after_lock(self):
        alias = CustomerAlias.objects.create(customer=self.root, raw_text="现有别名", normalized_text="现有别名",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        source, target = customer_detail_url(self.root), customer_detail_url(self.other)
        self.client.force_login(self.owner)
        for url, fields in ((source, reassign_fields(alias, self.other)), (target, merge_fields(self.root))):
            with patch("workbench.customers.service._record_alias_decision", side_effect=CustomerError("customer_changed", 409)):
                self.assertEqual(self.client.post(url, fields).status_code, 409)
            alias.refresh_from_db()
            self.root.refresh_from_db()
            self.assertEqual(alias.customer_id, self.root.pk)
            self.assertIsNone(self.root.merged_into_id)
            self.assertFalse(CustomerMerge.objects.exists())
        original = customer_operations._lock_customer_identity

        def revoke():
            original()
            self.owner.user_permissions.remove(self.grants["change_customer"])

        with patch.object(customer_operations, "_lock_customer_identity", revoke):
            self.assertEqual(self.client.post(target, merge_fields(self.root)).status_code, 403)
        self.assertFalse(CustomerMerge.objects.exists())


def customer_detail_url(customer):
    return reverse("enterprise-workbench-customer-detail", args=[customer.pk])


def merge_fields(source):
    return {"operation": "merge_customer", "source_customer_id": source.pk, "confirm": "yes", "note": "合成确认说明"}


def reassign_fields(alias, target):
    return {"operation": "reassign_alias", "alias_id": alias.pk, "expected_customer_id": alias.customer_id,
            "expected_version": alias.updated_at.isoformat(), "target_customer_id": target.pk, "confirm": "yes"}


class EnterpriseCustomerIdentityConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("identity-concurrency-owner")
        self.a, self.b, self.c = (Customer.objects.create(display_name=name) for name in ("合成 A", "合成 B", "合成 C"))

    def race(self, first, second):
        barrier = Barrier(2, timeout=10)
        lock_identity = customer_operations._lock_customer_identity

        def lock():
            barrier.wait()
            lock_identity()

        def submit(url, fields):
            try:
                client = EmailVerifiedClient()
                client.force_login(User.objects.get(pk=self.owner.pk))
                return client.post(url, fields).status_code
            finally:
                connections.close_all()

        with patch.object(customer_operations, "_lock_customer_identity", lock), ThreadPoolExecutor(2) as executor:
            responses = [executor.submit(submit, *operation) for operation in (first, second)]
            return tuple(response.result(timeout=20) for response in responses)

    def test_opposing_concurrent_merges_commit_only_one_direction(self):
        states = self.race((customer_detail_url(self.a), merge_fields(self.b)),
                           (customer_detail_url(self.b), merge_fields(self.a)))
        self.assertCountEqual(states, [302, 409])
        merge = CustomerMerge.objects.get()
        merge.source_customer.refresh_from_db()
        merge.target_customer.refresh_from_db()
        self.assertEqual(merge.source_customer.merged_into_id, merge.target_customer_id)
        self.assertIsNone(merge.target_customer.merged_into_id)

    def test_concurrent_reassignment_and_merge_preserve_serialized_alias_attribution(self):
        alias = CustomerAlias.objects.create(customer=self.a, raw_text="合成并发别名", normalized_text="合成并发别名",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        reassign_status, merge_status = self.race((customer_detail_url(self.a), reassign_fields(alias, self.c)),
                                                (customer_detail_url(self.b), merge_fields(self.a)))
        self.assertIn(reassign_status, (302, 409))
        self.assertEqual(merge_status, 302)
        alias.refresh_from_db()
        self.assertEqual(alias.customer_id, self.c.pk if reassign_status == 302 else self.b.pk)
        self.assertEqual(CustomerMerge.objects.count(), 1)
        self.assertEqual(CustomerAliasDecision.objects.filter(alias=alias).count(), 1)
