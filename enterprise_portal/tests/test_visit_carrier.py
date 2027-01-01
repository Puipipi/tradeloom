"""Carrier and number together identify a delivery in a private visit record."""
from html import unescape

from django.urls import reverse

from enterprise_portal.models import OwnerCustomerProfile, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_visit_rebinding as visits
from .test_trade_handoff import day


class VisitCarrierTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(visits.VisitRebindingTests.setUpTestData.__func__)
    verified_client = visits.VisitRebindingTests.verified_client
    step_url = visits.VisitRebindingTests.step_url
    step = visits.VisitRebindingTests.step
    lead = visits.VisitRebindingTests.lead
    style = visits.VisitRebindingTests.style
    sample = visits.VisitRebindingTests.sample
    visit = visits.VisitRebindingTests.visit

    def test_same_number_different_carriers_keep_current_buyer_and_exact_waybill(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.order = TradeOrder.objects.create(owner=self.owner, customer="Desk", number="Visit-Carrier",
                                               currency="CNY", due=day(20))
        self.url = self.step_url("lead")
        a, b = [OwnerCustomerProfile.objects.create(owner=self.owner, customer=Customer.objects.create(
            display_name=name)) for name in ("Buyer A", "Buyer B")]

        def dispatch(sample, carrier, **changes):
            return self.step("sample", action="parcel", swatches=[sample.pk], carrier=carrier, tracking="REF-7",
                             sent=day(-2), wait_days=2, postage=8, outcome="待回访", **changes)

        self.lead(a.customer_id, "A booth")
        self.style("Old design")
        old = self.sample("S1")
        first = dispatch(old, "Old courier")
        self.lead(b.customer_id, "B booth")
        style = self.style("Current design")
        sample = self.sample("S1")
        one = dispatch(sample, "Fair desk")
        two = dispatch(sample, "Parcel & Co")
        latest = dispatch(sample, "Parcel & Co", editing=two.pk, signed=day(-1))
        dispatch(old, "Old courier", editing=first.pk, signed=day(-1))

        page = self.client.get(self.url)
        choices = dict(page.context["visit_form"].fields["visit_samples"].choices)
        self.assertEqual(set(choices), {str(sample.pk)})
        result = self.visit(b, style, sample)
        self.assertEqual(result.status_code, 302)
        self.assertFalse(a.communications.exists())
        saved = b.communications.get().summary
        for surface, text in (("picker", choices[str(sample.pk)]), ("saved", saved),
                              ("reopened", unescape(self.client.get(result.url).content.decode()))):
            with self.subTest(surface=surface):
                self.assertIn(f"Fair desk · REF-7（运单 #{one.pk}）", text)
                self.assertIn(f"Parcel & Co · REF-7（运单 #{latest.pk}）", text)
                self.assertNotIn(f"（运单 #{two.pk}）", text)
                self.assertNotIn("Old courier", text)
