"""The conversion form must contain exactly one affirmative customer confirmation."""
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.owner_quotes import create_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class QuoteOrderConfirmationValuesTests(EmailVerifiedTestCase):
    def test_only_one_explicit_customer_confirmation_creates_an_order(self):
        owner = User.objects.create_user(username="synthetic-tier-owner", email="tier@example.test")
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        owner.groups.add(group)
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(owner)
        today = timezone.localdate()
        raw = dict(customer_label="模拟客户", item_label="模拟件", quote_unit="件", quote_currency="CNY",
                   quote_date=today, valid_until=today, basis_date=today, basis_valid_until=today,
                   basis_currency="CNY", basis_evidence="模拟成本", price_precision="2",
                   quantity_1="32", cost_1="3.46", margin_1="20",
                   quantity_2="128", cost_2="3.273", margin_2="20")
        draft, revision, _ = create_quote(owner, raw, uuid4().hex)
        url = f'{reverse("enterprise-trade-operations")}?new=1&quote={draft.pk}&version=1&tier=2'
        self.assertContains(client.get(url), 'name="confirm_quote"')
        form = dict(number="SYN-TIER", due=today + timedelta(days=9),
                    csrfmiddlewaretoken=client.cookies["csrftoken"].value)
        for value in (None, "", "false", "off", "0", ["off", "on"], ["on", "on"]):
            with self.subTest(value=value), transaction.atomic():
                fields = form if value is None else dict(form, confirm_quote=value)
                denied = client.post(url, fields)
                self.assertFalse(TradeOrder.objects.exists())
                self.assertEqual(denied.status_code, 200)
                self.assertIn("confirm_quote", denied.context["new"].errors)
        self.assertEqual(client.post(url, dict(form, confirm_quote="on")).status_code, 302)
        order = TradeOrder.objects.get()
        self.assertEqual((order.owner, order.quote_revision, order.quote_tier), (owner, revision, 2))
