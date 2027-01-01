"""Owner wage reconciliation requires a single, explicit checked control."""
from datetime import date
from decimal import Decimal
import re

from django.db import transaction
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_wage_reconciliation as wages


class WageConfirmationValuesTests(EmailVerifiedTestCase):
    base = wages.WageReconciliationTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    report = base.report

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="SYN-W", customer="模拟",
                                               currency="USD", due=date(2030, 10, 20))
        self.plan = self.order.steps.create(actor=self.owner, kind="plan", details=dict(item="A", process="点数"))
        self.row = self.report(when="2030-10-05", hours="1.25", good=25)
        self.url = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=report&wages=1"
        self.fields = dict(action="work_rate", report_id=self.row.pk, method="按人时", wage_rate="7.50",
                           payee="模拟小组", shift="早班", evidence="模拟依据", revision=self.order.revision,
                           csrfmiddlewaretoken=self.csrf)

    def unchecked(self, page):
        self.assertEqual(page.status_code, 200)
        fields = re.findall(r'<input [^>]*name="confirm"[^>]*>', page.content.decode())
        self.assertEqual(len(fields), 1)
        self.assertIn('type="checkbox"', fields[0])
        self.assertNotIn("checked", fields[0])
        value = re.search(r'value="([^"]*)"', fields[0])
        self.assertEqual(value[1] if value else "on", "on")

    def test_missing_negative_and_repeated_confirmation_cannot_set_a_rate(self):
        self.unchecked(self.client.get(self.url))
        for value in (None, "", "false", "off", "0", "1", "true", "yes", ["off", "on"], ["on", "off"], ["on", "on"]):
            with self.subTest(value=value), transaction.atomic():
                data = self.fields if value is None else dict(self.fields, confirm=value)
                response = self.client.post(self.url, data)
                self.order.refresh_from_db()
                self.assertFalse(self.order.steps.filter(kind="work_rate").exists())
                self.assertEqual(self.order.revision, self.fields["revision"])
                self.unchecked(response)
                self.assertIn("confirm", response.context["form"].errors)
                self.assertEqual((response.context["remaining"], response.context["subtotal"]), (1, 0))

    def test_confirmed_correction_needs_owner_current_revision_and_one_check(self):
        checked = dict(self.fields, confirm="on")
        self.assertEqual(self.client.post(self.url, checked).status_code, 302)
        first = self.order.steps.get(kind="work_rate")
        self.assertEqual((first.actor, first.details["quantity"], first.details["amount"]), (self.owner, "1.25", "9.38"))
        self.order.refresh_from_db()
        revision = self.order.revision
        self.assertEqual(revision, self.fields["revision"] + 1)
        edit = dict(checked, revision=revision, method="按合格件", wage_rate="0.335", evidence="模拟更正")
        other, csrf = self.verified_client(self.other_owner)
        self.assertEqual(other.post(self.url, dict(edit, csrfmiddlewaretoken=csrf)).status_code, 404)
        self.assertContains(self.client.post(self.url, checked), "请刷新")
        rejected = self.client.post(self.url, dict(edit, confirm=["on", "on"]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertEqual(self.order.steps.get(kind="work_rate"), first)
        self.unchecked(rejected)
        self.assertEqual(rejected.context["subtotal"], Decimal("9.38"))

        self.assertEqual(self.client.post(self.url, edit).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual((self.order.owner, self.order.revision), (self.owner, revision + 1))
        rows = self.order.steps.filter(kind="work_rate").order_by("pk")
        self.assertEqual([(r.actor, r.details["quantity"], r.details["amount"]) for r in rows],
                         [(self.owner, "1.25", "9.38"), (self.owner, "25", "8.38")])
        self.assertEqual(self.client.get(self.url).context["subtotal"], Decimal("8.38"))
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
