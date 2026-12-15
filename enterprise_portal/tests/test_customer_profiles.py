from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import User, Permission
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    OwnerCustomerCommunication, OwnerCustomerProfile, OwnerCustomerFollowupAction, OwnerCustomerFollowupPrediction,
)
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, CustomerAlias


class CustomerProfileTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("fixture-crm")
        cls.other = User.objects.create_superuser("fixture-other")
        cls.customer = Customer.objects.create(display_name="合成客户甲")
        cls.directory = reverse("enterprise-workbench-customers")
        cls.detail = reverse("enterprise-workbench-customer-detail", args=[cls.customer.pk])

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def test_creation_and_identity_conflict(self):
        self.assertContains(self.client.get(self.directory), "?new=1")
        self.assertContains(self.client.get(self.directory + "?new=1"), "共享身份")
        payload = {"operation": "create_customer", "display_name": "合成乙", "grade": "A", "status": "active"}
        created = self.client.post(self.directory + "?new=1", payload)
        self.assertEqual(created.status_code, 302)
        self.assertContains(self.client.get(created.url), "客户已建档。")
        self.assertNotContains(self.client.get(created.url), "客户已建档。")
        alias = CustomerAlias.objects.get(raw_text="合成乙")
        self.assertEqual(alias.decision, CustomerAlias.Decision.CONFIRMED)
        self.assertTrue(OwnerCustomerProfile.objects.filter(owner=self.owner, customer=alias.customer).exists())
        self.assertContains(self.client.post(self.directory, payload), "不能重复建档")
        self.assertEqual(Customer.objects.filter(display_name="合成乙").count(), 1)

    def test_tabs_private_profile_contacts_revision_and_archive(self):
        for tab in ("overview", "profile", "analysis"):
            response = self.client.get(self.detail, {"tab": tab})
            self.assertContains(response, f'aria-current="page" data-testid="customer-tab-{tab}"')
            self.assertContains(response, 'class="tab-badge"', count=3)
        save = {"operation": "save_profile", "grade": "A", "status": "lead", "revision": 0,
                "name_en": "Fixture", "tags": "标签甲,标签乙", "country": "合成国"}
        self.assertEqual(self.client.post(self.detail, save).status_code, 302)
        self.assertEqual(self.client.post(self.detail, save).status_code, 409)
        contact = {"operation": "save_contact", "revision": 1, "name": "专用联系人", "is_primary": "on"}
        self.assertEqual(self.client.post(self.detail, contact).status_code, 302)
        self.assertEqual(self.client.post(self.detail, dict(contact, revision=2, name="第二联系人")).status_code, 302)
        p = OwnerCustomerProfile.objects.get()
        self.assertEqual([row["is_primary"] for row in p.contacts], [False, True])
        key = p.contacts[0]["id"]
        self.assertEqual(self.client.post(self.detail, {"operation": "primary_contact", "revision": 3, "contact_id": key}).status_code, 302)
        self.assertEqual(self.client.post(self.detail, {"operation": "change_status", "status": "dormant", "revision": 4}).status_code, 302)
        response = self.client.get(self.directory, {"grade": "A", "status": "dormant", "q": "专用联系人"})
        self.assertContains(response, "合成国")
        filtered = self.client.get(self.detail, {"grade": "A", "status": "dormant", "q": "fixture", "sort": "-last_follow"})
        self.assertIn("grade=A&status=dormant&sort=-last_follow", filtered.context["directory_url"])
        self.assertContains(filtered, 'value="dormant" aria-pressed="true"')
        self.assertContains(self.client.get(self.detail, {"tab": "profile"}), "专用联系人")
        self.assertEqual(self.client.post(self.detail, {"operation": "archive_profile", "revision": 5, "confirm": "yes"}).status_code, 302)
        self.assertContains(self.client.get(self.detail), "已暂停新建议")
        self.assertEqual(self.client.post(self.detail, {"operation": "archive_profile", "revision": 6, "confirm": "yes"}).status_code, 302)
        self.assertNotContains(self.client.get(self.detail), "已暂停新建议")
        self.assertContains(self.client.get(self.detail), "专用联系人")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "专用联系人")
        self.assertEqual(self.client.get(self.directory, {"q": "专用联系人"}).context["page"].paginator.count, 0)
        self.assertEqual(self.client.post(self.detail, dict(contact, contact_id=key, revision=0)).status_code, 409)

    def test_private_rename_preserves_identity_checks_duplicates_and_search(self):
        Customer.objects.create(display_name="SOFT Box")
        payload = {"operation": "save_profile", "revision": 0, "status": "active", "display_name": "Ｓoft   BOX"}
        conflict = self.client.post(self.detail, payload)
        self.assertContains(conflict, "该名称已用于其他客户", status_code=400)
        self.assertFalse(OwnerCustomerProfile.objects.exists())
        self.assertEqual(self.client.post(self.detail, dict(payload, display_name="Private Fixture")).status_code, 302)
        self.assertContains(self.client.get(self.directory, {"q": "Private Fixture"}), "Private Fixture")
        self.assertContains(self.client.get(self.detail), "<strong>Private Fixture</strong>")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.display_name, "合成客户甲")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "Private Fixture")
        self.assertEqual(self.client.get(self.directory, {"q": "Private Fixture"}).context["page"].paginator.count, 0)

    def test_all_open_actions_survive_recent_history_limit(self):
        for index in range(31):
            prediction = OwnerCustomerFollowupPrediction.objects.create(
                owner=self.owner, customer=self.customer, predicted_on=timezone.localdate(),
                rule_id="test", rule_version="fixture", result="recommended", inputs_hash=uuid4().hex,
            )
            OwnerCustomerFollowupAction.objects.create(
                owner=self.owner, customer=self.customer, prediction=prediction, suggestion=f"合成建议 {index}",
                status="suggested" if index else "accepted", request_key=uuid4().hex, payload_digest=uuid4().hex,
            )
        response = self.client.get(self.detail)
        self.assertEqual(response.context["action_open_count"], 31)
        self.assertContains(response, 'data-owner-action=', count=31)
        self.assertContains(response, "合成建议 0")

    def test_log_validation_draft_and_sort(self):
        other = Customer.objects.create(display_name="A")
        today = timezone.localdate()
        payload = {"operation": "log_communication", "revision": 0, "summary": "保留测试草稿",
                   "channel": "phone", "happened_on": today + timedelta(days=1)}
        invalid = self.client.post(self.detail, payload)
        self.assertContains(invalid, "保留测试草稿", status_code=400)
        self.assertContains(invalid, "沟通日期不能晚于今天", status_code=400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.client.post(self.detail, dict(payload, happened_on=today)).status_code, 302)
        self.assertEqual(OwnerCustomerCommunication.objects.get().profile.owner, self.owner)
        for sort in ("name", "-last_follow", "-last_order", "-created"):
            rows = self.client.get(self.directory, {"sort": sort}).context["customers"]
            self.assertEqual(len(rows), 2)
            if sort == "-last_follow":
                self.assertEqual(rows[0]["id"], self.customer.pk)
            elif sort == "name":
                self.assertEqual(rows[0]["id"], other.pk)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "保留测试草稿")

    def test_alias_reader_cannot_mutate_or_see_private_fields(self):
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer, details={"notes": "私密资料"})
        reader = User.objects.create_user("fixture-alias-reader")
        reader.user_permissions.add(*Permission.objects.filter(content_type__app_label="workbench",
                                                               codename__in=["view_customer", "view_customeralias"]))
        self.client.force_login(reader)
        response = self.client.get(self.detail, {"tab": "profile"})
        self.assertNotContains(response, "私密资料")
        self.assertNotContains(response, "客户档案")
        self.assertEqual(self.client.get(self.directory, {"new": 1}).status_code, 403)
        self.assertEqual(self.client.post(self.detail, {"operation": "save_contact", "revision": 0, "name": "甲"}).status_code, 403)
