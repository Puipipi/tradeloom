"""Keep physical roll lengths distinct from the existing quantity ledger."""
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_remnants import available_lots
from . import test_trade_handoff as flow


class RemnantContinuityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def prepare(self, number, spec, qty=1, usage=5, unit="米"):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=flow.day(8))
        self.step("design", item="A", name="织带", request="模拟", spec=spec, color="红",
                  qty=qty, per_box=1, sample="样品")
        self.step("contract", contract=number, amount=30, deposit=0, balance_date=flow.day(10), terms="模拟")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟厂",
                  name="带", purchase="P", tax="含税", arrival=flow.day(), sequence=1,
                  checks="对样", unit=unit, unit_price=1, usage=usage)
        self.step("review", decision="核对通过", sample="样品", note="核对通过")
        self.assertEqual(state(self.order)["items"]["A"].details["spec"], spec)
        return self.order

    def stock(self, movement, amount, reject=""):
        return self.step("stock", reject, movement=movement, amount=amount, material="M",
                         day=flow.day(), bad=0, location="仓", note="模拟")

    def source(self, unit="米"):
        source = self.prepare("Origin", "普通备料", 100, 1, unit)
        self.stock("到货验收", 132)
        self.stock("生产领料", 110)
        plan = self.step("plan", item="A", process="整理", station="台", operator="班",
                         start=flow.day(), machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=flow.day(), operator="班",
                  hours=2, good=100, bad=0, used=102, waste=2)
        return source

    def count(self, tag, remaining, reject="", **roll):
        return self.step("stock", reject, action="remnant", material="M", tag=tag, bin_name="A3",
                         day=flow.day(), remaining=remaining, evidence="实点", **roll)

    def transfer(self, lot, amount, reject=""):
        return self.step("stock", reject, action="reuse", material="M", source_lot=lot.pk,
                         location="新仓", evidence="核对实物", checked="on", amount=amount)

    def test_return_bounded_by_issue_and_report(self):
        source = self.source()
        self.stock("余料退库", 111, "超过可用数量 110")
        self.stock("余料退库", 9, "最多可退 8")
        self.stock("余料退库", 8)
        self.stock("余料退库", 1, "最多可退 0")
        self.count("Pair", 6, roll_count=2, single_length=3)
        m = state(source)["materials"]["M"]
        self.assertEqual((m.received, m.issued, m.available, m.reserved, m.free), (132, 102, 30, 6, 24))
        self.assertEqual(source.steps.filter(kind="stock").count(), 3)

    def test_picker_preserves_per_roll_evidence_and_unknowns(self):
        source = self.source()
        self.count("Pair", 6, "同时填写", roll_count=2)
        self.count("Pair", 6, "实点数量不符", roll_count=2, single_length=5)
        pair = self.count("Pair", 6, roll_count=2, single_length=3)
        single = self.count("Single", 6, roll_count=1, single_length=6)
        unknown = self.count("Unknown", 6)
        page = self.client.get(self.step_url("stock"))
        target = self.prepare("Picker", "须连续 5 米，不拼接")
        picker = self.client.get(self.step_url("stock") + "&reuse=1")
        choices = dict(picker.context["reuse_form"].fields["source_lot"].choices)
        self.assertEqual(set(choices), {"", str(pair.pk), str(single.pk), str(unknown.pk)})
        self.assertFalse(available_lots(self.other_owner, target))
        self.assertEqual(state(source)["materials"]["M"].reserved, 18)
        self.assertEqual(state(target)["materials"]["M"].shortage, 5)
        self.transfer(pair, 5, "整卷转出")
        self.assertContains(picker, "总量不代表连续可用长度")
        for lot, detail in ((pair, "2 卷，每卷 3 米"), (single, "1 卷，每卷 6 米"), (unknown, "每卷余长未登记")):
            self.assertIn("总量 6 米 · " + detail, choices[str(lot.pk)])
            self.assertContains(page, detail)
        self.assertContains(picker, "展开核对各批余量与卷长")

    def test_separate_rolls_cannot_supply_five_by_splitting_second(self):
        source = self.source()
        a, b = [self.count(tag, 3, roll_count=1, single_length=3) for tag in ("Left", "Right")]
        target = self.prepare("Five", "须连续 5 米，不拼接")
        self.transfer(a, 5, "超过本批余量")
        self.transfer(a, 3)
        self.transfer(a, 2, "余料有变")
        self.transfer(b, 3, "超过本单当前缺口")
        self.transfer(b, 2, "整卷转出")
        left, right = (state(order)["materials"]["M"] for order in (source, target))
        self.assertEqual((left.sent, left.reserved, right.carried, right.shortage), (3, 3, 3, 2))
        self.assertEqual(left.available + right.available, 22)
        self.assertEqual(target.steps.filter(kind="stock").count(), 1)
        self.assertNotContains(self.client.get(self.step_url("stock")), "总量已齐")

    def test_two_short_rolls_cover_only_the_total_on_office_views(self):
        source = self.source()
        lots = [self.count(tag, 3, roll_count=1, single_length=3) for tag in ("Left", "Right")]
        target = self.prepare("Aggregate", "须连续 5 米，不拼接，另需 1 米", usage=6)
        for lot in lots:
            received = self.transfer(lot, 3)
            sent = source.steps.get(pk=received.details["source_step"])
            self.assertEqual((sent.details["tag"], sent.details["single_length"]), (lot.details["tag"], "3"))
        left, right = (state(order)["materials"]["M"] for order in (source, target))
        self.assertEqual((left.sent, left.reserved, right.received, right.carried, right.shortage), (6, 0, 0, 6, 0))
        self.assertEqual(left.available + right.available, 22)
        page = self.client.get(self.step_url("stock"))
        board = self.client.get(self.ops + "?report=readiness")
        self.assertContains(page, "另转入 6")
        self.assertContains(board, "Aggregate")
        self.assertContains(page, "总量已齐")
        self.assertContains(page, "整段用料请核对每卷余长和实物")
        self.assertContains(board, "合格到货和余料转入的总量")
        self.assertContains(board, "按总量已齐 1/1 款")
        self.assertContains(board, "总量不代表连续可用长度")

    def test_single_five_and_unmeasured_five_have_distinct_records(self):
        source = self.source()
        known = self.count("Whole", 5, roll_count=1, single_length=5)
        unknown = self.count("Unmeasured", 5)
        pages = []
        for lot, number, length in ((known, "Exact", "5"), (unknown, "Unverified", None)):
            target = self.prepare(number, "须连续 5 米，不拼接")
            receipt = self.transfer(lot, 5)
            sent = source.steps.get(pk=receipt.details["source_step"])
            self.assertEqual(sent.details.get("single_length"), length)
            self.assertEqual(receipt.details["origin"], str(source.pk))
            self.assertNotIn("single_length", receipt.details)
            m = state(target)["materials"]["M"]
            self.assertEqual((m.required, m.carried, m.received, m.shortage), (5, 5, 0, 0))
            pages.append(self.client.get(self.step_url("stock")))
        m = state(source)["materials"]["M"]
        self.assertEqual((m.sent, m.reserved, m.available), (10, 0, 12))
        self.assertFalse(available_lots(self.owner, target))
        for page in pages:
            self.assertNotContains(page, "已确认连续")
            self.assertContains(page, "整段用料请核对每卷余长和实物")

    def test_yard_recount_replaces_length_and_zero_removes_lot(self):
        dest = self.prepare("Yards", "整段", unit="码")
        self.source("码")
        lot = self.count("Yard", 5, roll_count=2, single_length="2.5")
        original = dict(available_lots(self.owner, dest))
        revised = self.count("Yard", "4.5", recount=lot.pk)
        updated = dict(available_lots(self.owner, dest))
        self.count("Yard", 0, recount=revised.pk)
        self.assertFalse(available_lots(self.owner, dest))
        self.assertEqual(state(self.order)["materials"]["M"].reserved, 0)
        self.assertEqual(set(updated), {str(revised.pk)})
        self.assertIn("2 卷，每卷 2.5 码", original[str(lot.pk)])
        self.assertIn("总量 4.5 码 · 每卷余长未登记", updated[str(revised.pk)])

    def test_non_length_unit_keeps_original_quantity(self):
        self.source("个")
        lot = self.count("Pack", 6)
        target = self.prepare("Packs", "包装", unit="个")
        self.assertTrue(dict(available_lots(self.owner, target))[str(lot.pk)].endswith(" · 6 个"))
        self.transfer(lot, 5)
        page = self.client.get(self.step_url("stock"))
        self.assertNotContains(page, "整段用料")
        self.assertNotContains(page, "每卷余长未登记")
