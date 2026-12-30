"""Carton trace and complaint edits must tolerate incomplete historical lot links."""
from html import unescape

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_complaint_trace as trace


class PartialComplaintEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(trace.ComplaintTraceTests.setUpTestData.__func__)
    verified_client = trace.ComplaintTraceTests.verified_client
    step = trace.ComplaintTraceTests.step
    step_url = trace.ComplaintTraceTests.step_url
    shipment = trace.ComplaintTraceTests.shipment
    report = trace.ComplaintTraceTests.report
    remedy = trace.ComplaintTraceTests.remedy

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.receipt, self.valid = self.shipment("PARTIAL", second_lot=True)
        self.remedy(self.receipt, "KNOWN-REMEDY")
        self.case = self.report("FOLLOW-UP")
        self.url = self.step_url("pack")
        self.other = self.order.steps.get(kind="stock", details__lot="LOT-2")
        self.label = self.order.steps.get(kind="claim", details__receipt=str(self.other.pk)).details["label"]

    def legacy(self, **changes):
        data = dict(self.valid.details, receipt=str(self.other.pk), label=self.label)
        data.update(changes)
        return self.order.steps.create(actor=self.owner, kind="lot_link", details=data)

    def test_incomplete_ranges_do_not_break_the_original_complaint_or_overstate_links(self):
        data = dict(self.valid.details)
        del data["through"]  # Same historical shape as the existing supplier follow-up fixture.
        missing = self.order.steps.create(actor=self.owner, kind="lot_link", details=data)
        for changes in (dict(box=None), dict(through="22"), dict(box=True), dict(box=23, through=22)):
            self.legacy(**changes)
        before = self.order.steps.count()
        self.assertIn(self.url.split("?", 1)[1] + "&box=22#trace", unescape(self.client.get(self.url).content.decode()))
        page = self.client.get(self.url + "&box=22")
        self.assertContains(page, "箱号范围不完整")
        self.assertContains(page, "KNOWN-REMEDY")
        self.assertNotContains(page, "UNRELATED-REMEDY")
        current = page.context["trace"]
        self.assertEqual([row.pk for row in current["links"]], [self.valid.pk])
        self.assertIn(missing, current["link_history"])
        self.assertEqual(self.order.steps.count(), before)
        changed = self.report("CURRENT", prior=self.case.pk, status="处理中")
        self.assertEqual(changed.details["link_ids"], [self.valid.pk])
        self.case.refresh_from_db()
        self.assertEqual(self.case.details["issue"], "FOLLOW-UP")

    def test_direct_duplicate_with_uncertain_range_is_refused_but_known_link_can_be_withdrawn(self):
        self.legacy(through=None)
        self.step("pack", "箱号范围不完整", action="lot_link", box=22, through=22,
                  receipt=self.other.pk, evidence="CANNOT VERIFY OVERLAP")
        self.step("pack", action="lot_link", box=22, cancel=self.valid.pk, evidence="WITHDRAW")
        self.assertEqual(self.report("UNRESOLVED", case_no="SECOND").details["link_ids"], [])

    def test_incomplete_link_with_known_start_can_only_be_withdrawn_there(self):
        partial = self.legacy(through=None)
        self.step("pack", "不属于本箱", action="lot_link", box=22, cancel=partial.pk, evidence="Wrong box")
        opening = self.client.get(self.url + "&box=21")
        self.assertContains(opening, f'撤回未核实关联 #{partial.pk}')
        withdrawal = self.step("pack", action="lot_link", box=21, cancel=partial.pk, evidence="Original not verified")
        self.assertIsNone(withdrawal.details.get("through"))
        partial.refresh_from_db()
        self.assertIsNone(partial.details["through"])
        self.assertNotContains(self.client.get(self.url + "&box=22"), "箱号范围不完整")
        fresh = self.step("pack", action="lot_link", box=22, through=22,
                          receipt=self.other.pk, evidence="Checked record")
        self.assertEqual(self.report("NEW", case_no="SECOND").details["link_ids"], [self.valid.pk, fresh.pk])

    def test_empty_packing_evidence_is_not_confirmed_by_an_update(self):
        blank = self.legacy(evidence="  ")
        previous = self.order.steps.create(actor=self.owner, kind="complaint", details=dict(
            self.case.details, link_ids=[self.valid.pk, blank.pk]))
        page = self.client.get(self.url + "&box=22")
        self.assertNotContains(page, "UNRELATED-REMEDY")
        self.assertContains(page, "KNOWN-REMEDY")
        review = page.context["trace"]["cases"][0]
        self.assertTrue(review["changed"])
        self.assertEqual([key for key, entry in review["sources"]], [self.valid.pk])
        updated = self.report("REVIEWED", prior=previous.pk)
        self.assertEqual(updated.details["link_ids"], [self.valid.pk])
        self.step("pack", action="lot_link", box=22, cancel=blank.pk, evidence="Remove blank reference")
        previous.refresh_from_db()
        self.assertEqual(previous.details["link_ids"], [self.valid.pk, blank.pk])
