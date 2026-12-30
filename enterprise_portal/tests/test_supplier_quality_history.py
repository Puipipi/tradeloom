"""Synthetic supplier evidence through the ordinary owner routes."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class SupplierQualityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.directory = self.ops + "?directory=suppliers"
        self.vendor = "QA织厂"
        self.card = TradeContact.objects.create(owner=self.owner, kind="suppliers", label=self.vendor,
                                               specialty="织带", status="合作中", source="模拟资料")
        self.url = self.directory + f"&quality_history={self.card.pk}"
        flow.TradeHandoffTests.pricing_case(self)

    def receive(self):
        self.proof = self.step("sample", action="proof", item="A", version="V1", evidence="样件回执",
                               defect="试样<em>脱色</em>", decision="退回整改", checkpoint="色牢度")
        self.step("sample", action="proof", item="A", version="V2", evidence="复样回执", correction="复样复核",
                  decision="确认封样", location="模拟样柜", checkpoint="色牢度")
        self.material = self.step("material", item="A", material="M", category="标准件", spare=0,
            vendor=self.vendor, name="带", purchase="QA-PO", tax="含税", arrival=flow.day(-3),
            sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="模拟", note="模拟核对")
        self.lot = dict(material="M", movement="到货验收", day=flow.day(-1), amount=100, bad=0,
                        location="库", note="收货记录甲", lot="Mix-1", lot_units=21, draw_pct=10,
                        drawn=3, failed=1, allowed_bad=0, inspection_rule="来料比色")
        self.receipt = self.step("stock", **self.lot)

    def test_directory_has_read_only_supplier_history(self):
        directory = self.client.get(self.directory)
        self.assertContains(directory, self.vendor)
        self.assertContains(directory, f"quality_history={self.card.pk}")
        page = self.client.get(self.url)
        self.assertContains(page, "品质记录")
        self.assertNotContains(page, "<form")
        self.assertContains(page, "暂无")

    def test_proof_receipt_reinspection_and_latest_claim_stay_separate(self):
        self.receive()
        claim = dict(action="claim", receipt=self.receipt.pk, issue="来料色差", remedy="调换", contact="经办",
                     deadline=flow.day(), status="待复验", expected=200, repaid=0, offset=0)
        first = self.step("stock", **claim)
        retry = self.step("stock", **dict(self.lot, day=flow.day(), failed=0, lot="mix-1", note="复检依据乙"))
        final = self.step("stock", **dict(claim, prior=first.pk, status="待追偿", result_note="复检已通过",
                                          payment_proof="模拟凭据", repaid=50, offset=10))
        self.assertContains(self.client.get(self.step_url("sample")), "样件回执")
        self.assertContains(self.client.get(self.step_url("stock")), "来料色差")
        before = self.order.revision
        page = self.client.get(self.url)
        for text in ("样件回执", "试样&lt;em&gt;脱色&lt;/em&gt;", "复样复核", "来料比色", "复检依据乙", "待复检",
                     "复检通过", "来料色差", "QA-PO", "要求 200", "实收 50", "抵扣 10", "待追偿",
                     "tab=sample#proof", "tab=stock#claim", "未记录供应商", "晚 2 天",
                     f"#{self.proof.pk}", f"#{self.receipt.pk}", f"#{retry.pk}", f"#{final.pk}"):
            self.assertContains(page, text)
        self.assertNotContains(page, "<em>脱色</em>")
        self.assertNotContains(page, "待复验")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before)
        self.assertEqual(self.order.steps.filter(kind="claim").count(), 2)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())

    def add_order(self, name, owner=None, vendor=None):
        owner = owner or self.owner
        order = TradeOrder.objects.create(owner=owner, number=name, customer="模拟", due=flow.day(), currency="USD")
        design = self.row(order, "design", item="A")
        self.row(order, "material", item="A", vendor=vendor or self.vendor, purchase="PO-" + name, material="M")
        self.row(order, "proof", item="A", design_id=design.pk, evidence="样件-" + name, decision="退回整改",
                 defect="模拟瑕疵", version="V1")
        return order

    @staticmethod
    def row(order, kind, **details):
        return TradeStep.objects.create(order=order, actor_id=order.owner_id, kind=kind, details=details)

    def test_same_name_orders_are_separate_and_scope_never_follows_aliases(self):
        self.add_order("N-01")
        self.add_order("N-02")
        self.add_order("N-03", vendor=self.vendor.lower())
        self.add_order("N-04", vendor=self.vendor + "分厂")
        self.add_order("N-05", owner=self.other_owner)
        other_card = TradeContact.objects.create(owner=self.other_owner, kind="suppliers", label=self.vendor,
                                                status="合作中", specialty="模拟", source="模拟")
        page = self.client.get(self.url)
        self.assertContains(page, "同名可能是不同厂家")
        for label in ("样件-N-01", "样件-N-02"):
            self.assertContains(page, label, count=1)
        for name in ("N-03", "N-04", "N-05"):
            self.assertNotContains(page, name)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(self.directory + f"&quality_history={other_card.pk}").status_code, 404)
        other = peer.get(self.directory + f"&quality_history={other_card.pk}")
        self.assertContains(other, "样件-N-05")
        self.assertNotContains(other, "样件-N-01")

    def test_replaced_material_wrong_revision_and_unrelated_style_are_not_evidence(self):
        prior = self.add_order("old-po")
        self.row(prior, "material", item="A", vendor="替换厂", purchase="PO-next", material="M")
        live = self.add_order("active")
        old = live.steps.get(kind="design")
        self.row(live, "material", item="A", vendor="另一厂", purchase="PO-secondary", material="M2")
        self.row(live, "proof", item="A", design_id=old.pk + 9999, evidence="无归属样")
        self.row(live, "proof", item="B", design_id=old.pk, evidence="错款样")
        self.row(live, "stock", material="M2", movement="到货验收", accepted_vendor="另一厂",
                 accepted_purchase="PO-secondary", note="其他来料")
        self.row(live, "offer", vendor=self.vendor, item="A", novelty="报价意见")
        page = self.client.get(self.url)
        self.assertContains(page, "样件-active", count=1)
        self.assertContains(page, "PO-active")
        self.assertNotContains(page, "PO-secondary")
        self.assertContains(page, "不能据此认定责任或追偿")
        for label in ("old-po", "错款样", "无归属样", "报价意见", "其他来料"):
            self.assertNotContains(page, label)
        self.row(live, "design", item="A")
        self.assertNotContains(self.client.get(self.url), "样件-active")

    def test_malformed_legacy_keys_do_not_break_valid_history_or_manufacture_a_link(self):
        self.receive()
        self.row(self.order, "claim", receipt=[], material="M", issue="坏索引")
        self.row(self.order, "stock", movement="到货验收", material="M", lot=7, note="无效批次")
        self.row(self.order, "proof", item=["A"], design_id=self.proof.details["design_id"], defect="坏样件")
        self.row(self.order, "stock", movement="整批退回", material="M", lot="Mix-1",
                 accepted_vendor="不符厂", note="错误退回")
        page = self.client.get(self.url)
        self.assertContains(page, "收货记录甲")
        for label in ("坏索引", "无效批次", "坏样件", "错误退回"):
            self.assertNotContains(page, label)

    def test_orphan_receipts_wrong_purchase_or_other_order_claims_do_not_attach(self):
        self.receive()
        second = self.add_order("second")
        args = dict(material="M", vendor=self.vendor, item="A", receipt=str(self.receipt.pk),
                    lot="Mix-1", purchase="QA-PO", issue="无效追偿")
        self.row(second, "claim", **dict(args, purchase="PO-second"))
        for change in (dict(receipt="999999"), dict(vendor="另一家"), dict(material="N"),
                       dict(purchase="wrong"), dict(lot="bad"), dict(item="B")):
            self.row(self.order, "claim", **dict(args, **change))
        for change in (dict(material="gone"), dict(accepted_purchase="wrong"),
                       dict(accepted_vendor="另一家"), dict(accepted_vendor=None, accepted_purchase=None)):
            self.row(self.order, "stock", **dict(self.receipt.details, note="错配来料", **change))
        self.row(self.order, "stock", material="M", movement="整批退回", lot="missing", note="未验先退")
        page = self.client.get(self.url)
        self.assertContains(page, "收货记录甲", count=1)
        self.assertContains(page, "未查到与首次收货匹配的追偿记录")
        for label in ("无效追偿", "错配来料", "未验先退"):
            self.assertNotContains(page, label)

    def test_return_is_not_an_inferred_claim_and_no_lot_receipts_are_distinct(self):
        self.receive()
        self.step("stock", material="M", movement="整批退回", amount=100, bad=0, lot="mix-1", day=flow.day(),
                  location="库", note="整批退回凭证")
        other = self.add_order("NoLot")
        for number in range(2):
            self.row(other, "stock", movement="到货验收", material="M", accepted_vendor=self.vendor,
                     accepted_purchase="PO-NoLot", amount="1", bad="0", note=f"无批号凭证{number}")
        page = self.client.get(self.url)
        self.assertContains(page, "整批退回凭证")
        self.assertContains(page, "首次收货 #", count=3)
        self.assertContains(page, "未填批号", count=2)
        self.assertContains(page, "未记抽检结论", count=2)
        self.assertNotContains(page, "处理记录 #")
        self.assertNotContains(page, "已结案")

    def test_read_only_route_requires_current_owner_supplier_card(self):
        other = TradeContact.objects.create(owner=self.owner, kind="buyers", label=self.vendor,
                                           status="已联系", specialty="模拟", source="模拟")
        self.assertEqual(self.client.get(self.directory + f"&quality_history={other.pk}").status_code, 404)
        self.assertEqual(self.client.get(self.url.replace("suppliers", "buyers")).status_code, 403)
        self.assertEqual(self.client.get(self.url + "&quality_history=invalid").status_code, 403)
        self.assertEqual(self.client.get(self.directory + "&quality_history=bad").status_code, 403)
        self.assertEqual(self.client.get(self.url, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(self.url).status_code, 403)
        post = dict(label="不应登记", specialty="模拟", source="模拟", status="合作中", csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.url, post).status_code, 403)
        self.assertFalse(TradeContact.objects.filter(label="不应登记").exists())

    def test_history_paging_has_constant_query_count_for_rendered_records(self):
        def fetch(url):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            data_queries = [q for q in queries if 'enterprise_portal_tradestep' in q["sql"].lower()]
            self.assertEqual(len(data_queries), 3)
            return response, len(queries)
        self.add_order("P-00")
        first, count = fetch(self.url)
        self.assertContains(first, "样件-P-00")
        for n in range(1, 15):
            order = self.add_order(f"P-{n:02d}")
            for _ in range(5):
                self.row(order, "stock", material="M", movement="到货验收", accepted_vendor=self.vendor,
                         accepted_purchase="PO-" + order.number, amount="10", bad="0", note="到货抽检")
        many, total = fetch(self.url)
        tail, remaining = fetch(self.url + "&page=2")
        self.assertEqual((total, remaining), (count, count))
        self.assertContains(many, "样件-P-", count=12)
        self.assertContains(many, "下一页")
        self.assertContains(tail, "样件-P-", count=3)
        self.assertContains(tail, "上一页")
        self.assertEqual(len({r["order"].pk for p in (many, tail) for r in p.context["history"]}), 15)
