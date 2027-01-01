"""Historic dispatches can carry old sample IDs even after a buyer change."""
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from workbench.models import Customer
from . import test_parcel_buyer_boundary as boundary
from . import test_trade_handoff as flow


class LegacyParcelAttributionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    lead = boundary.ParcelBuyerBoundaryTests.lead
    sample = boundary.ParcelBuyerBoundaryTests.sample
    fields = boundary.ParcelBuyerBoundaryTests.fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = flow.reverse("enterprise-trade-operations")
        self.shipping = flow.reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="HISTORY", customer="Same",
                                               currency="CNY", due=flow.day(14))
        self.a, self.b = [OwnerCustomerProfile.objects.create(
            owner=self.owner, customer=Customer.objects.create(display_name="Same")) for _ in range(2)]
        self.lead(self.a.customer_id)
        design = dict(item="ST", name="Ribbon", request="Test", spec="25mm", color="Blue",
                      qty=100, per_box=50, sample="Test")
        self.step("design", **design)
        self.old = self.sample("Previous")
        self.lead(self.b.customer_id)
        self.design = self.step("design", **design)
        self.current = self.sample("Current")
        self.valid = self.step("sample", **self.fields(self.current, tracking="CURRENT", signed=flow.day(-2)))
        self.url = self.ops + "?report=samples"

    def legacy(self, tracking, *samples, won=False):
        # Reproduce pre-validation history. Never use the current form to create invalid links.
        data = dict(self.valid.details, tracking=tracking, swatches=[str(r.pk) for r in samples],
                    contents="Historical parcel")
        if won:
            data.update(outcome="已转单", feedback="Saved")
            data.pop("follow_up", None)
        return TradeStep.objects.create(order=self.order, actor=self.owner, kind="parcel", details=data)

    def test_previous_and_mixed_samples_stay_visible_without_current_alerts(self):
        self.legacy("STALE", self.old)
        self.legacy("MIXED", self.old, self.current)
        sample_page = self.client.get(self.step_url("sample"))
        before = list(self.order.steps.values_list("pk", "details"))
        page = self.client.get(self.url)
        for tracking in ("CURRENT", "STALE", "MIXED"):
            self.assertContains(page, tracking)
        total = dict(page.context["parcel_report"]["totals"])["全部", "全部寄样"]
        self.assertEqual((total["sent"], total["signed"], total["postage"]), (3, 3, 24))
        self.assertEqual(before, list(self.order.steps.values_list("pk", "details")))
        with self.subTest("report"):
            self.assertEqual((total["due"], total["signed_pending"]), (1, 1))
            self.assertContains(page, "样品归属待核对", count=2)
        with self.subTest("sample page"):
            self.assertContains(sample_page, "样品归属待核对", count=2)
        with self.subTest("order"):
            alerts = [a for a in state(self.order)["alerts"] if "寄样回访到期" in a]
            self.assertEqual(len(alerts), 1)
            self.assertIn("CURRENT", alerts[0])

    def test_new_contract_does_not_convert_a_preexisting_cross_buyer_sample(self):
        self.step("contract", contract="B", amount=100, deposit=0, balance_date=flow.day(4), terms="Test")
        self.legacy("WRONG-WIN", self.old, won=True)
        self.step("sample", **self.fields(self.current, tracking="CURRENT", signed=flow.day(-2),
                                         editing=self.valid.pk, outcome="已转单", feedback="Confirmed"))
        page = self.client.get(self.url)
        self.assertContains(page, "WRONG-WIN")
        totals = dict(page.context["parcel_report"]["totals"])
        for total in totals.values():
            self.assertEqual((total["sent"], total["signed"], total["won"], total["signed_won"]), (2, 2, 1, 1))
        self.assertContains(page, "已签收包裹转单率 50.00%（1/2）")

    def test_visit_keeps_the_current_sample_and_only_its_verified_waybill(self):
        self.legacy("MIXED", self.old, self.current)
        url = self.step_url("lead")
        form = self.client.get(url).context["visit_form"]
        labels = dict(form.fields["visit_samples"].choices)
        self.assertEqual(set(labels), {str(self.current.pk)})
        response = self.client.post(url, dict(
            visit="save", revision=self.order.revision, csrfmiddlewaretoken=self.csrf,
            visit_target=f"{self.b.pk}:{self.b.revision}", visit_styles=[self.design.pk],
            visit_samples=[self.current.pk], happened_on=timezone.localdate(), next_follow_up_on=flow.day(2),
            summary="Test meeting", visit_confirm="yes"))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.a.communications.exists())
        for text in (self.b.communications.get().summary, labels[str(self.current.pk)]):
            self.assertIn("CURRENT", text)
            self.assertNotIn("MIXED", text)

    def test_other_order_sample_id_and_absent_ids_are_not_current_evidence(self):
        other = TradeOrder.objects.create(owner=self.other_owner, number="OTHER", customer="Same",
                                          currency="CNY", due=flow.day(14))
        foreign = TradeStep.objects.create(order=other, actor=self.other_owner, kind="sample",
                                           details=dict(self.current.details, sample_id="PRIVATE"))
        self.legacy("EMPTY")
        self.legacy("UNRELATED", foreign)
        page = self.client.get(self.url)
        self.assertNotContains(page, "PRIVATE")
        totals = dict(page.context["parcel_report"]["totals"])["全部", "全部寄样"]
        self.assertEqual((totals["sent"], totals["due"]), (3, 1))
        self.assertContains(page, "样品归属待核对", count=2)
