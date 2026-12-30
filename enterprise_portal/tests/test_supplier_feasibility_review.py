"""Review supplier evidence without changing quote selection, snapshots or process gates."""
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, OwnerQuoteSourcing, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as quotes


class SupplierFeasibilityReviewTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(quotes.OwnerSupplierQuoteTests.post)
    add_reply = quotes.OwnerSupplierQuoteTests.add_reply
    reply_fields = quotes.OwnerSupplierQuoteTests.reply_fields
    quote_fields = quotes.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()

    def review(self, item, spec, **terms):
        key = uuid4().hex
        response = self.post(self.client, reverse("enterprise-owner-quote-sourcing"), {
            "csrfmiddlewaretoken": self.csrf, "request_key": key, "action": "create_sourcing",
            "customer_label": "提花测试项目", "item_label": item, "specification": spec,
            "quantity_1": "91.44", "quantity_2": "", "quantity_3": "", "quantity_4": "", "quantity_5": "",
            "quote_unit": "m", "mode": "stock",
        })
        self.assertEqual(response.status_code, 302)
        sourcing = OwnerQuoteSourcing.objects.get(owner=self.owner, request_key=key)
        reply = self.add_reply(self.client, self.csrf, sourcing, specification=spec, **terms)
        return sourcing, reply, response.url

    def test_sample_result_is_not_factory_evidence_and_does_not_block_a_quote(self):
        sourcing, reply, url = self.review("提花带", "38mm", sample_status="passed", delivery_status="possible")
        page = self.client.get(url)
        self.assertContains(page, "样品合格 · 交期可满足")
        self.assertContains(page, "报价前核对特殊工艺")
        self.assertContains(page, "实际承接工厂")
        self.assertContains(page, "试做凭据")
        self.assertContains(page, 'href="#supplier-reply"', count=1)
        self.assertContains(page, "供应商比选")
        self.assertNotContains(page, "请索取本规格的试样编号")
        self.assertNotContains(page, "请确认各数量档的可交日期")
        self.assertLess(page.content.index("报价前核对特殊工艺".encode()), page.content.index(b'value="create_customer_quote"'))
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        fields = self.quote_fields(self.csrf, sourcing, reply)
        self.assertEqual(self.post(self.client, url, fields).status_code, 302)
        snapshot = BusinessQuoteDraft.objects.get().revisions.get(revision=1).snapshot
        self.assertEqual(snapshot["supplier_basis"]["tiers"][0]["terms"], reply.terms)
        self.assertEqual(snapshot["calculation"]["tiers"][0]["unit_price"], "3.22")
        self.assertFalse(TradeOrder.objects.exists())

    def test_missing_sample_and_delivery_prompts_are_reply_specific(self):
        sourcing, first, url = self.review("普通带", "38mm", source="提花仅见于其他商品", delivery_status="possible")
        other = self.add_reply(self.client, self.csrf, sourcing, supplier="模拟乙", reference="R2",
                               specification="38mm", sample_status="passed")
        bad = self.add_reply(self.client, self.csrf, sourcing, supplier="模拟丙", reference="R3",
                             specification="38mm", sample_status="failed")
        page = self.client.get(url)
        self.assertNotContains(page, "报价前核对特殊工艺")
        self.assertContains(page, "请索取本规格的试样编号", count=1)
        self.assertContains(page, "请确认各数量档的可交日期", count=1)
        self.assertContains(page, 'id="supplier-reply"', count=1)
        self.assertContains(page, 'href="#supplier-reply"', count=2)
        rows = page.content.decode().split("</tr>")
        sample = next(row for row in rows if first.terms["reference"] in row)
        delivery = next(row for row in rows if other.terms["supplier"] in row)
        self.assertIn("请索取本规格的试样编号", sample)
        self.assertIn("请确认各数量档的可交日期", delivery)
        self.assertContains(page, "不可选 · 样品未通过")
        self.assertNotContains(page, f'option value="{bad.pk}"')
        for reply in (first, other):
            self.assertContains(page, f'option value="{reply.pk}"')
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url).status_code, 404)

    def test_process_mentions_are_conditional_and_never_create_a_confirmation(self):
        for term in ("植绒", "提花", "定位印", "加硬底布", "不掉亮片"):
            with self.subTest(term=term):
                _, reply, url = self.review("测试带", f"请核实是否需要{term}")
                page = self.client.get(url)
                self.assertContains(page, "报价前核对特殊工艺")
                self.assertContains(page, "是否适用")
                self.assertContains(page, "请索取本规格的试样编号")
                self.assertContains(page, "请确认各数量档的可交日期")
                self.assertContains(page, f'option value="{reply.pk}"')
                reply.refresh_from_db()
                self.assertNotIn("sample_status", reply.terms)
                self.assertNotIn("delivery_status", reply.terms)
                self.assertNotIn("capability", reply.terms)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
