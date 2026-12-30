from decimal import Decimal
from math import ceil
from fractions import Fraction

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow
from . import test_trade_benchmark as bench
from .test_trade_handoff import day


class MixedPerformanceTests(EmailVerifiedTestCase):
    base = bench.BenchmarkTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    submit = base.submit
    report = base.report
    compare = base.compare
    make_plan = base.make_plan
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Performance", currency="CNY",
                                               customer="模拟", due=day(10))
        self.url = self.step_url("report") + "&wages=1"

    def test_six_stages_daily_and_weekly_reconcile_mixed_wages(self):
        names = ["粘纸管", "卷带", "贴美纹胶纸", "手结蝴蝶结", "装胶袋贴标", "装箱封箱"]
        self.step("design", item="A", name="带", request="模拟", spec="卷带", color="红",
                  qty=2480, per_box=10, sample="样")
        measurements = []
        for process, seconds in zip(names, (667, 858, 960)):
            measurements.append(self.step("labor", item="A", process=process, seconds=seconds,
                                          pieces=100, wage=14, factor=80))
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟厂", name="带",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=day(), amount=2480, bad=0, location="仓", note="样")
        plans = [self.step("plan", item="A", process=name, station=name, operator="班", start=day(),
                           machines=1, workers=1, rate=2480, sequence=i) for i, name in enumerate(names, 1)]
        reports = []
        for i, plan in enumerate(plans):
            row = self.step("report", plan=plan.pk, day=day(), good=2480, bad=0, used=0 if i else 2480,
                            waste=0, operator="班", hours=8)
            reports.append(row)
            method, rate = ("按人时", "14") if i == 1 else ("按合格件", "0.03")
            self.assertEqual(self.submit(row, method, rate, payee=f"核对人{i}").status_code, 302)
            self.order.refresh_from_db()
        work = self.client.get(self.step_url("report"))
        for key in ("daily", "weekly"):
            self.assertEqual(len(work.context[key]), 6)
        self.first = reports[0]
        page = self.compare(target="310")
        self.assertEqual(page.context["subtotal"], 484)
        b = page.context["comparison"]
        self.assertEqual((b["speed"], b["threshold"], b["gap"], b["attainment"]), (310, 2480, 0, 100))
        self.assertEqual(b["amount"], Decimal("74.40"))
        self.assertContains(page, "已达标，超出 0 件")
        before = list(self.order.steps.values_list("id", "details"))
        for i, m in enumerate(measurements):
            self.first = reports[i]
            for factor in (100, 80, 60, 50):
                page = self.compare(target="", measurement=m.pk, factor=factor, gap_points=".01",
                                    approved_points="on", bonus=".02", approved_bonus="on")
                b = page.context["comparison"]
                threshold = ceil(Fraction(8*3600*factor, (667, 858, 960)[i]))
                self.assertEqual(b["threshold"], threshold)
                self.assertEqual(b["penalty_points"], max(0, threshold-2480)*Decimal(".01"))
                self.assertEqual(b["reward"], max(0, 2480-threshold)*Decimal(".02"))
                self.assertEqual(b["amount"], 112 if i == 1 else Decimal("74.40"))
                self.assertContains(page, "不抵扣工资")
        self.assertEqual(before, list(self.order.steps.values_list("id", "details")))

    def basis(self, **changes):
        self.plan = self.make_plan("粘纸管")
        self.first = self.report(hours=1, good=0)
        self.submit(self.first, payee="甲")
        self.details = dict(item="A", process="粘纸管", seconds="6.67", pieces=1, wage=14) | changes
        self.m = self.order.steps.create(actor=self.owner, kind="labor", details=self.details)

    def test_explicit_scope_and_rule_only(self):
        self.basis()
        options = dict(target="", measurement=self.m.pk, factor=80, gap_points="0.25", approved_points="on")
        for bad in (dict(target=310), dict(factor=30), dict(factor=""), dict(factor=[50, 80]),
                    dict(approved_points="false"), dict(approved_points=["on","on"]), dict(gap_points=-1),
                    dict(individual=""), dict(revision=0), dict(measurement="other")):
            self.assertIsNone(self.compare(**(options | bad)).context["comparison"])
        page = self.compare(**options)
        self.assertContains(page, "无合格件，不能折算件价")
        self.assertEqual(page.context["comparison"]["attainment"], 0)
        for fields in (dict(item="B"), dict(process="粘纸管二"), dict(seconds=0)):
            other = self.order.steps.create(actor=self.owner, kind="labor", details=self.details | fields)
            self.assertIsNone(self.compare(**dict(options, measurement=other.pk)).context["comparison"])
        self.assertIsNone(self.compare(**options).context["comparison"])

    def test_worked_hours_weighted_and_not_rounded_per_day(self):
        self.basis(seconds=7)
        self.submit(self.report("2025-12-30", "6", 3600), "按合格件", ".03", payee="甲")
        page = self.compare(target="", measurement=self.m.pk, factor=100)
        b = page.context["comparison"]
        self.assertEqual((b["threshold"], b["extra"], b["attainment"]), (3600, 0, 100))
        self.assertEqual(b["amount"], Decimal("112.04"))
        self.assertEqual([r["good"] for r in b["periods"] if r["period"] == "周报"], [3600])
        self.assertEqual(len(b["periods"]), 3)
