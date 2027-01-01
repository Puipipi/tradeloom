"""Owner navigation must not promise edits or new follow-ups for ambiguous samples."""
from html import unescape
import re
from urllib.parse import urljoin, urlsplit

from enterprise_portal.models import OwnerCustomerProfile, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_parcel_buyer_boundary as boundary
from . import test_trade_handoff as flow


class ParcelEvidenceNavigationTests(EmailVerifiedTestCase):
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
        self.order = TradeOrder.objects.create(owner=self.owner, number="HISTORY", customer="Desk",
                                               currency="CNY", due=flow.day(14))
        self.a, self.b = [OwnerCustomerProfile.objects.create(
            owner=self.owner, customer=flow.Customer.objects.create(display_name="Same")).customer_id
            for _ in range(2)]
        self.lead(self.a)
        self.step("design", item="ST", name="Ribbon", request="Test", spec="25mm",
                  color="Blue", qty=100, per_box=50, sample="Test")
        self.old = self.sample("First")
        self.first = self.step("sample", **self.fields(self.old, tracking="OLD", signed=flow.day(-2)))
        self.lead(self.b)
        self.new = self.sample("Second")
        self.second = self.step("sample", **self.fields(self.new, tracking="CURRENT", signed=flow.day(-2)))
        self.mixed = TradeStep.objects.create(order=self.order, actor=self.owner, kind="parcel",
            details=dict(self.second.details, tracking="MIXED", swatches=[str(self.old.pk), str(self.new.pk)]))
        self.url = self.step_url("sample")

    def from_report(self, tracking):
        page = self.client.get(self.ops + "?report=samples")
        anchors = re.findall(r'<a class="order" href="([^"]+)" id="parcel-\d+">(.*?)</a>', page.content.decode(), re.S)
        link, = [urlsplit(urljoin(self.ops, unescape(href))) for href, text in anchors if " " + tracking + "<" in text]
        self.assertEqual(link.path, self.ops)
        target = self.client.get(link.path + "?" + link.query)
        self.assertEqual(target.status_code, 200)
        self.assertContains(target, f'id="{link.fragment}"', count=1)
        return target, link

    def test_mixed_waybill_opens_its_own_read_only_evidence(self):
        before = list(self.order.steps.values_list("pk", "details"))
        page, link = self.from_report("MIXED")
        fragment = page.content.decode().split(f'id="{link.fragment}"', 1)[1].split("</p>", 1)[0]
        self.assertTrue("MIXED" in fragment, "Unresolved link did not open the matching waybill's evidence")
        self.assertIn("样品归属待核对", fragment)
        self.assertNotIn("更新签收与回访", fragment)
        self.assertContains(page, "?report=samples")
        self.assertContains(page, f'href="?order={self.order.pk}&amp;tab=sample#parcels"')
        self.assertContains(self.client.get(self.ops + "?report=samples"), "MIXED")
        self.assertEqual(before, list(self.order.steps.values_list("pk", "details")))

    def test_saved_mixed_deep_link_does_not_offer_an_impossible_save(self):
        url = self.url + f"&parcel={self.mixed.pk}"
        page = self.client.get(url)
        self.assertFalse(list(page.context["parcel_form"].fields["swatches"].choices))
        self.assertNotContains(page, 'name="action" value="parcel"')
        self.assertContains(page, 'id="parcel-form"', count=1)
        self.assertContains(page, "样品归属待核对")
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(url), "MIXED", status_code=404)
        before = self.order.steps.count()
        fields = self.fields(self.new, editing=self.mixed.pk, tracking="MIXED")
        rejected = self.client.post(self.url, dict(fields, revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertTrue(rejected.context["parcel_form"].errors)
        self.assertEqual(self.order.steps.count(), before)
        self.assertNotContains(rejected, 'name="action" value="parcel"')
        self.assertContains(rejected, "样品归属待核对")

    def test_historical_correction_remains_available_without_current_follow_up(self):
        updated = self.step("sample", **self.fields(self.old, editing=self.first.pk, tracking="OLD",
                                                   signed=flow.day(-2)))
        prior, _ = self.from_report("OLD")
        self.assertEqual(prior.context["parcel_form"]["tracking"].value(), "OLD")
        self.assertContains(prior, f'&amp;parcel={updated.pk}#parcel-form')
        old_row = prior.content.decode().split(" · OLD</strong>", 1)[1].split("</p>", 1)[0]
        self.assertIn("原客户寄样", old_row)
        self.assertNotIn(f"{flow.day()} 回访", old_row)
        self.assertNotContains(prior, "手动登记签收后，到期会在订单列表提醒")
        self.assertContains(prior, "原运单的更正不会触发当前客户的回访提醒")
        current, _ = self.from_report("CURRENT")
        self.assertEqual(current.context["parcel_form"]["tracking"].value(), "CURRENT")
        self.assertContains(current, f"{flow.day()} 回访", count=1)
        self.assertContains(current, 'name="action" value="parcel"')
        self.assertContains(current, "手动登记签收后，到期会在订单列表提醒")

    def test_stale_historical_url_offers_the_latest_record_without_promising_an_active_update(self):
        latest = self.step("sample", **self.fields(self.old, editing=self.first.pk, tracking="OLD",
                                                  signed=flow.day(-2)))
        stale = self.client.get(self.url + f"&parcel={self.first.pk}")
        self.assertContains(stale, "请从上方运单重新选择")
        self.assertContains(stale, f'&amp;parcel={latest.pk}#parcel-form')
        self.assertNotContains(stale, 'name="action" value="parcel"')
        self.assertNotContains(stale, '重新选择「更新签收与回访」')
