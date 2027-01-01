"""Reconcile one order by material. Sample counts never stand in for stock units."""
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_readiness import production_queue
from . import test_trade_handoff as flow


class MaterialStockReadbackTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def prepare(self, number):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=flow.day(8))
        for item in "ABC":
            self.step("design", item=item, name="带", request="模拟", spec="卷带", color="红",
                      qty=120 if item == "C" else 100, per_box=10, sample="样")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(10), terms="模拟")
        for i, (item, unit) in enumerate(zip("ABC", ("米", "码", "个")), 1):
            self.step("material", item=item, material="M" + item, category="标准件", spare=0, vendor="模拟",
                      name="纸管" if item == "C" else "带", purchase="P", tax="含税", arrival=flow.day(),
                      sequence=i, checks="对样", unit=unit, unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.receive("A", 120, "Shared")
        self.receive("B", 96, "First", bad=3)
        self.receive("C", 120, "Shared")

    def receive(self, item, amount, lot, failed=0, bad=0, reject=""):
        return self.step("stock", reject, movement="到货验收", material="M" + item, day=flow.day(),
                         amount=amount, bad=bad, location="仓甲", note="实点", lot=lot, lot_units=20,
                         draw_pct=10, drawn=2, failed=failed, allowed_bad=0, inspection_rule="抽样")

    def check_material(self, item, counts):
        m = state(self.order)["materials"]["M" + item]
        self.assertEqual((m.required, m.received, m.shortage, m.issued, m.available, m.free), counts)

    def check_queue(self, ready):
        row, = production_queue(self.owner, flow.day())["rows"]
        self.assertEqual(row["pk"], self.order.pk)
        self.assertEqual(set(row["ready"]), set(ready))
        self.assertEqual(row["urgent"], "B" not in ready)
        if "B" not in ready:
            self.assertEqual(len(row["missing"]), 1)
            self.assertIn("B · MB 带 缺 7 码", row["missing"][0])
            self.assertEqual(row["label"], "部分齐套，整单仍缺料")
        else:
            self.assertFalse(row["missing"])

    def issue_and_return(self):
        fields = dict(material="MC", day=flow.day(), bad=0, location="仓甲", note="核对")
        self.step("stock", **fields, movement="生产领料", amount=110)
        plan = self.step("plan", item="C", process="整理", station="台", operator="班", start=flow.day(),
                         machines=1, workers=1, rate=120, sequence=1)
        self.step("report", plan=plan.pk, day=flow.day(), operator="班", hours=2, good=100, bad=0, used=102, waste=2)
        self.check_material("C", (120, 120, 0, 110, 10, 10))
        for amount, error, net in ((9, "最多可退 8", 110), (3, "", 107), (6, "最多可退 5", 107),
                                   (5, "", 102), (1, "最多可退 0", 102)):
            self.step("stock", error, **dict(fields, location="仓乙", movement="余料退库", amount=amount))
            self.check_material("C", (120, 120, 0, net, 120 - net, 120 - net))
            if amount == 3:
                self.assertEqual(self.client.get(self.step_url("stock")).status_code, 200)
        rows = [r.details for r in state(self.order)["groups"]["stock"] if r.details["material"] == "MC"]
        self.assertEqual([(r["location"], r["movement"], r["amount"]) for r in rows],
                         [("仓甲", "到货验收", "120"), ("仓甲", "生产领料", "110"),
                          ("仓乙", "余料退库", "3"), ("仓乙", "余料退库", "5")])

    def test_mixed_coverage_separates_holds_units_and_returns(self):
        self.prepare("Mixed")
        self.receive("B", 7, "Shared", failed=1)
        self.issue_and_return()
        self.check_material("A", (100, 120, 0, 0, 120, 120))
        self.check_material("B", (100, 93, 7, 0, 93, 93))
        self.check_queue("AC")
        self.step("stock", "超过可用数量 93", movement="生产领料", material="MB",
                  day=flow.day(), amount=94, bad=0, location="仓甲", note="模拟")
        material, stock, plan = (self.client.get(self.step_url(tab)) for tab in ("material", "stock", "plan"))
        waiting = self.client.get(self.ops + "?report=readiness")
        self.assertContains(waiting, "部分齐套，整单仍缺料")
        self.assertContains(waiting, "缺 7 码")
        self.assertNotContains(waiting, "已齐套，待排工序")
        self.receive("B", 7, "shared")
        self.receive("B", 7, "Shared", reject="不能重复验收")
        self.check_material("B", (100, 100, 0, 0, 100, 100))
        self.check_queue("ABC")
        cleared = self.client.get(self.step_url("material"))
        self.assertNotContains(cleared, "待复检 7 码")
        self.assertContains(self.client.get(self.ops + "?report=readiness"), "已齐套，待排工序")
        for page in (material, stock, plan):
            self.assertContains(page, "待复检 7 码，未入库", count=1)
            self.assertContains(page, "净领用<small>已扣退库</small>")
            self.assertContains(page, 'aria-label="各款备料明细"')
        self.assertContains(stock, "实点 7 码，抽检单位共 20 个")

    def test_latest_disposition_per_lot_and_partial_recheck(self):
        self.prepare("Lots")
        self.receive("B", 4, "Hold", failed=1)
        self.receive("B", 4, "hold", failed=1)
        self.receive("B", 3, "Second", failed=1)
        self.check_queue("AC")
        both = self.client.get(self.step_url("material"))
        self.receive("B", 4, "HOLD")
        self.check_material("B", (100, 97, 3, 0, 97, 97))
        one = self.client.get(self.step_url("material"))
        self.step("stock", material="MB", movement="整批退回", amount=3, bad=0, lot="Second",
                  day=flow.day(), location="仓甲", note="退供")
        self.check_material("B", (100, 97, 3, 0, 97, 97))
        none = self.client.get(self.step_url("stock"))
        self.assertNotContains(none, "待复检 3 码")
        self.assertContains(both, "待复检 7 码，未入库", count=1)
        self.assertContains(one, "待复检 3 码，未入库", count=1)

    def test_missing_decision_is_not_accepted_stock(self):
        self.prepare("Incomplete")
        self.step("stock", "补齐批号", material="MB", movement="到货验收", amount=7, bad=0,
                  day=flow.day(), location="仓甲", note="模拟", lot="Incomplete")
        self.check_queue("AC")
        # Model a tagged historical record with no disposition, only inside the test transaction.
        self.order.steps.create(actor=self.owner, kind="stock", details=dict(
            material="MB", movement="到货验收", day=flow.day().isoformat(), amount="7", bad="0",
            location="仓甲", note="模拟", lot="Legacy", result="旧单据"))
        self.check_material("B", (100, 93, 7, 0, 93, 93))
        self.check_queue("AC")
        page = self.client.get(self.step_url("material"))
        self.assertContains(page, "待复检 7 码，未入库")
        self.assertNotContains(page, "实点 7 码，抽检单位共")

    def test_incomplete_held_quantity_never_looks_like_a_complete_subtotal(self):
        self.prepare("Unknown")
        self.receive("B", 3, "Held", failed=1)
        self.order.steps.create(actor=self.owner, kind="stock", details=dict(
            material="MB", movement="到货验收", day=flow.day().isoformat(), bad="0",
            location="仓甲", note="模拟", lot="NoAmount", result="旧单据"))
        self.check_material("B", (100, 93, 7, 0, 93, 93))
        self.check_queue("AC")
        page = self.client.get(self.step_url("material"))
        self.assertNotContains(page, "待复检 3 码，未入库")
        self.assertContains(page, "待复检数量待核对，未入库")

    def test_task_stock_and_material_access_remain_separate(self):
        self.prepare("Roles")
        self.receive("B", 7, "StockOnly", failed=1)
        member = get_user_model().objects.create_user(username="material-check")
        self.step("assign", member=member.username, duty="material", method="分配")
        staff = EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab="
        denied = staff.get(url + "stock")
        self.assertNotContains(denied, "StockOnly", status_code=403)
        limited = staff.get(url + "material")
        self.assertNotContains(limited, "StockOnly")
        self.assertNotContains(limited, "待复检 7 码")
        self.step("assign", member=member.username, duty="stock", method="分配")
        allowed = staff.get(url + "stock")
        self.assertContains(allowed, "StockOnly")
        self.assertNotContains(allowed, "确认两单实物交接")
        self.step("assign", member=member.username, duty="stock", method="撤回")
        self.assertNotContains(staff.get(url + "stock"), "StockOnly", status_code=403)
        self.assertContains(allowed, "待复检 7 码，未入库")
