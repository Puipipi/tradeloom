"""Owner-only review of net issues and reports with no material allocation."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state, usage_comparison
from . import test_trade_handoff as workflow

day = workflow.day


class UsageReconciliationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def report(self, plan, good, used, waste, bad=0):
        return self.step("report", plan=plan.pk, day=day(), operator="甲班", hours=1, good=good, bad=bad,
                         used=used, waste=waste, note="PRIVATE-REPORT")

    def section(self, tab="report"):
        response = self.client.get(self.step_url(tab))
        self.assertEqual(response.status_code, 200)
        return response.content.decode().split("<h2>实际耗料与报价预留</h2>", 1)[1].split("</section>", 1)[0]

    def test_two_materials_two_operations_returns_and_unallocated_reports(self):
        first, last = self.prepare_reports(mixed=True, two_stages=True)
        a = self.report(first, 60, "70.25", "7.025", bad=15)
        b = self.report(last, 40, 80, 1)
        fields = dict(movement="余料退库", day=day(), bad=0, location="架", note="实点")
        self.step("stock", material="M", amount="7.5", **fields)
        self.step("stock", material="N", amount=80, **fields)
        self.step("stock", material="N", amount=1, return_basis="实点节省", **fields)
        for tab in ("plan", "report"):
            card = self.section(tab)
            self.assertIn("未拆分用料，不合并比较", card)
            self.assertIn("最高累计合格数 60 件", card)
            self.assertIn("领料 100 码，退库 7.5 码，净领用 92.5 码", card)
            self.assertIn("定额 60 码，净领多 32.5 码", card)
            self.assertIn("领料 200 克，退库 81 克，净领用 119 克", card)
            self.assertIn("定额 120 克，净领少 1 克", card)
            self.assertIn(f"日报 #{a.pk}", card)
            self.assertIn(f"日报 #{b.pk}", card)
            self.assertIn("卷带 · 合格率 80.0%", card)
            self.assertIn("未分配投入 70.25，报废 7.025，报废占投入 10.0%", card)
            self.assertIn("未分配投入 80，报废 1", card)
            for unsupported in ("150.25", "投入 70.25 码", "报价另留", "PRIVATE-REPORT", "单价"):
                self.assertNotIn(unsupported, card)

    def test_one_material_multiple_operations_cannot_pool_or_assume_loss(self):
        first, last = self.prepare_reports(two_stages=True)
        self.report(first, 100, 100, 0)
        self.report(last, 100, 100, 0)
        card = self.section()
        self.assertIn("定额 100 码，净领与定额相同", card)
        self.assertIn("各物料损耗率和报价差异待核对", card)
        self.assertEqual(card.count("未分配投入 100，报废 0"), 2)
        self.assertNotIn("投入 200", card)
        self.assertNotIn("未超出预留用量", card)

    def test_no_good_and_zero_input_do_not_create_a_percentage_or_standard(self):
        plan, = self.prepare_reports(mixed=True)
        self.report(plan, 0, 0, 0, bad=3)
        card = self.section()
        self.assertIn("暂无合格件，定额待核对", card)
        self.assertIn("未分配投入 0，报废 0，报废占投入待核对", card)
        self.assertNotIn("净领多", card)
        self.assertNotIn("报废占投入 0.0%", card)

    def test_packaging_same_unit_and_other_item_are_not_merged(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Two", customer="模拟",
                                               currency="CNY", due=day(10))
        for item in ("A", "B"):
            self.step("design", item=item, name="丝带", request="测试", spec="带", color="红",
                      qty=100, per_box=50, sample="样")
        materials = [("A", "M", "标准件", 1), ("A", "P", "包装材料", "0.5"), ("B", "N", "标准件", 3)]
        for seq, (item, code, category, usage) in enumerate(materials, 1):
            self.step("material", item=item, material=code, category=category, spare=0, vendor="模拟",
                      name="带<红>", purchase="采购", tax="含税", arrival=day(), sequence=seq, checks="对样",
                      unit="码", usage=usage, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="已核")
        for item, code, category, usage in materials:
            for movement in ("到货验收", "生产领料"):
                self.step("stock", material=code, movement=movement, day=day(), amount=100, bad=0,
                          location="仓", note="模拟")
        plans = [self.step("plan", item=item, process="卷带", station=item, operator=item, start=day(),
                           machines=1, workers=1, rate=100, sequence=1) for item in ("A", "B")]
        self.report(plans[0], 25, "10.000001", "0.000001")
        self.report(plans[1], 30, 90, 0)
        card = self.section()
        self.assertIn("包装材料 P · 带&lt;红&gt;", card)
        self.assertIn("定额 12.5 码，净领多 87.5 码", card)
        self.assertIn("定额 25 码，净领多 75 码", card)
        self.assertIn("未分配投入 10.000001，报废 0.000001", card)
        self.assertEqual(card.count("净领用 100 码"), 2)
        self.assertNotIn("净领用 200 码", card)
        self.assertIn("缺少开工前同版款式的实报测算", card)
        self.assertNotIn("未分配投入 90", card)

    def test_incomplete_snapshot_does_not_render_unknowns_as_zero_or_assign_a_unit(self):
        plan, = self.prepare_reports(mixed=True)
        self.report(plan, 10, 12, 1)
        snapshot = state(self.order)
        # Partial readback only. Do not alter append-only records.
        snapshot["groups"]["report"][0].details.update(used=None, waste="")
        snapshot["materials"]["M"].details["unit"] = ""
        lines = [text for item, text in usage_comparison(snapshot)]
        self.assertIn("未分配投入 待核对，报废 待核对，报废占投入待核对", lines[-1])
        material = next(text for text in lines if "标准件 M" in text)
        self.assertIn("单位待核对", material)
        self.assertNotIn("净领多", material)

    def test_read_only_reopening_uses_no_queries_for_the_comparison_and_keeps_roles(self):
        first, = self.prepare_reports(mixed=True)
        self.assertNotContains(self.client.get(self.step_url("report")), "实际耗料与报价预留")
        self.report(first, 5, 10, 1)
        worker = get_user_model().objects.create_user(username="report-review")
        self.step("assign", member=worker.username, duty="report", method="分配")
        snapshot = state(self.order)
        with self.assertNumQueries(0):
            result = list(usage_comparison(snapshot))
            self.assertEqual(result, list(usage_comparison(snapshot)))
        with CaptureQueriesContext(connection) as queries:
            card = self.section()
            self.assertEqual(card, self.section())
        writes = [q["sql"] for q in queries if q["sql"].lstrip().startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertFalse([q for q in writes if "enterprise_portal_trade" in q])
        self.assertIn("未分配投入 10", card)
        staff = workflow.fixtures.EmailVerifiedClient()
        staff.force_login(worker)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.assertNotContains(staff.get(url), "实际耗料与报价预留")
        self.assertNotContains(staff.get(url), "未分配投入 10")
        other, _ = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(self.step_url("report")), "未分配投入 10", status_code=404)
