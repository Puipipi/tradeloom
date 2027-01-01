"""Owner-private status and historical dates must stay with their customer."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_contacts import followups
from workbench.models import Customer


class ReminderIdentityTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("fixture-reminder")
        self.client.force_login(self.owner)
        self.a, self.b = [Customer.objects.create(display_name="Twin") for _ in range(2)]
        self.today = timezone.localdate()
        self.later = self.today + timedelta(days=4)

    def url(self, customer):
        return reverse("enterprise-workbench-customer-detail", args=[customer.pk])

    def log(self, customer, revision, due, summary):
        result = self.client.post(self.url(customer), dict(
            operation="log_communication", revision=revision, channel="phone", summary=summary,
            happened_on=self.today, next_follow_up_on=due or ""))
        self.assertEqual(result.status_code, 302)
        return result.url

    def test_receipt_is_private_to_the_saved_customer(self):
        target = self.log(self.a, 0, self.later, "Fixture A")
        other = self.client.get(self.url(self.b))
        self.assertNotContains(other, "沟通记录已保存。")
        self.assertNotContains(other, "Fixture A")
        self.assertContains(self.client.get(target), "沟通记录已保存。", count=1)
        self.assertNotContains(self.client.get(self.url(self.a)), "沟通记录已保存。")
        self.assertEqual(OwnerCustomerCommunication.objects.get().profile.customer_id, self.a.pk)

    def test_replaced_and_cleared_dates_are_history_only(self):
        self.log(self.a, 0, self.today, "First actual call")
        target = self.log(self.a, 1, self.later, "Second actual call")
        page = self.client.get(target)
        self.assertContains(page, f'下次跟进 {self.later}')
        self.assertNotContains(page, f'下次跟进 {self.today}')
        self.assertContains(page, f'当时计划 {self.today}')
        self.log(self.a, 2, None, "No further date")
        fresh = EmailVerifiedClient()
        fresh.force_login(self.owner)
        page = fresh.get(self.url(self.a))
        self.assertNotContains(page, 'class="followup-next"')
        self.assertNotContains(page, f'下次跟进 {self.later}')
        self.assertContains(page, f'当时计划 {self.later}')
        self.assertFalse(followups(self.owner, self.later)[1].exists())
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 3)

    def test_merged_history_cannot_supply_the_current_reminder(self):
        self.log(self.a, 0, self.later, "Current customer")
        prior = Customer.objects.create(display_name="Prior", merged_into=self.a)
        profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=prior)
        OwnerCustomerCommunication.objects.create(profile=profile, happened_on=self.today,
            channel="phone", summary="Historical customer", next_follow_up_on=self.today)
        page = self.client.get(self.url(self.a))
        self.assertContains(page, "Historical customer")
        self.assertContains(page, f'class="followup-next">下次跟进 {self.later}')
        self.assertNotContains(page, f'下次跟进 {self.today}')
        self.assertContains(page, f'当时计划 {self.today}')
        self.assertEqual(followups(self.owner, self.later)[1].get().customer_id, self.a.pk)
