"""A visit belongs to the current buyer segment of one order."""
from django.urls import reverse

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_handoff as flow
from .test_trade_handoff import day


class VisitRebindingTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.a, self.b = [OwnerCustomerProfile.objects.create(owner=self.owner,
            customer=Customer.objects.create(display_name=name)) for name in ("Buyer A", "Buyer B")]
        response = self.client.post(self.ops, dict(number="Visit-1", customer="Desk", currency="CNY",
                                    due=day(20), csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner)
        self.url = self.step_url("lead")
        self.lead("", "Origin-A")
        self.old_style = self.style("Old style")
        self.old_sample = self.sample("Sample-A")
        self.old_parcel = self.parcel(self.old_sample, "Parcel-A")
        self.lead(self.a.customer_id, "First link")

    def lead(self, link, source):
        self.step("lead", buyer_record=link, channel="展会", segment="批发商", source=source,
                  stage="已联系", next_date=day(2), action="Note " + source)

    def style(self, name, item="ST"):
        return self.step("design", item=item, name=name, request="test", spec="25mm",
                         color="red", qty=100, per_box=50, sample=name)

    def sample(self, name):
        return self.step("sample", item="ST", sample_id=name, edition="新制", plate=0, film=0,
                         proof_fee=10, payer="自担")

    def parcel(self, sample, tracking):
        return self.step("sample", action="parcel", swatches=[sample.pk], tracking=tracking,
                         carrier="Local", sent=day(-2), wait_days=2, postage=8, outcome="待回访")

    def visit(self, profile, style, *samples, **changes):
        data = dict(visit="save", revision=self.order.revision, csrfmiddlewaretoken=self.csrf,
                    visit_target=f"{profile.pk}:{profile.revision}", visit_styles=[str(style.pk)],
                    happened_on=day(), next_follow_up_on=day(2), summary="Actual visit", visit_confirm="yes")
        if samples:
            data["visit_samples"] = [str(row.pk) for row in samples]
        return self.client.post(self.url, dict(data, **changes))

    def test_first_link_repeat_and_blank_preserve_unbound_history(self):
        self.lead(self.a.customer_id, "Repeat")
        self.lead("", "Latest")
        self.assertEqual(self.visit(self.a, self.old_style, self.old_sample).status_code, 302)
        summary = self.a.communications.get().summary
        for token in ("Origin-A", "Latest", "Sample-A", "Parcel-A"):
            self.assertIn(token, summary)

    def test_change_requires_current_style_and_rejects_old_form(self):
        old_revision = self.order.revision
        self.lead(self.b.customer_id, "Origin-B")
        page = self.client.get(self.url)
        self.assertNotContains(page, 'id="visit-form"')
        self.assertContains(page, "款式与包装")
        self.assertEqual(self.visit(self.b, self.old_style, revision=old_revision).status_code, 409)
        self.assertEqual(self.visit(self.b, self.old_style, self.old_sample).status_code, 409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_same_code_new_design_excludes_old_optional_sample_and_source(self):
        self.lead(self.b.customer_id, "Origin-B")
        style = self.style("New style")
        self.lead(self.b.customer_id, "Repeat")
        self.lead("", "Latest-B")
        page = self.client.get(self.url)
        form = page.context["visit_form"]
        self.assertNotIn("visit_samples", form.fields)
        self.assertEqual(form["summary"].value(), "Note Latest-B")
        self.assertNotIn("Origin-A", page.context["visit_source"])
        self.assertContains(self.visit(self.b, style, self.old_sample), "请刷新后重新核对款式和寄样记录", status_code=400)
        self.assertEqual(self.visit(self.a, style).status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.visit(self.b, style).status_code, 302)
        summary = self.b.communications.get().summary
        self.assertIn("Origin-B", summary)
        self.assertIn("Latest-B", summary)
        self.assertNotIn("Origin-A", summary)
        self.assertFalse(self.a.communications.exists())

    def test_current_samples_only_even_if_an_old_waybill_was_edited(self):
        other = self.style("A-only style", "OLD")
        self.lead(self.b.customer_id, "Origin-B")
        style = self.style("New style")
        sample = self.sample("Sample-B")
        self.parcel(sample, "Parcel-B")
        # A historical correction can have a recent pk and still refer to A's original parcel.
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="parcel",
            details=dict(self.old_parcel.details, swatches=[str(sample.pk)]))
        page = self.client.get(self.url)
        section = page.content.decode().split('id="visit-followup"', 1)[1].split("</section>", 1)[0]
        for marker in ("Origin-A", "Old style", "A-only style", "Sample-A", "Parcel-A", "Note First link"):
            self.assertNotIn(marker, section)
        for marker in ("Origin-B", "New style", "Sample-B", "Parcel-B"):
            self.assertIn(marker, section)
        self.assertEqual(self.visit(self.b, other).status_code, 400)
        self.assertEqual(self.visit(self.b, style, sample, self.old_sample).status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.visit(self.b, style, sample).status_code, 302)
        summary = self.b.communications.get().summary
        self.assertIn("Parcel-B", summary)
        self.assertNotIn("Parcel-A", summary)
        self.assertNotIn("Sample-A", summary)

    def test_unlink_and_return_to_original_buyer_start_afresh(self):
        self.lead("unlink", "Unlinked")
        self.assertNotContains(self.client.get(self.url), 'id="visit-form"')
        style = self.style("Unlinked style")
        self.lead(self.a.customer_id, "Back-A")
        self.assertEqual(self.visit(self.a, style).status_code, 409)
        fresh = self.style("Fresh style")
        self.assertEqual(self.visit(self.a, fresh).status_code, 302)
        summary = self.a.communications.get().summary
        self.assertIn("Back-A", summary)
        self.assertNotIn("Unlinked", summary)
        self.assertNotIn("Origin-A", summary)

    def test_switch_back_excludes_both_earlier_buyers_notes_and_samples(self):
        self.lead(self.b.customer_id, "Origin-B")
        self.style("For B")
        sample = self.sample("Sample-B")
        self.lead(self.a.customer_id, "Return-A")
        style = self.style("Fresh A")
        form = self.client.get(self.url).context["visit_form"]
        self.assertEqual(form["summary"].value(), "Note Return-A")
        self.assertNotIn("visit_samples", form.fields)
        for old in (sample, self.old_sample):
            self.assertEqual(self.visit(self.a, style, old).status_code, 400)
        self.assertEqual(self.visit(self.a, style).status_code, 302)
        summary = self.a.communications.get().summary
        self.assertIn("Return-A", summary)
        self.assertNotIn("Origin-", summary)
        self.assertFalse(self.b.communications.exists())
