from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import tests_business
from enterprise_portal.models import OwnerCustomerFollowupAction, OwnerCustomerFollowupPrediction
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.customers.service import FOLLOWUP_RULE_ID, FOLLOWUP_RULE_VERSION
from workbench.models import Customer, CustomerAction, CustomerAlias, CustomerEvent, CustomerPrediction


class EnterpriseCustomerInsightsTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.owner = User.objects.create_user("customer-insights-owner")
        owner_group = Group.objects.create(name="企业老板")
        owner_group.permissions.add(
            Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_business_data"),
            Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_all_enterpriseentry"),
        )
        cls.owner.groups.add(owner_group)
        cls.member = User.objects.create_user("customer-insights-member")
        cls.registrar = User.objects.create_user("customer-insights-registrar")
        cls.tech = User.objects.create_user("customer-insights-tech")
        cls.registrar.groups.add(Group.objects.create(name="工厂登记员"))
        cls.tech.groups.add(Group.objects.create(name="服务运维员"))
        cls.alias_grant = Permission.objects.get(content_type__app_label="workbench", codename="view_customeralias")
        for user in (cls.member, cls.registrar, cls.tech):
            user.user_permissions.add(*Permission.objects.filter(
                content_type__app_label="workbench", codename__in=["view_customer", "view_customerevent"],
            ))
        for user in (cls.registrar, cls.tech):
            user.user_permissions.add(cls.alias_grant, *owner_group.permissions.all())

        event, _ = tests_business.EnterpriseBusinessTests.quote()
        cls.canonical = Customer.objects.create(display_name="合成归并总客户")
        intermediate = Customer.objects.create(display_name="合成归并中间", merged_into=cls.canonical)
        Customer.objects.filter(pk=event.customer_id).update(merged_into=intermediate)
        cls.reassigned = Customer.objects.create(display_name="合成改派接收者")
        CustomerAlias.objects.filter(pk=event.alias_id).update(
            raw_text="已改派简称", normalized_text="已改派简称", customer=cls.reassigned,
        )
        CustomerAlias.objects.create(
            customer_id=event.customer_id, raw_text="归并族 ^%_ 别名", normalized_text="归并族 ^%_ 别名",
            decision=CustomerAlias.Decision.CONFIRMED,
        )
        CustomerAlias.objects.create(
            customer_id=event.customer_id, raw_text="第二个确认别名", normalized_text="第二个确认别名",
            decision=CustomerAlias.Decision.CONFIRMED,
        )
        CustomerAlias.objects.create(raw_text="未确认测试短名", normalized_text="未确认测试短名")

        event_date = cls.today - timedelta(days=5)
        cls.last_order = event_date
        # Direct bulk inserts model legacy/unknown values while preserving historical attribution.
        CustomerEvent.objects.bulk_create([
            CustomerEvent(
                customer_id=event.customer_id, alias_id=event.alias_id,
                source_candidate_id=event.source_candidate_id, event_type=kind,
                occurred_on=occurred_on, payload={"secret": "payload-sentinel"},
                source_refs={"secret": "source-refs-sentinel"}, dedupe_key=uuid4().hex,
            )
            for kind, occurred_on in [
                (CustomerEvent.Kind.ORDER, event_date),
                (CustomerEvent.Kind.REPLY, cls.today + timedelta(days=1)),
                ("unknown_kind", cls.today),
            ]
        ])
        cls.legacy_suggestion = "建议跟进：已沉默 24 天，历史下单间隔中位数 7.5 天，覆盖 3 笔订单。"
        for customer_id, rule, result, suggestion, status in (
            (event.customer_id, FOLLOWUP_RULE_ID, "recommended", cls.legacy_suggestion, "accepted"),
            (cls.reassigned.pk, FOLLOWUP_RULE_ID, "recommended", "bad-cross-customer", "suggested"),
            (event.customer_id, "unknown_rule", "recommended", "bad-unknown-rule", "suggested"),
            (event.customer_id, FOLLOWUP_RULE_ID, "recommended", "bad-status", "unknown"),
            (event.customer_id, FOLLOWUP_RULE_ID, "recommended", "unsafe-freeform-suggestion", "completed"),
        ):
            prediction = CustomerPrediction.objects.create(
                customer_id=customer_id, prediction_type="silence_followup", predicted_on=cls.today,
                rule_id=rule, rule_version=FOLLOWUP_RULE_VERSION, result=result,
                input_snapshot={"sensitive": "prediction-snapshot-sentinel"}, inputs_hash=uuid4().hex,
            )
            CustomerAction.objects.create(
                customer_id=event.customer_id, prediction=prediction, action_type="follow_up",
                status=status, suggestion=suggestion, note="follow-up-note-sentinel", due_on=cls.today,
            )
        Customer.objects.bulk_create([Customer(display_name=f"分页客户 {index:02d}") for index in range(28)])

    def test_return_to_directory_and_overview_revalidates_same_scope_only(self):
        from enterprise_portal.policy import ui_policy_snapshot
        self.client.force_login(self.owner)
        for name in ("enterprise-workbench-customers", "enterprise-workbench-overview"):
            page = reverse(name)
            initial = self.client.get(page)
            self.assertContains(initial, "data-panel-version=")
            self.assertNotContains(initial, "&lt;section class=")
            headers = {"HTTP_X_TRADELOOM_PANEL": ui_policy_snapshot(self.owner)["ui_revision"],
                       "HTTP_X_TRADELOOM_VERSION": initial.context["snapshot_version"]}
            self.assertEqual(self.client.get(page, **headers).status_code, 204)
            headers["HTTP_X_TRADELOOM_VERSION"] = "0" * 64
            changed = self.client.get(page, **headers)
            self.assertEqual(changed.status_code, 200)
            self.assertNotIn("<form", changed.json()["html"])
            self.assertIn("no-store", changed["Cache-Control"])
            headers["HTTP_X_TRADELOOM_PANEL"] = "incorrect-scope"
            self.assertEqual(self.client.get(page, **headers).status_code, 403)

    def test_owner_reads_only_registered_facts_and_preserves_historical_attribution(self):
        self.client.force_login(self.owner)
        directory = reverse("enterprise-workbench-customers")
        detail = reverse("enterprise-workbench-customer-detail", args=[self.canonical.pk])
        listing = self.client.get(directory, {"q": "%_"})
        self.assertContains(listing, "客户洞察")
        self.assertEqual(listing.context["page"].paginator.count, 1)
        row = listing.context["customers"][0]
        self.assertEqual((row["event_count"], row["last_order"]), (2, self.last_order))
        self.assertEqual(row["open_actions"], 0)
        self.assertContains(listing, detail + "?q=%25_")
        response = self.client.get(detail, {"q": "归并族", "page": "2"})
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(list(response.context["aliases"]), ["归并族 ^%_ 别名", "第二个确认别名"])
        self.assertEqual(response.context["event_page"].paginator.count, 2)
        self.assertEqual(response.context["last_order"], self.last_order)
        self.assertEqual(response.context["actions"], [])
        self.assertContains(response, "page=2")
        for forbidden in (
            "unknown_kind", "payload-sentinel", "source-refs-sentinel", "private-source",
            "private-notes-never-returned", "125.00", "bad-cross-customer", "bad-unknown-rule", "bad-status",
            "unsafe-freeform-suggestion", "prediction-snapshot-sentinel", "follow-up-note-sentinel", "已改派简称",
            self.legacy_suggestion,
        ):
            self.assertNotContains(response, forbidden)
        self.assertEqual(self.client.post(detail).status_code, 403)
        self.assertEqual(self.client.get(detail, {"raw": 1}).status_code, 400)
        other = self.client.get(reverse("enterprise-workbench-customer-detail", args=[self.reassigned.pk]))
        self.assertContains(other, "已改派简称")
        self.assertEqual(other.context["event_page"].paginator.count, 0)
        self.assertEqual(self.client.get(directory, {"q": "未确认测试短名"}).context["page"].paginator.count, 0)
        page = self.client.get(directory, {"q": "分页客户", "page": 2})
        self.assertEqual(page.context["page"].paginator.count, 28)
        self.assertEqual(len(page.context["customers"]), 3)

    def test_owner_directory_and_detail_scope_followup_actions_to_the_current_owner(self):
        other_owner = User.objects.create_user("customer-insights-other-owner")
        other_owner.groups.add(self.owner.groups.get(name="企业老板"))
        status = OwnerCustomerFollowupAction.Status
        for owner, state, suggestion in (
            (self.owner, status.ACCEPTED, "本负责人已采纳的跟进建议"),
            (self.owner, status.COMPLETED, "本负责人已完成的跟进建议"),
            (other_owner, status.SUGGESTED, "其他负责人私有的跟进建议"),
        ):
            prediction = OwnerCustomerFollowupPrediction.objects.create(
                owner=owner, customer=self.canonical, predicted_on=self.today,
                rule_id=FOLLOWUP_RULE_ID, rule_version=FOLLOWUP_RULE_VERSION,
                result=OwnerCustomerFollowupPrediction.Result.RECOMMENDED, inputs_hash=uuid4().hex,
            )
            OwnerCustomerFollowupAction.objects.create(
                owner=owner, customer=self.canonical, prediction=prediction, status=state, suggestion=suggestion,
                request_key=uuid4().hex, payload_digest=uuid4().hex,
            )

        self.client.force_login(self.owner)
        directory = self.client.get(reverse("enterprise-workbench-customers"), {"q": self.canonical.display_name})
        self.assertEqual(directory.context["customers"][0]["open_actions"], 1)

        response = self.client.get(reverse("enterprise-workbench-customer-detail", args=[self.canonical.pk]))
        self.assertCountEqual([action.status for action in response.context["actions"]], [status.ACCEPTED, status.COMPLETED])
        self.assertContains(response, "本负责人已采纳的跟进建议")
        self.assertContains(response, "本负责人已完成的跟进建议")
        self.assertNotContains(response, "其他负责人私有的跟进建议")

    def test_customer_charts_use_authorized_events_across_timeline_pages(self):
        current_month = self.today.replace(day=1)
        previous_month = (current_month - timedelta(days=1)).replace(day=1)
        old_day = current_month - timedelta(days=366)
        canonical = Customer.objects.create(display_name="Chart customer")
        child = Customer.objects.create(display_name="Merged chart customer", merged_into=canonical)
        facts = [(child.pk, CustomerEvent.Kind.INQUIRY, current_month)] * 26 + [
            (canonical.pk, CustomerEvent.Kind.ORDER, previous_month),
            (canonical.pk, CustomerEvent.Kind.ORDER, old_day),
            (self.reassigned.pk, CustomerEvent.Kind.ISSUE, current_month),
            (canonical.pk, CustomerEvent.Kind.REPLY, self.today + timedelta(days=1)),
            (canonical.pk, "unknown_kind", current_month),
        ]
        rows = []
        for customer_id, kind, day in facts:
            event, _ = tests_business.EnterpriseBusinessTests.quote()
            rows.append(CustomerEvent(
                customer_id=customer_id, alias_id=event.alias_id, source_candidate_id=event.source_candidate_id,
                event_type=kind, occurred_on=day, payload={"secret": "chart-payload"}, dedupe_key=uuid4().hex,
            ))
        CustomerEvent.objects.bulk_create(rows)
        self.client.force_login(self.owner)
        url = reverse("enterprise-workbench-customer-detail", args=[canonical.pk])
        response = self.client.get(url, {"events": 2})
        self.assertEqual(response.context["event_page"].number, 2)
        self.assertContains(response, "<h2>事件构成</h2>", html=True)
        self.assertContains(response, '<dt>订单</dt><dd class="count-badge">2</dd>', html=True)
        self.assertContains(response, '<div class="activity-column"', count=12)
        self.assertContains(response, f'title="{current_month:%Y-%m}：26 个事件，0 笔订单"')
        self.assertContains(response, f'title="{previous_month:%Y-%m}：1 个事件，1 笔订单"')
        self.assertNotContains(response, f'title="{old_day:%Y-%m}：')
        self.assertNotContains(response, "chart-payload")
        self.assertEqual(
            {row["key"]: row["count"] for row in response.context["event_breakdown"]},
            {"inquiry": 26, "quotation": 0, "order": 2, "issue": 0, "reply": 0},
        )

    def test_directory_alias_permissions_and_live_revocation(self):
        self.client.force_login(self.member)
        directory = reverse("enterprise-workbench-customers")
        detail = reverse("enterprise-workbench-customer-detail", args=[self.canonical.pk])
        with CaptureQueriesContext(connection) as queries:
            listing = self.client.get(directory, {"q": "归并族"})
        self.assertContains(listing, "客户名录")
        self.assertEqual(listing.context["page"].paginator.count, 0)
        self.assertFalse(any("workbench_customeralias" in query["sql"] or "workbench_customerevent" in query["sql"]
                             for query in queries.captured_queries))
        self.assertEqual(self.client.get(detail).status_code, 403)
        self.assertContains(self.client.get(directory, {"q": "合成归并总"}), self.canonical.display_name)
        self.assertContains(self.client.get(reverse("enterprise-workbench-overview")), directory)
        self.member.user_permissions.add(self.alias_grant)
        self.assertContains(self.client.get(directory, {"q": "归并族"}), detail)
        with CaptureQueriesContext(connection) as queries:
            alias_detail = self.client.get(detail)
        self.assertContains(alias_detail, "归并族 ^%_ 别名")
        self.assertNotContains(alias_detail, "事件构成")
        self.assertNotContains(alias_detail, "近 12 个月活动")
        self.assertNotContains(alias_detail, "事件时间线")
        self.assertNotContains(alias_detail, "跟进建议")
        self.assertFalse(any("workbench_customerevent" in query["sql"] or "workbench_customeraction" in query["sql"]
                             for query in queries.captured_queries))
        policy_url = reverse("enterprise-capabilities") + "?ui=1"
        before = self.client.get(policy_url).json()
        self.member.user_permissions.remove(self.alias_grant)
        after = self.client.get(policy_url).json()
        self.assertNotEqual(before["ui_revision"], after["ui_revision"])
        self.assertTrue(before["capabilities"]["customer_alias_data"])
        self.assertFalse(after["capabilities"]["customer_alias_data"])
        self.assertEqual(self.client.get(detail).status_code, 403)

    def test_registrar_ops_and_unverified_sessions_cannot_read_customer_pane(self):
        directory = reverse("enterprise-workbench-customers")
        detail = reverse("enterprise-workbench-customer-detail", args=[self.canonical.pk])
        for user in (self.registrar, self.tech):
            self.client.force_login(user)
            for url in (directory, detail):
                self.assertEqual(self.client.get(url).status_code, 403)
        plain = Client()
        plain.force_login(self.owner)
        for url in (directory, detail):
            self.assertEqual(plain.get(url).status_code, 302)
