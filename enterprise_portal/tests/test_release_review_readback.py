"""An equal net amount cannot certify a post-release cash review."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_refund_review as refunds


class ReleaseReviewReadbackTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(refunds.RefundReviewTests.setUpTestData.__func__)
    verified_client = refunds.RefundReviewTests.verified_client
    order = refunds.RefundReviewTests.order
    url = refunds.RefundReviewTests.url
    receipt = refunds.RefundReviewTests.receipt
    refund = refunds.RefundReviewTests.refund
    released = refunds.RefundReviewTests.released
    review = refunds.RefundReviewTests.review

    def test_exact_repayment_still_needs_manual_review_on_release_page(self):
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a = self.released("A")
        url = self.url(self.a)
        release = url.replace("tab=payment", "tab=release")
        audit = self.a.steps.get(kind="release")
        self.assertContains(self.client.get(release), "还差 50 CNY")
        repayment = self.receipt(amount="50", ref="A-repaid", receipt_total="", revision=self.a.revision)
        self.assertEqual(self.client.post(url, repayment).status_code, 302)
        self.a.refresh_from_db()
        pending = [row.pk for row in state(self.a)["pending_cash"]]
        self.assertEqual(len(pending), 3)

        page = self.client.get(release)
        self.assertEqual(page.context["paid"], Decimal("100"))
        self.assertEqual(page.context["balance"], 0)
        self.assertContains(page, "3 笔待核对")
        self.assertContains(page, f'?order={self.a.pk}&amp;tab=payment#cash_review')
        self.assertNotContains(page, "金额已核齐")
        self.assertContains(page, "放单后流水仍待复核")
        self.assertFalse(self.a.steps.filter(kind="cash_review").exists())

        self.assertEqual(self.client.post(url, self.review(received_total="100")).status_code, 302)
        checked = self.client.get(release)
        self.assertContains(checked, "金额已核齐")
        self.assertNotContains(checked, "放单后流水仍待复核")
        self.assertFalse(checked.context["pending_cash"])
        self.assertEqual(self.a.steps.get(kind="cash_review").details["payments"], pending)
        self.assertEqual(self.a.steps.get(kind="release").details, audit.details)
