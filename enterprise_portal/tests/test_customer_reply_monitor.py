"""Manual, owner-only response evidence, independent of purchase history."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.customers.service import merge_customers
from workbench.models import Customer, OwnerSku
from .test_manual_customer_followup import FollowupControls


def path(customer):
    return reverse("enterprise-workbench-customer-detail", args=[customer.pk])


class ReplyMonitorTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("reply-owner")
        self.other = User.objects.create_superuser("reply-other")
        self.client.force_login(self.owner)
        self.customer = Customer.objects.create(display_name="无订单测试")
        self.url = path(self.customer)
        self.today = timezone.localdate()

    def log(self, revision, days, direction=None, *, url=None, status=302, **values):
        data = dict(operation="log_communication", revision=revision,
                    happened_on=self.today - timedelta(days=days), channel="email", summary="合成记录")
        if direction is not None:
            data["direction"] = direction
        result = self.client.post(url or self.url, dict(data, **values))
        self.assertEqual(result.status_code, status)
        return result

    def monitor(self, text):
        page = self.client.get(self.url)
        self.assertContains(page, text)
        status = page.context["reply_monitor"]
        self.assertIn(text, status["status"])
        return status

    def test_cold_prospect_across_channels_and_profile_edits(self):
        self.assertIsNone(self.monitor("未登记我方联系")["inbound"])
        controls = FollowupControls(self.client.get(self.url))
        self.assertEqual(controls.controls["direction"][0][0], "select")
        self.log(0, 745, "outbound", summary="首封样品单")
        self.assertEqual(self.monitor("尚无客户回应记录")["elapsed"], 745)
        self.log(1, 755, "inbound", channel="phone")
        self.assertEqual(self.monitor("尚无客户回应记录")["inbound"], self.today - timedelta(days=755))
        self.log(2, 3, "inbound", channel="whatsapp")
        self.monitor("已有客户回应记录")
        self.assertEqual(self.client.post(self.url, dict(
            operation="save_profile", revision=3, status="lead", country="模拟市场")).status_code, 302)
        self.assertEqual(self.monitor("已有客户回应记录")["elapsed"], 745)
        self.log(4, 1, "outbound", channel="meeting")
        self.assertEqual(self.monitor("尚无客户回应记录")["elapsed"], 1)
        profile = OwnerCustomerProfile.objects.get()
        self.assertEqual((profile.status, profile.revision), ("lead", 5))
        self.assertEqual(profile.communications.order_by("pk").first().summary, "首封样品单")
        self.assertFalse(mail.outbox)

    def test_same_day_both_orders_and_backfill(self):
        self.log(0, 9, "outbound")
        self.log(1, 9, "inbound")
        self.monitor("先后顺序不明")
        self.log(2, 5, "inbound")
        self.monitor("已有客户回应记录")
        self.log(3, 5, "outbound")
        self.monitor("先后顺序不明")
        self.log(4, 10, "inbound")
        self.monitor("先后顺序不明")

    def test_no_text_inference_or_history_cutoff(self):
        self.log(0, 70, "outbound")
        profile = OwnerCustomerProfile.objects.get()
        for n in range(51):
            OwnerCustomerCommunication.objects.create(
                profile=profile, happened_on=self.today - timedelta(days=n + 1),
                channel="email", summary="已回复 / customer replied / outbound")
        observed = self.monitor("方向未注明")
        self.assertEqual(observed["elapsed"], 70)
        self.assertIsNone(observed["inbound"])
        self.log(1, 0, "inbound")
        self.monitor("已有客户回应记录")
        self.log(2, 0, summary="已发送")
        self.monitor("方向未注明")
        self.assertEqual(len(OwnerCustomerProfile.objects.get().details["contact_directions"]), 2)

    def test_merged_logs_and_stop_are_owner_private(self):
        old = Customer.objects.create(display_name="模拟旧名")
        self.log(0, 8, "outbound", url=path(old), summary="原档案私密样本")
        self.assertEqual(self.client.post(path(old), dict(
            operation="save_profile", revision=1, status="lead", outreach="stop")).status_code, 302)
        merge_customers(old.pk, self.customer.pk, "same buyer")
        self.assertEqual(self.monitor("尚无客户回应记录")["elapsed"], 8)
        self.log(0, 2, "inbound", status=400, next_follow_up_on=self.today)
        self.log(0, 2, "inbound", channel="phone")
        self.monitor("已有客户回应记录")
        self.assertContains(self.client.get(self.url), "已暂停主动联系")
        self.client.force_login(self.other)
        self.assertIsNone(self.monitor("未登记我方联系")["inbound"])
        self.assertNotContains(self.client.get(self.url), "原档案私密样本")
        self.log(0, 0, "outbound")
        self.monitor("尚无客户回应记录")
        self.client.force_login(self.owner)
        self.monitor("已有客户回应记录")

    def test_direction_cannot_override_interval_or_start_draft(self):
        OwnerSku.objects.create(owner=self.owner, sku="RIBBON")
        self.assertEqual(self.client.post(self.url, dict(
            operation="save_profile", revision=0, status="lead", contact_gap=7)).status_code, 302)
        self.log(1, 1, "outbound")
        self.log(2, 0, "inbound", next_follow_up_on=self.today + timedelta(days=6), status=400)
        self.monitor("尚无客户回应记录")
        self.log(2, 0, "inbound", next_follow_up_on=self.today + timedelta(days=7))
        self.log(3, 30, "outbound", next_follow_up_on=self.today + timedelta(days=6), status=400)
        self.monitor("已有客户回应记录")
        draft = self.client.post(self.url, dict(operation="preview_update", revision=3, sku="RIBBON",
                                               product="Tape", topic="new", locale="es"))
        self.assertEqual(draft.status_code, 409)
        self.assertFalse(mail.outbox)

    def test_invalid_stale_or_injected_direction_never_relabels(self):
        self.log(0, 5, summary="outbound yesterday")
        self.monitor("未登记我方联系")
        self.log(1, 2, "sent", status=400)
        self.log(1, 1, ["outbound", "inbound"], status=400)
        self.log(0, 1, "outbound", status=409)
        result = self.client.post(self.url, dict(operation="save_profile", revision=1, status="lead",
                                                contact_directions="inbound"))
        self.assertEqual(result.status_code, 400)
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 1)
        self.monitor("未登记我方联系")
