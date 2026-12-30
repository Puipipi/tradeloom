"""Verified owner submissions on one order as its buyer association changes."""
from django.urls import reverse

from enterprise_portal.models import OwnerCustomerProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_handoff as flow


class ParcelBuyerBoundaryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.a, self.b = [OwnerCustomerProfile.objects.create(
            owner=self.owner, customer=Customer.objects.create(display_name="Same Name")).customer_id
            for _ in range(2)]
        self.order = TradeOrder.objects.create(owner=self.owner, number="PARCEL-01", customer="Desk",
                                               currency="CNY", due=flow.day(30))
        self.step("design", item="ST", name="Ribbon", request="Test", spec="25mm", color="Red",
                  qty=100, per_box=50, sample="Test")
        self.url = self.step_url("sample")

    def lead(self, buyer):
        self.step("lead", buyer_record=buyer, channel="展会" if buyer == self.a else "其他",
                  segment="批发商", source="Test", stage="已联系", next_date=flow.day(3), action="Check")

    def sample(self, code):
        return self.step("sample", item="ST", sample_id=code, edition="新制", plate=0,
                         film=0, proof_fee=10, payer="自担")

    def fields(self, *samples, **changes):
        data = dict(action="parcel", carrier="Local", tracking="P1", sent=flow.day(-2),
                    wait_days=2, postage=8, outcome="待回访", swatches=[r.pk for r in samples])
        data.update(changes)
        return data

    def choices(self, editing=None):
        page = self.client.get(self.url + (f"&parcel={editing.pk}" if editing else ""))
        self.assertEqual(page.status_code, 200)
        return set(dict(page.context["parcel_form"].fields["swatches"].choices))

    def rejected(self, *samples, **changes):
        revision = self.order.revision
        before = self.order.steps.count()
        response = self.client.post(self.url, dict(self.fields(*samples, **changes),
                                                  revision=revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["parcel_form"].errors)
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.count()), (revision, before))

    def test_new_dispatch_excludes_old_samples_but_keeps_order_history(self):
        self.lead(self.a)
        old = self.sample("Old")
        prior = self.step("sample", **self.fields(old))
        self.lead(self.b)
        page = self.client.get(self.url)
        self.assertContains(page, f"&amp;parcel={prior.pk}#parcel-form")
        self.assertContains(page, prior.details["contents"])
        parcel = page.content.decode().split('<form id="parcel-form"', 1)[1].split("</form>", 1)[0]
        self.assertNotIn(prior.details["contents"], parcel)
        self.assertEqual(self.choices(), set())
        new = self.sample("New")
        self.assertEqual(self.choices(), {str(new.pk)})
        sent = self.step("sample", **self.fields(new, tracking="P2"))
        self.assertEqual(sent.details["channel"], "其他")
        self.rejected(old, tracking="P2", editing=prior.pk)
        self.rejected(new, editing=sent.pk)

    def test_direct_new_and_current_edits_cannot_submit_older_swatches(self):
        self.lead(self.a)
        old = self.sample("SharedCode")
        self.lead(self.b)
        new = self.sample("SharedCode")
        self.rejected(old)
        self.rejected(new, old)
        sent = self.step("sample", **self.fields(new))
        self.rejected(old, editing=sent.pk)
        self.rejected(old, new, editing=sent.pk)
        self.assertEqual(self.choices(sent), {str(new.pk)})

    def test_preexisting_cross_buyer_parcel_keeps_history_without_silent_repair(self):
        self.lead(self.a)
        old = self.sample("Old")
        sent = self.step("sample", **self.fields(old))
        self.lead(self.b)
        new = self.sample("New")
        mixed = TradeStep.objects.create(order=self.order, actor=self.owner, kind="parcel",
                                         details=dict(sent.details, tracking="MIXED", channel="其他"))
        self.assertContains(self.client.get(self.url), "MIXED")
        self.assertEqual(self.choices(mixed), set())
        self.rejected(new, tracking="MIXED", editing=mixed.pk)
        self.rejected(old, tracking="MIXED", editing=mixed.pk)
        self.lead(self.a)
        self.assertEqual(self.choices(mixed), set())
        self.rejected(old, tracking="MIXED", editing=mixed.pk)

    def test_old_waybill_can_record_receipt_but_not_use_current_contract(self):
        from django.utils import timezone
        from enterprise_portal.trade_logic import state
        from enterprise_portal.trade_samples import parcel_report

        self.lead(self.a)
        old = self.sample("Old")
        original = self.step("sample", **self.fields(old))
        self.lead(self.b)
        self.step("contract", contract="New", amount=100, deposit=0, balance_date=flow.day(4), terms="Test")
        self.rejected(old, editing=original.pk, outcome="已转单", feedback="Wrong buyer")
        signed = self.step("sample", **self.fields(old, editing=original.pk, signed=flow.day(-2)))
        self.assertTrue(signed.details["follow_up"])
        self.assertFalse(any("寄样回访到期" in alert for alert in state(self.order)["alerts"]))
        current = self.sample("Current")
        self.step("sample", **self.fields(current, tracking="P2", signed=flow.day(-2)))
        due = [alert for alert in state(self.order)["alerts"] if "寄样回访到期" in alert]
        self.assertEqual(len(due), 1)
        self.assertIn("P2", due[0])
        report = parcel_report(self.owner, timezone.localdate())
        first, second = report["lines"]
        self.assertTrue(first["due"])
        self.assertEqual(first["parcel"]["tracking"], "P2")
        self.assertTrue(second["historical"])
        self.assertFalse(second["due"])
        self.assertEqual(second["parcel_id"], signed.pk)
        total = dict(report["totals"])[("全部", "全部寄样")]
        self.assertEqual((total["sent"], total["due"], total["signed_pending"], total["won"]), (2, 1, 1, 0))

    def test_dispatch_identifiers_must_resolve_to_one_shipment(self):
        self.lead(self.a)
        sample = self.sample("One")
        sent = self.step("sample", **self.fields(sample))
        self.rejected(sample, editing=["", sent.pk])
        self.rejected(sample, tracking=["P2", "P1"], editing=sent.pk)
        self.rejected(sample, carrier=["Other", "Local"], editing=sent.pk)

    def test_stale_form_and_other_owner_cannot_append_corrections(self):
        self.lead(self.a)
        old = self.sample("Old")
        sent = self.step("sample", **self.fields(old))
        revision = self.order.revision
        self.lead(self.b)
        data = self.fields(old, editing=sent.pk, feedback="Stale", revision=revision,
                           csrfmiddlewaretoken=self.csrf)
        stale = self.client.post(self.url, data)
        self.assertEqual(stale.status_code, 200)
        self.assertTrue(stale.context["parcel_form"].errors)
        peer, csrf = self.verified_client(self.other_owner)
        link = self.url + f"&parcel={sent.pk}"
        self.assertNotContains(peer.get(link), sent.details["contents"], status_code=404)
        denied = peer.post(self.url, dict(data, revision=self.order.revision, csrfmiddlewaretoken=csrf))
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 1)

    def test_earlier_parcel_cannot_be_reassigned_or_trimmed(self):
        self.lead(self.a)
        first, second, extra = self.sample("One"), self.sample("Two"), self.sample("Extra")
        sent = self.step("sample", **self.fields(first, second))
        self.lead(self.b)
        new = self.sample("New")
        self.rejected(new, editing=sent.pk)
        self.rejected(first, new, editing=sent.pk)
        self.rejected(first, editing=sent.pk)
        self.rejected(first, extra, editing=sent.pk)
        self.rejected(first, second, tracking="P2", editing=sent.pk)
        self.rejected(first, second, carrier="Other", editing=sent.pk)
        self.rejected(first, second, tracking="P2")
        self.rejected(new, editing=sent.pk, tracking="p1", carrier="local")

    def test_corrections_keep_exact_dispatch_after_multiple_revisions(self):
        self.lead(self.a)
        first, second = self.sample("One"), self.sample("Two")
        sent = self.step("sample", **self.fields(first, second))
        self.lead(self.b)
        new = self.sample("New")
        self.assertEqual(self.choices(sent), {str(first.pk), str(second.pk)})
        receipt = self.step("sample", **self.fields(second, first, editing=sent.pk, signed=flow.day(-1)))
        self.assertEqual(self.choices(receipt), set(sent.details["swatches"]))
        self.rejected(new, editing=receipt.pk)
        self.rejected(first, second, editing=sent.pk)
        updated = self.step("sample", **self.fields(first, second, editing=receipt.pk, signed=flow.day(-1),
                                                    outcome="已回访", feedback="Checked"))
        for row in (receipt, updated):
            for field in ("contents", "swatches", "channel"):
                self.assertEqual(row.details[field], sent.details[field])
        sent.refresh_from_db()
        self.assertFalse(sent.details["signed"])
        self.assertEqual(self.choices(), {str(new.pk)})

    def test_first_link_repeated_link_and_blank_preserve_normal_corrections(self):
        sample = self.sample("Before")
        self.lead(self.a)
        sent = self.step("sample", **self.fields(sample))
        self.lead(self.a)
        self.lead("")
        extra = self.sample("After")
        self.assertEqual(self.choices(), {str(sample.pk), str(extra.pk)})
        changed = self.step("sample", **self.fields(sample, extra, editing=sent.pk))
        self.assertEqual(changed.details["swatches"], [str(sample.pk), str(extra.pk)])
        self.assertEqual(changed.details["channel"], "展会")

    def test_unlink_and_return_do_not_revive_a_previous_association(self):
        self.lead(self.a)
        first = self.sample("First")
        self.lead("unlink")
        self.rejected(first)
        detached = self.sample("Detached")
        self.lead(self.b)
        second = self.sample("Second")
        self.lead(self.a)
        self.assertEqual(self.choices(), set())
        for previous in (first, detached, second):
            self.rejected(previous)
