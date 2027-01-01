"""A synthetic owner moves from a fair buyer to specific sample deliveries and outcomes."""
import re
from html import unescape
from urllib.parse import urldefrag, urljoin

from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class FairFollowupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.directory = self.ops + "?directory=buyers"
        self.report = self.ops + "?report=samples"
        self.card = dict(label="Synthetic Fair Buyer", area="模拟市场", specialty="织带",
                         source="模拟展会 3-B17", status="已联系", next_day=flow.day(),
                         csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.directory, self.card).status_code, 302)
        self.buyer = TradeContact.objects.get(owner=self.owner, kind="buyers")
        self.start = self.ops + f"?buyer={self.buyer.pk}"
        self.assertContains(self.client.get(self.directory), f'href="{self.start}"')
        new = self.client.get(self.start).context["new"]
        self.assertEqual((new["customer"].value(), new["market"].value()), (self.buyer.label, self.buyer.area))
        self.order_form = dict(customer=new["customer"].value(), market=new["market"].value(),
                               number="SYN-FAIR-1", currency="CNY", due=flow.day(20),
                               csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.start, self.order_form).status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner)
        self.lead = dict(channel="展会", segment="批发商", source=self.buyer.source, stage="已联系",
                         next_date=flow.day(2), action="模拟回访")
        self.step("lead", **self.lead)
        self.step("design", item="A", name="模拟款式", request="模拟", spec="25mm", color="红",
                  qty=100, per_box=50, sample="S1")
        sample = self.step("sample", item="A", sample_id="S1", edition="新制", plate=0,
                           film=0, proof_fee=10, payer="自担")
        self.delivery = dict(action="parcel", swatches=[sample.pk], carrier="模拟交付", tracking="FAIR-A",
                             sent=flow.day(-4), wait_days=2, postage=8, outcome="待回访")
        self.first = self.step("sample", **self.delivery)
        self.step("lead", **dict(self.lead, stage="已寄样"))
        self.received = dict(self.delivery, signed=flow.day(-2), editing=self.first.pk)

    def report_links(self):
        html = self.client.get(self.report).content.decode()
        links = re.findall(r'<a class="order" href="([^"]+)" id="parcel-\d+">(.*?)</a>', html, re.S)
        return {tracking: unescape(href) for href, text in links for tracking in ("FAIR-A", "FAIR-B")
                if tracking in text}

    def open_delivery(self, href):
        url, fragment = urldefrag(urljoin(self.report, href))
        response = self.client.get(url)
        self.assertContains(response, f'id="{fragment}"')
        return response

    def test_report_reopens_exact_current_shipment_among_two_for_one_inquiry(self):
        other = self.step("sample", **dict(self.delivery, tracking="FAIR-B", postage=13))
        latest = self.step("sample", **self.received)
        links = self.report_links()
        self.assertEqual(set(links), {"FAIR-A", "FAIR-B"})
        self.assertNotEqual(links["FAIR-A"], links["FAIR-B"])
        for row in (latest, other):
            tracking = row.details["tracking"]
            page = self.open_delivery(links[tracking])
            self.assertContains(page, "更新原运单")
            self.assertContains(page, f'name="editing" value="{row.pk}"')
            self.assertEqual(page.context["parcel_form"]["tracking"].value(), tracking)
            self.assertEqual(page.context["parcel_form"]["swatches"].value(), row.details["swatches"])
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 3)
        edit = self.open_delivery(links["FAIR-A"])
        target = re.search(r'<form id="parcel-form" method="post" action="([^"]+)"', edit.content.decode())
        self.assertIsNotNone(target)
        url = urldefrag(urljoin(self.report, unescape(target.group(1))))[0]
        fields = {field.name: field.value() for field in edit.context["parcel_form"]}
        fields.update(action="parcel", editing=edit.context["editing"], revision=edit.context["order"].revision,
                      outcome="未转单", csrfmiddlewaretoken=self.csrf)
        invalid = self.client.post(url, fields)
        self.assertContains(invalid, "请填写反馈")
        self.assertContains(invalid, f'name="editing" value="{latest.pk}"')
        self.assertContains(invalid, 'value="FAIR-A"')
        fields.update(feedback="模拟不再跟进")
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.assertContains(self.client.post(url, fields), "本单已更新")
        report = self.client.get(self.report)
        self.assertContains(report, "待回访 0 次，快递费 21 元", count=3)
        self.assertEqual({r["parcel"]["tracking"]: r["parcel"]["outcome"]
                          for r in report.context["parcel_report"]["lines"]}, {"FAIR-A": "未转单", "FAIR-B": "待回访"})
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 4)
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(self.report), "FAIR-A")
        self.assertEqual(peer.get(urljoin(self.report, links["FAIR-A"])).status_code, 404)

    def test_old_update_link_recovers_without_offering_an_impossible_blank_edit(self):
        old_url = self.step_url("sample") + f"&parcel={self.first.pk}"
        self.assertContains(self.client.get(old_url), "更新原运单")
        latest = self.step("sample", **self.received)
        self.step("sample", "该包裹已存在", **self.received)
        stale = self.client.get(old_url)
        self.assertFalse("更新原运单" in stale.content.decode(), "The obsolete delivery still has an edit form")
        self.assertNotContains(stale, 'value="parcel"')
        self.assertContains(stale, "请从上方运单重新选择")
        self.assertContains(stale, f"&amp;parcel={latest.pk}#parcel-form")
        recovered = self.client.get(self.step_url("sample") + f"&parcel={latest.pk}")
        self.assertEqual(recovered.context["parcel_form"]["tracking"].value(), "FAIR-A")
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 2)

    def test_fair_conversion_requires_contract_and_explicit_win_without_double_counting(self):
        self.assertContains(self.client.post(self.start, self.order_form), "单号已使用")
        self.assertEqual(TradeOrder.objects.filter(owner=self.owner).count(), 1)
        self.step("sample", "该包裹已存在", **dict(self.delivery, tracking="fair-a"))
        pending = self.step("sample", **self.received)
        won = dict(self.received, editing=pending.pk, outcome="已转单", feedback="模拟客户确认")
        self.step("sample", "先登记本单合同", **won)
        self.step("contract", contract="SYN-C1", amount=200, deposit=0, balance_date=flow.day(10), terms="模拟")
        self.assertContains(self.client.get(self.report), "转单 0 次", count=3)
        self.step("lead", **dict(self.lead, channel="老客户", stage="已成交"))
        saved = self.step("sample", **won)
        self.assertEqual(saved.details["channel"], "展会")
        self.step("sample", "该包裹已存在", **won)
        report = self.client.get(self.report)
        self.assertContains(report, "渠道 · 展会")
        self.assertContains(report, "转单 1 次（100.00%），待回访 0 次，快递费 8 元", count=3)
        self.assertEqual(self.order.steps.filter(kind="lead").first().details["source"], self.buyer.source)
        channels = self.client.get(self.ops + "?report=channels").context["channel_report"]["rows"]
        self.assertEqual(channels, [dict(name="展会", inquiries=1, converted=1, new=1, rate=100)])

    def test_refusal_suppresses_reminders_and_disables_directory_reuse(self):
        self.step("sample", **self.received)
        self.assertContains(self.client.get(self.ops), "寄样回访到期 · FAIR-A")
        self.step("lead", **dict(self.lead, stage="拒绝联系", action="模拟拒绝"))
        self.assertNotContains(self.client.get(self.ops), "寄样回访到期")
        self.assertContains(self.client.get(self.report), "已暂停提醒")
        self.assertContains(self.client.get(self.report), "待回访 0 次", count=3)
        self.assertContains(self.client.get(self.step_url("sample")), "已暂停回访提醒")
        edit = self.directory + f"&edit={self.buyer.pk}"
        fields = dict(self.card, version=self.buyer.version, status="拒绝联系")
        self.assertEqual(self.client.post(edit, fields).status_code, 302)
        self.buyer.refresh_from_db()
        self.assertIsNone(self.buyer.next_day)
        self.assertNotContains(self.client.get(self.directory), self.start)
        self.assertEqual(self.client.get(self.start).status_code, 403)
        self.assertEqual(self.client.post(self.start, dict(self.order_form, number="SYN-2")).status_code, 403)
        self.assertEqual(TradeOrder.objects.filter(owner=self.owner).count(), 1)
