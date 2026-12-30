"""Real owner forms, local-only plans and independent private order evidence."""
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.customer_followups import evaluate_owner_silence_followup, transition_owner_followup_action
from enterprise_portal.models import OwnerCustomerProfile, OwnerCustomerCommunication, OwnerCustomerFollowupActionDecision
from enterprise_portal.testing import EmailVerifiedTestCase, EmailVerifiedClient
from workbench.customers.service import merge_customers
from workbench.models import Customer, OwnerSku
from . import test_customer_evidence_private as evidence


def path(customer):
    return reverse("enterprise-workbench-customer-detail", args=[customer.pk])


class CareTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("care-owner")
        self.other = User.objects.create_superuser("care-other")
        self.client.force_login(self.owner)
        self.customer = Customer.objects.create(display_name="Repeat synthetic")
        self.url = path(self.customer)
        self.directory = reverse("enterprise-workbench-customers")
        self.today = timezone.localdate()
        self.sku = OwnerSku.objects.create(owner=self.owner, sku="BLUE", name="Blue sample")
        self.visit = dict(kind="visit", sku="", due=self.today, interval=30, channel="email", note="Review seasonal demand")
        self.preview = dict(kind="preview", sku=self.sku.sku, due=self.today, interval="", channel="phone", note="New blue")
        self.change("save_profile", status="active", language="es", grade="A", contact_days="124")

    def change(self, operation, expected=302, **values):
        response = self.client.post(self.url, dict(operation=operation, revision=self.page().context["crm_revision"], **values))
        self.assertEqual(response.status_code, expected, operation)
        return response

    def page(self):
        return self.client.get(self.url)

    def care(self):
        return self.page().context["care"]

    def new(self, data, expected=302):
        return self.change("save_care", expected, care_ticket=self.care()["ticket"], **data)

    def test_edit_complete_preview_and_continue_recurring(self):
        self.new(self.visit)
        self.new(self.preview)
        self.new(self.visit, 409)
        self.new(self.preview, 409)
        visit, preview = self.care()["plans"]
        self.assertContains(self.page(), "New blue")
        self.assertContains(self.client.get(self.directory), "共 1 位")
        self.change("save_care", 400, care_ticket=preview["ticket"], **self.visit)
        self.change("save_care", care_ticket=visit["ticket"], **dict(self.visit, interval=14, channel="meeting"))
        self.change("finish_care", 409, care_ticket=preview["ticket"])
        preview, visit = self.care()["plans"]
        self.assertEqual(visit["channel"], "meeting")
        self.change("finish_care", care_ticket=preview["ticket"])
        self.assertEqual(len(self.care()["plans"]), 1)
        visit = self.care()["plans"][0]
        self.change("finish_care", care_ticket=visit["ticket"])
        current = self.care()
        self.assertEqual(current["plans"][0]["due"], (self.today + timedelta(days=14)).isoformat())
        self.assertEqual([r["event"] for r in current["history"]], ["已完成复核", "已完成复核", "已调整"])
        self.change("finish_care", 400, care_ticket=current["plans"][0]["ticket"])
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)

    def test_profile_changes_optout_archive_and_peer(self):
        self.new(self.preview)
        self.change("save_profile", status="active", outreach="stop")
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.assertNotContains(self.page(), 'value="finish_care"')
        self.new(self.visit, 409)
        self.change("finish_care", 409, care_ticket=self.care()["plans"][0]["ticket"])
        self.change("save_profile", status="active", outreach="resume")
        self.change("archive_profile", confirm="yes")
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.change("cancel_care", 409, care_ticket=self.care()["plans"][0]["ticket"])
        self.change("archive_profile", confirm="yes")
        token = self.care()["ticket"]
        self.client.force_login(self.other)
        self.change("save_profile", status="active")
        self.assertNotContains(self.page(), "New blue")
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.change("save_care", 409, care_ticket=token, **self.visit)
        self.new(self.preview, 409)
        self.client.force_login(self.owner)
        self.assertEqual(self.care()["plans"][0]["sku"], "BLUE")

    def test_source_replacement_and_duplicate_submission(self):
        page = self.page()
        payload = dict(operation="save_care", care_ticket=page.context["care"]["ticket"],
                       revision=page.context["crm_revision"], **self.preview)
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        self.assertEqual(self.client.post(self.url, payload).status_code, 409)
        self.sku.delete()
        OwnerSku.objects.create(owner=self.owner, sku="BLUE", name="A different product")
        self.assertContains(self.page(), "商品已变化或停用")
        token = self.care()["plans"][0]["ticket"]
        self.change("finish_care", 409, care_ticket=token)
        self.change("save_care", 409, care_ticket=token, **self.preview)
        self.change("cancel_care", care_ticket=token)
        self.new(self.preview)
        self.assertEqual(self.care()["history"][0]["event"], "已取消")

    def test_wait_and_unreviewed_merged_stop(self):
        self.change("save_profile", status="active", contact_gap=7)
        self.new(dict(self.visit, interval=6), 400)
        self.new(self.visit)
        self.change("log_communication", happened_on=self.today, channel="phone", summary="Actual call")
        self.assertTrue(self.care()["blocked"])
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.change("finish_care", 409, care_ticket=self.care()["plans"][0]["ticket"])
        self.change("save_profile", status="active", contact_gap=0)
        self.assertContains(self.client.get(self.directory), "维护计划到期")
        old = Customer.objects.create(display_name="Merged synthetic")
        prior = OwnerCustomerProfile.objects.create(owner=self.owner, customer=old, details={"outreach": "stop"})
        token = self.care()["plans"][0]["ticket"]
        merge_customers(old.pk, self.customer.pk, "Same synthetic company")
        self.assertTrue(self.care()["blocked"])
        self.assertNotContains(self.client.get(self.directory), "维护计划到期")
        self.change("finish_care", 409, care_ticket=token)
        self.change("save_profile", status="active", outreach="resume", merged_stops=str(prior.pk))
        self.assertFalse(self.care()["blocked"])
        self.change("finish_care", care_ticket=self.care()["plans"][0]["ticket"])

    def test_directory_paging_and_wrong_identity(self):
        self.new(self.visit)
        token = self.care()["ticket"]
        for index in range(12):
            other = Customer.objects.create(display_name=f"Other {index}")
            self.url = path(other)
            self.change("save_profile", status="active")
            self.change("save_care", 409, care_ticket=token, **self.visit)
            self.new(self.visit)
        first = self.client.get(self.directory)
        self.assertContains(first, "共 13 位")
        self.assertContains(first, "?care_page=2")
        second = self.client.get(self.directory + "?care_page=2")
        self.assertContains(second, "上一页维护计划")
        self.assertEqual(len(first.context["care_due"]), 12)
        self.assertEqual(len(second.context["care_due"]), 1)
        self.assertEqual(len({item[0] for page in (first, second) for item in page.context["care_due"]}), 13)

    def test_invalid_fields_and_csrf(self):
        self.new(dict(self.visit, due=self.today - timedelta(days=1)), 400)
        self.new(dict(self.visit, kind="preview"), 400)
        self.new(dict(self.visit, contact="forbidden"), 400)
        self.new(dict(self.preview, interval=3), 400)
        self.new(dict(self.preview, sku="not-found"), 409)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.new(self.visit, 403)
        self.assertFalse(self.care()["plans"])


class CareEvidenceTests(EmailVerifiedTestCase):
    fixture = evidence.PrivateCustomerEvidenceReviewTests
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    _post = staticmethod(fixture._post)
    _workbook = staticmethod(fixture._workbook)
    _owned_inquiry = fixture._owned_inquiry
    _owned_order = fixture._owned_order

    def setUp(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from django.test import override_settings
        from .test_workbooks import initialize_test_store

        super().setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root),
                                            MEDIA_ROOT=root / "media", STATIC_ROOT=root / "static"))
        self.owner.user_permissions.add(Permission.objects.get(
            content_type__app_label="workbench", codename="change_customeraction"))
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)

    def test_accepted_order_and_review_plan_remain_independent(self):
        today = timezone.localdate()
        buyer, _, _ = self._owned_inquiry(order_ref="REPEAT", buyer="Repeat synthetic")
        for age in (37, 27, 17):
            self._owned_order(buyer, today - timedelta(days=age), f"ORD-{age}")
        boundary, none = evaluate_owner_silence_followup(self.owner, buyer.pk, today - timedelta(days=2))
        self.assertEqual(boundary.result, "not_recommended")
        self.assertEqual(float(boundary.input_snapshot["rule"]["threshold_days"]), 15)
        self.assertNotIn("requires_positive_median", boundary.input_snapshot["rule"])
        self.assertIsNone(none)
        old, action = evaluate_owner_silence_followup(self.owner, buyer.pk, today - timedelta(days=1))
        transition_owner_followup_action(self.owner, buyer.pk, action.pk, "suggested", "accept", uuid4().hex)
        url = path(buyer)
        self.assertEqual(self._post(self.client, url, dict(operation="save_profile", revision=0,
                                                           status="active", language="es")).status_code, 302)
        ticket = self.client.get(url).context["care"]["ticket"]
        self.assertEqual(self._post(self.client, url, dict(operation="save_care", revision=1, care_ticket=ticket,
            kind="visit", due=today, interval=10, channel="email", note="Review orders")).status_code, 302)
        new, current = evaluate_owner_silence_followup(self.owner, buyer.pk, today)
        self.assertEqual(len(old.input_snapshot["orders"]), 3)
        self.assertNotEqual(action.pk, current.pk)
        page = self.client.get(url)
        self.assertContains(page, "Review orders")
        self.assertEqual(page.context["update_form"].initial["locale"], "es")
        ticket = page.context["care"]["plans"][0]["ticket"]
        result = self._post(self.client, url, dict(operation="finish_care", revision=2, care_ticket=ticket))
        self.assertEqual(result.status_code, 302)
        self.assertEqual(list(OwnerCustomerFollowupActionDecision.objects.filter(
            action=action).values_list("status", flat=True)), ["accepted"])
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_three_refs_on_one_day_not_a_cycle_and_cache_is_distinct(self):
        from enterprise_portal import customer_followups as rules
        from enterprise_portal.models import OwnerCustomerFollowupPrediction, OwnerCustomerFollowupAction
        from workbench.customers.service import CustomerError

        today = timezone.localdate()
        buyer, _, _ = self._owned_inquiry(order_ref="SAME", buyer="Single day")
        for ref in ("A", "B", "C"):
            self._owned_order(buyer, today - timedelta(days=1), "SAME-" + ref)
        _, _, snapshot, digest, _ = rules._compute(self.owner, buyer.pk, today, historical_rule=True)
        self.assertEqual(float(snapshot["rule"]["threshold_days"]), 0)
        previous = OwnerCustomerFollowupPrediction.objects.create(
            owner=self.owner, customer=buyer, predicted_on=today, rule_id=rules.FOLLOWUP_RULE_ID,
            rule_version=rules.FOLLOWUP_RULE_VERSION, result="recommended", input_snapshot=snapshot, inputs_hash=digest)
        action = OwnerCustomerFollowupAction.objects.create(owner=self.owner, customer=buyer, prediction=previous,
            suggestion="Old suggestion", request_key=uuid4().hex, payload_digest="a"*64)
        self.assertEqual(rules.owner_open_followup_counts(self.owner, [buyer.pk])[buyer.pk], 0)
        self.assertEqual(rules.reorder_review(self.owner, today)["total"], 0)
        self.assertContains(self.client.get(path(buyer)), "无正数翻单周期")
        with self.assertRaises(CustomerError):
            transition_owner_followup_action(self.owner, buyer.pk, action.pk, "suggested", "accept", uuid4().hex)
        corrected, none = evaluate_owner_silence_followup(self.owner, buyer.pk, today)
        self.assertIsNone(none)
        self.assertEqual(corrected.result, "insufficient_data")
        self.assertEqual(corrected.input_snapshot["order_count"], 3)
        self.assertIsNone(corrected.input_snapshot["rule"]["threshold_days"])
        self.assertNotEqual(corrected.inputs_hash, digest)
        self.assertEqual(evaluate_owner_silence_followup(self.owner, buyer.pk, today), (corrected, None))
        self.assertEqual(rules.owner_followup_backtest(self.owner, buyer.pk, today, today)["rows"][0]["result"],
                         "insufficient_data")
        OwnerCustomerFollowupActionDecision.objects.create(owner=self.owner, action=action, expected_status="suggested",
                                                          status="accepted", request_key=uuid4().hex)
        self.assertEqual(rules.owner_open_followup_counts(self.owner, [buyer.pk])[buyer.pk], 1)
        _, done = transition_owner_followup_action(self.owner, buyer.pk, action.pk, "accepted", "complete", uuid4().hex)
        self.assertEqual(done.status, "completed")
        self.assertEqual(OwnerCustomerFollowupAction.objects.count(), 1)
