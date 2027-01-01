"""Actual owner forms. No inferred supplier or collection from a shared style."""
from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeStep
from enterprise_portal.supplier_defects import DEFECTS
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class DefectHistoryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.directory = self.ops + "?directory=suppliers"
        flow.TradeHandoffTests.pricing_case(self)
        self.a, self.b, self.peer = [TradeContact.objects.create(
            owner=owner, kind="suppliers", label=label, specialty="织带", status="合作中", source="模拟")
            for owner, label in ((self.owner, "甲厂"), (self.owner, "乙厂"), (self.other_owner, "外部厂"))]
        self.proof = dict(action="proof", item="A", version="V1", decision="退回整改", evidence="样版回执",
                          checkpoint="公开核对点", defect="PRIVATE-DEFECT", proof_supplier=f"{self.a.pk}:1",
                          proof_supplier_basis="PRIVATE-BASIS", defect_codes=["thin", "soft", "wire_mix"])

    def history(self, supplier):
        return self.client.get(self.directory + f"&quality_history={supplier.pk}")

    def material(self, card, code, sequence):
        return self.step("material", item="A", material=code, category="标准件", spare=0, vendor=card.label,
                         name="带", purchase="PO-" + code, tax="含税", arrival=flow.day(-3),
                         sequence=sequence, checks="对样", unit="码", unit_price=2, usage=1)

    def test_proof_before_any_purchase_keeps_identity_after_rename_and_separate_same_style(self):
        pick = self.client.get(self.step_url("sample"))
        self.assertContains(pick, f'value="{self.a.pk}:1"')
        self.assertNotContains(pick, str(self.peer.pk))
        proof = self.step("sample", **self.proof, proof_share="on", proof_findings=["edge", "coil"])
        self.assertContains(self.history(self.a), "核对点 公开核对点")
        self.assertContains(self.history(self.a), "逐段核对拷边针距和漏针")
        self.assertContains(self.history(self.a), "对照封样试盘带")
        self.assertContains(self.history(self.a), "PRIVATE-BASIS")
        self.assertNotContains(self.history(self.b), "PRIVATE-DEFECT")
        self.step("sample", action="proof", item="A", version="V2", decision="确认封样", location="样柜",
                  evidence="复验", correction="复验通过", checkpoint="公开核对点",
                  proof_supplier=f"{self.b.pk}:1", proof_supplier_basis="SECOND-FACTORY")
        self.material(self.a, "A1", 1)
        self.material(self.b, "B1", 2)
        self.assertNotContains(self.history(self.b), "PRIVATE-BASIS")
        self.assertNotContains(self.history(self.b), "PRIVATE-DEFECT")
        self.assertNotContains(self.history(self.a), "SECOND-FACTORY")
        self.assertContains(self.history(self.b), "SECOND-FACTORY")
        review = self.client.get(self.step_url("review"))
        self.assertContains(review, "公开核对点")
        for word in ("PRIVATE-BASIS", "SECOND-FACTORY", "PRIVATE-DEFECT", "拷边铁丝规格混用"):
            self.assertNotContains(review, word)
        edit = dict(label="甲厂更名", specialty="织带", source="模拟", version=1, status="暂停合作",
                    csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.directory + f"&edit={self.a.pk}", edit).status_code, 302)
        self.a.refresh_from_db()
        page = self.history(self.a)
        self.assertContains(page, "甲厂（名录第 1 版）")
        self.assertContains(page, "拷边铁丝规格混用")
        self.assertContains(page, f"#{proof.pk}")
        self.assertNotContains(page, "PO-A1")
        self.assertNotContains(page, "PO-B1")
        self.assertFalse(self.order.steps.filter(kind__in=("claim", "stock")).exists())

    def test_no_mixed_provenance_or_duplicate_codes(self):
        for changes, reason in ((dict(proof_supplier_basis=""), "请同时选择"),
                                (dict(proof_supplier=""), "请同时选择"),
                                (dict(proof_supplier=f"{self.a.pk}:2"), "供样厂资料已变化"),
                                (dict(proof_supplier=f"{self.peer.pk}:1"), "供样厂资料已变化"),
                                (dict(defect_codes=["short", "short"]), "重复登记"),
                                (dict(defect=""), "请填写发现的问题")):
            self.step("sample", reason, **dict(self.proof, **changes))
        self.step("sample", **self.proof)
        self.step("sample", "同一款同版", **dict(self.proof, proof_supplier=f"{self.b.pk}:1"))
        self.assertEqual(self.order.steps.filter(kind="proof").count(), 1)

    def test_overdue_unreceived_and_partial_until_accepted_with_claim_difference(self):
        self.material(self.a, "M", 1)
        self.material(self.b, "N", 2)
        self.assertNotContains(self.history(self.a), "尚缺")
        self.step("review", decision="核对通过", sample="样", note="核对")
        self.assertContains(self.history(self.b), "尚缺 100 码")
        self.assertFalse(self.order.steps.filter(kind="stock").exists())
        receipt = dict(material="M", movement="到货验收", amount=61, bad=1, day=flow.day(-3),
                       note="实查凭据", location="仓", defect_codes=list(DEFECTS))
        first = self.step("stock", **receipt)
        self.step("stock", "只有到货验收", **dict(receipt, movement="生产领料", amount=1, bad=0))
        claim = self.step("stock", action="claim", receipt=first.pk, issue="本批返工凭据", remedy="返工",
                          contact="经办", deadline=flow.day(), status="待追偿", expected=200, repaid=50,
                          offset=10, payment_proof="模拟凭据")
        count = TradeStep.objects.count()
        page = self.history(self.a)
        self.assertContains(page, "逾期 3 天")
        self.assertContains(page, "已合格入库 60 码 · 尚缺 40 码")
        self.assertContains(page, "差额 140 元")
        self.assertContains(page, f"claim={first.pk}#claim")
        self.assertContains(page, f"处理记录 #{claim.pk}")
        for text in DEFECTS.values():
            self.assertContains(page, text)
        self.assertNotContains(self.history(self.b), "实查凭据")
        self.assertEqual(TradeStep.objects.count(), count)
        self.step("stock", **dict(receipt, day=flow.day(), amount=40, bad=0, defect_codes=[]))
        after = self.history(self.a)
        self.assertNotContains(after, "尚缺")
        self.assertContains(after, "合格入库晚 3 天")
        self.assertContains(after, "差额 140 元")
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
