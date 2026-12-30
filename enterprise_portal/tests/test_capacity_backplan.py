from datetime import timedelta

from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_backplan import _days
from enterprise_portal.trade_calendar import ShiftCalendar
from . import test_capacity_readback as fixture
from .test_trade_handoff import day


class BackplanTests(EmailVerifiedTestCase):
    base = fixture.CapacityReadbackTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    step = base.step
    step_url = base.step_url
    verified_client = base.verified_client
    prepare = base.prepare
    schedule = base.schedule
    create = base.create
    incident = base.incident
    frozen = base.frozen

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.cards = self.ops + "?report=equipment"
        self.card = dict(code="M-01", name="模拟卷带机", station="卷带台", keeper="班组",
                         interval=30, next_service=day(5), csrfmiddlewaretoken=self.csrf)
        self.job = dict(item="A", process="卷带", station="卷带台", operator="甲班", start=day(),
                        machines=1, workers=1, rate=100, sequence=1)
        self.machine = self.create(supported_processes="卷带")

    def read(self, tab="plan", extra=""):
        before = self.frozen(self.order)
        page = self.client.get(self.step_url(tab) + extra)
        self.assertContains(page, 'id="capacity-backplan"')
        self.assertEqual(before, self.frozen(self.order))
        return page, page.context["backplan"]["rows"]

    def test_batch_rate_and_backward_limits(self):
        self.prepare("PAIR")
        self.job.update(start=day(14))
        for kwargs in (dict(batch_pieces=6), dict(daily_cycles=4),
                       dict(batch_pieces=6, daily_cycles=5)):
            self.step("plan", "乘积须等于单工位日产量", **dict(self.job, machines=2, rate=24, **kwargs))
        self.step("plan", **dict(self.job, machines=2, rate=24, batch_pieces=6, daily_cycles=4))
        page, (row,) = self.read()
        self.assertContains(page, "白班缺口 4 件")
        self.assertEqual((row["plan"].latest, row["available"], row["finish"]), (day(13), 2, day(16)))
        self.assertEqual(row["slots"], 96)
        self.step("plan", **dict(self.job, process="卷二", sequence=2, rate=105, batch_pieces=7, daily_cycles=15))
        page, (first, second) = self.read("report")
        self.assertEqual((first["deadline"], first["short"], second["short"]), (day(14), 52, 100))
        self.assertContains(page, "每次 7 件")

    def test_same_machine_counts_partial_and_completed_peer_today(self):
        owner = self.prepare("ACTIVE")
        self.schedule(self.machine, rate=150)
        self.prepare("PEER")
        plan = self.schedule(self.machine, rate=150, operator="乙")
        for good in (0, 60, 40):
            if good:
                self.step("report", plan=plan.pk, day=day(), good=good, used=good, bad=0,
                          hours=1, waste=0, operator="乙")
            peer = self.order
            self.order = owner
            page, (row,) = self.read("report")
            self.assertEqual(row["shared"], dict(day=day(), demand="200", rate="150", short="50"))
            self.assertContains(page, "超出 50 件")
            self.assertNotContains(page, "白班可按期完成")
            self.order = peer

    def test_stop_and_scenario_preserve_original_but_defer_successor(self):
        self.prepare("CHAIN")
        self.schedule(self.machine, rest_days=str(day(14)))
        self.step("plan", **dict(self.job, sequence=2, station="包装台", process="包装"))
        self.incident(self.machine, "stop", 45)
        for extra in ("", "&resume_on="+str(day()), "&resume_on=bad", "&resume_on=x&resume_on=y"):
            page, (first, second) = self.read(extra=extra)
            self.assertEqual((first["plan"].finish, second["finish"]), (day(), day(1)))
            self.assertTrue(second["blocked"])
            self.assertEqual(page.context["backplan"]["invalid"], bool(extra))
            self.assertNotContains(page, "白班可按期完成")
        page, (first, second) = self.read(extra="&resume_on="+str(day(14)))
        self.assertEqual((first["finish"], second["finish"], second["short"]), (day(15), day(16), 100))
        self.assertEqual(first["plan"].finish, day())
        self.assertContains(page, "前道停机，完工待定")
        self.incident(self.machine, "resume", 20)
        page, rows = self.read()
        self.assertContains(page, "白班可按期完成", count=2)

    def test_mixed_rates_and_group_without_identity(self):
        main = self.prepare("MAIN")
        self.schedule(self.machine)
        self.prepare("OTHER")
        self.step("plan", **self.job)
        self.assertIsNone(self.read()[1][0]["shared"])
        self.prepare("UNKNOWN")
        self.schedule(self.machine, rate=80)
        self.order = main
        self.assertTrue(self.read()[1][0]["shared"]["mixed"])

    def test_one_piece_over_two_full_shifts(self):
        from enterprise_portal.models import TradeOrder
        self.order = TradeOrder.objects.create(owner=self.owner, number="FULL", customer="模拟",
                                               currency="CNY", due=day(1))
        self.step("design", item="A", name="带", request="模拟", spec="卷带", color="红",
                  qty=5001, per_box=10, sample="样")
        self.step("material", item="A", material="MA", category="标准件", spare=0,
                  vendor="模拟", name="纸管", purchase="P", tax="含税", arrival=day(), sequence=1,
                  checks="对样", unit="个", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.step("plan", **dict(self.job, machines=2, rate=1250))
        page, (row,) = self.read()
        self.assertEqual((row["plan"].latest, row["slots"], row["short"]), (day(-1), 5000, 1))
        self.assertContains(page, "白班缺口 1 件")

    def test_workday_arithmetic(self):
        for week in ("", "双休", "周日休"):
            cal = ShiftCalendar(dict(week=week, rest_days=str(day(1)), extra_days=str(day(5))))
            for offset in range(7):
                for n in range(65):
                    start = day(offset)
                    self.assertEqual(_days(cal, start, start+timedelta(days=n-1)),
                                     sum(cal.allows(day(i+offset)) for i in range(n)))
