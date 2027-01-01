"""Sample response replays, fees and parcel updates through the owner forms."""
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_samples import sample_summary
from . import test_trade_handoff as flow


class RelaySampleCycles(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = flow.reverse("enterprise-trade-operations")
        self.shipping = flow.reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.seal = dict(action="proof", item="A", version="V1", evidence="模拟回复 1",
                         decision="确认封样", location="柜一", checkpoint="宽度")

    def test_sample_labels_explain_conditions_before_submit(self):
        page = self.client.get(self.step_url("sample"))
        for label in ("发现的问题（退回时必填）", "整改与复验结果（曾退回的款式封样时必填）",
                      "封样位置或确认图编号（封样时必填）", "采购、车间与质检核对点（退回或封样时必填）"):
            with self.subTest(label=label):
                self.assertContains(page, label)
                self.assertNotContains(page, label + "（选填）")
        self.assertContains(page, "核对点会写入生产指令和采购草稿")
        self.assertContains(page, "（选填）")  # Unconditional optional fields elsewhere on the same page.

    def test_sample_rejection_needs_checkpoint_but_pending_does_not(self):
        pending = dict(self.seal, decision="待客户确认", checkpoint="", location="")
        rejected = dict(pending, decision="退回整改", defect="颜色偏浅")
        self.step("sample", "退回时请填写发现的问题", **rejected)
        self.step("sample", **dict(rejected, checkpoint="对照色卡"))
        self.step("sample", **dict(pending, version="V2"))
        self.assertEqual(self.order.steps.filter(kind="proof").count(), 2)
        self.assertEqual(self.order.steps.filter(kind="proof").last().details["decision"], "待客户确认")

    def test_relay_duplicate_seal_preserves_production_review(self):
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="工厂", name="M",
                  purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样", unit="码",
                  usage=1, unit_price=2)
        self.step("sample", **self.seal)
        self.step("review", decision="核对通过", sample="样", note="确认")
        self.assertTrue(state(self.order)["approved"])
        self.step("sample", "这条产前样记录已保存", **self.seal)
        self.assertTrue(state(self.order)["approved"])
        self.assertEqual(self.order.steps.filter(kind="proof").count(), 1)
        self.step("sample", **dict(self.seal, location="柜二", evidence="模拟移柜"))
        self.assertFalse(state(self.order)["approved"])

    def test_relay_replayed_response_cannot_clear_pending_revision(self):
        self.step("sample", **self.seal)
        self.step("sample", action="proof", item="A", version="V2", evidence="模拟送样", decision="待客户确认")
        self.step("sample", "这条产前样记录已保存", **self.seal)
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        self.step("sample", **dict(self.seal, version="V2", evidence="模拟回复 2"))
        self.assertFalse(state(self.order)["proof_pending"])

    def test_relay_rejection_cycles_and_missing_response_are_per_style(self):
        self.step("design", item="B", name="花带", request="模拟", spec="卷带", color="蓝",
                  qty=50, per_box=50, sample="样")
        reject = dict(self.seal, decision="退回整改", defect="宽度不足")
        self.step("sample", **reject)
        self.step("sample", **dict(self.seal, item="B"))
        self.step("sample", **dict(reject, version="V2", evidence="第二次拒绝"))
        self.step("sample", "复样的新编号", **dict(self.seal, version="v1", correction="复查"))
        self.step("sample", "整改与复验结果", **dict(self.seal, version="V3"))
        response = self.client.post(self.step_url("sample"), dict(
            self.seal, version="V3", evidence=" ", correction="已复查", revision=self.order.revision,
            csrfmiddlewaretoken=self.csrf))
        self.assertIn("evidence", response.context["proof_form"].errors)
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        self.step("sample", **dict(self.seal, version="V3", correction="已复查", evidence="模拟回复 3"))
        self.assertFalse(state(self.order)["proof_pending"])

    def test_relay_same_sample_id_fees_revisions_and_parcel_return(self):
        self.step("design", item="B", name="花带", request="模拟", spec="卷带", color="蓝",
                  qty=50, per_box=50, sample="样")
        self.step("contract", contract="C", amount=1000, deposit=0, balance_date=flow.day(10), terms="模拟")
        fee = dict(item="A", sample_id="S1", edition="新制", plate=60, film=25, proof_fee=15,
                   payer="客户", minimum=100, deducted=50, evidence="模拟抵扣")
        first = self.step("sample", **fee)
        other = self.step("sample", item="B", sample_id="S1", edition="改版", plate=1, film=0,
                          proof_fee=4, payer="自担")
        self.step("sample", "调低已抵", **dict(fee, deducted=25))
        current = self.step("sample", **dict(fee, deducted=25, evidence="模拟更正"))
        snapshot = state(self.order)
        fees = sample_summary(snapshot)
        self.assertEqual((fees["own"], fees["customer"], fees["applied"], fees["available"]), (5, 100, 25, 75))
        self.assertEqual(snapshot["balance"], 1000)
        self.assertFalse(snapshot["groups"]["payment"])
        fields = dict(action="parcel", carrier="模拟", tracking="R1", sent=flow.day(-3),
                      signed=flow.day(-2), wait_days=2, postage=7, outcome="待回访")
        self.step("sample", "同一样品请选择一个版次", **fields, swatches=[first.pk, current.pk])
        fields.update(swatches=[current.pk, other.pk])
        row = self.step("sample", **fields)
        self.assertEqual(row.details["contents"], "A · S1、B · S1")
        self.assertContains(self.client.get(self.ops), "寄样回访到期 · R1")
        self.step("sample", "请填写反馈", **dict(fields, editing=row.pk, outcome="已退回"))
        self.step("sample", **dict(fields, editing=row.pk, outcome="已退回", feedback="模拟退回"))
        self.assertNotContains(self.client.get(self.ops), "寄样回访到期")
        self.assertContains(self.client.get(self.ops + "?report=samples"), "待回访 0 次，快递费 7 元", count=3)
