"""Owner capacity warnings must not alter confirmed plans, materials or worker rights."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_readiness import production_queue
from enterprise_portal.trade_risks import board
from . import test_machine_outage_readback as machines
from .test_trade_handoff import day


class CapacityReadbackTests(EmailVerifiedTestCase):
    base = machines.MachineOutageReadbackTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    step = base.step
    step_url = base.step_url
    verified_client = base.verified_client
    create = base.create
    schedule = base.schedule
    incident = base.incident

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

    def prepare(self, number, styles="A", signed=True):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=day(15))
        for item in styles:
            self.step("design", item=item, name="带", request="模拟", spec="卷带",
                      color="红", qty=100, per_box=10, sample="样")
        if signed:
            self.step("contract", contract=number, amount=100, deposit=0, balance_date=day(20), terms="模拟")
        for i, item in enumerate(styles, 1):
            self.step("material", item=item, material="M"+item, category="标准件", spare=0,
                      vendor="模拟", name="纸管", purchase="P", tax="含税", arrival=day(), sequence=i,
                      checks="对样", unit="个", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for item in styles:
            if item != "E":
                for movement in ("到货验收", "生产领料"):
                    self.step("stock", material="M"+item, movement=movement, amount=100,
                              day=day(), bad=0, location="仓", note="模拟")
            if item != "A":
                self.step("plan", **dict(self.job, item=item, station="台"+item, operator="班"+item))
        return self.order

    def frozen(self, order):
        order.refresh_from_db()
        return order.revision, list(order.steps.filter(kind="plan").order_by("pk").values_list("pk", "details"))

    def observe(self, order):
        self.order = order
        frozen = self.frozen(order)
        queue = self.client.get(self.ops+"?report=readiness")
        risks = self.client.get(self.ops+"?report=risks")
        detail = self.client.get(self.step_url("report"))
        for response in (queue, risks, detail):
            self.assertEqual(response.status_code, 200)
        row, = [r for r in queue.context["readiness_page"] if r["pk"] == order.pk]
        risk, = [r for r in risks.context["risks"]["page"] if r["pk"] == order.pk]
        self.assertEqual(self.frozen(order), frozen)
        return row, risk, queue, risks, detail

    def test_missing_fifth_lot_release_keeps_the_two_order_machine_warning(self):
        pair = self.prepare("PAIR", "ABCDE")
        first = self.schedule(self.machine)
        peer = self.prepare("PEER")
        self.schedule(self.machine, operator="乙班")
        before = self.frozen(peer)
        self.order = pair
        frozen = self.frozen(pair)[1]
        missing = self.observe(pair)
        self.assertEqual(missing[0]["ready"], list("ABCD"))
        self.assertContains(missing[2], "缺 100 个")
        lot = dict(material="ME", movement="到货验收", day=day(-1), amount=100, bad=0,
                   location="仓", note="模拟", lot="LOT5", lot_units=21, draw_pct=10, drawn=3,
                   failed=1, allowed_bad=0, inspection_rule="对样")
        self.step("stock", **lot)
        held = self.observe(pair)
        self.assertEqual(held[0]["ready"], list("ABCD"))
        self.assertEqual(state(pair)["materials"]["ME"].available, 0)
        self.assertContains(held[2], "部分齐套，整单仍缺料")
        passed = self.step("stock", **dict(lot, failed=0, day=day()))
        self.assertEqual(passed.details["inspection"], "复检通过")
        self.assertEqual(state(pair)["materials"]["ME"].available, 100)
        released = self.observe(pair)
        rival = self.observe(peer)
        self.assertEqual(released[0]["ready"], list("ABCDE"))
        self.assertFalse(released[0]["missing"])
        self.assertContains(released[4], "卷带台 与 PEER 排期重叠")
        self.assertEqual(released[4].context["plans"][str(first.pk)].next_count, 100)
        self.assertEqual(self.frozen(pair)[1], frozen)
        self.assertEqual(self.frozen(peer), before)
        with self.assertNumQueries(2):
            production_queue(self.owner, day())
        with self.assertNumQueries(3):
            board(self.owner, day(), {})
        important = board(self.owner, day(), {"level": "0"})
        clear = board(self.owner, day(), {"level": "2"})
        for row, risk, queue, risks, detail in (missing, held, released, rival):
            self.assertTrue(row.get("machine_overlap"))
            self.assertTrue(row["urgent"])
            self.assertEqual(risk["level"], 0)
            self.assertNotEqual(row["label"], "已齐套，已排工序")
            self.assertContains(queue, "多单占用同一指定设备")
            self.assertContains(risks, "多单占用同一指定设备")
        self.assertFalse(any(e["tab"] == "stock" for e in released[1]["events"]))
        self.assertCountEqual([r["pk"] for r in important["page"]], [pair.pk, peer.pk])
        self.assertFalse(list(clear["page"]))
        self.assertEqual(important["levels"][0][1], 2)

    def test_rest_day_then_stop_and_resume_leave_projected_dates_intact(self):
        now = self.prepare("ACTIVE")
        current = self.schedule(self.machine)
        later = self.prepare("REST")
        deferred = self.schedule(self.machine, operator="乙班", rest_days=str(day()))
        fixed = [self.frozen(o) for o in (now, later)]
        ready = self.observe(now)
        other = self.observe(later)
        self.assertEqual(ready[0]["label"], "已齐套，已排工序")
        self.assertFalse(ready[0]["urgent"])
        self.assertEqual(ready[1]["level"], 2)
        self.assertNotContains(ready[4], "排期重叠")
        row = other[4].context["plans"][str(deferred.pk)]
        self.assertEqual((row.begin, row.finish, row.next_count), (day(1), day(1), 0))
        self.assertContains(other[4], "今日未排班")
        self.incident(self.machine, "stop", 60)
        stopped = self.observe(now)
        self.assertContains(stopped[2], "M-01 停机中")
        self.assertEqual(stopped[1]["level"], 0)
        self.assertEqual(stopped[4].context["plans"][str(current.pk)].finish, day())
        self.incident(self.machine, "resume", 30)
        resumed = self.observe(now)
        self.assertEqual(resumed[0], ready[0])
        self.assertEqual(resumed[1]["level"], 2)
        self.assertEqual([self.frozen(o) for o in (now, later)], fixed)
        self.assertNotEqual(stopped[0]["label"], "已齐套，已排工序")
        self.assertContains(stopped[4], "指定设备停机中")
        self.assertNotContains(resumed[4], "指定设备停机中")

    def test_unknown_fit_and_distinct_machine_are_not_an_exact_conflict(self):
        a = self.prepare("KNOWN")
        self.schedule(self.machine)
        other = self.create(code="M-02")
        b = self.prepare("UNKNOWN")
        plan = self.schedule(other, operator="乙班")
        self.assertEqual(plan.details["machine_snapshot"]["fit"], "unknown")
        row, risk, queue, _, detail = self.observe(b)
        self.assertFalse(row.get("machine_overlap"))
        self.assertNotContains(queue, "多单占用同一指定设备")
        self.assertContains(detail, "适用性待核对")
        self.assertContains(detail, "卷带台 与 KNOWN 排期重叠")
        self.assertEqual(risk["level"], 2)
        self.assertNotEqual(a.pk, b.pk)
        self.assertContains(queue, "指定设备适用性待核对")

    def test_moved_machine_and_unsigned_peer_still_warn_without_disclosing_to_worker(self):
        original = self.prepare("ORIGINAL")
        self.schedule(self.machine)
        member = get_user_model().objects.create_user("capacity-report")
        self.step("assign", member=member.username, duty="report", method="分配")
        saved = self.frozen(original)
        target = self.cards+f"&machine={self.machine.pk}"
        edit = dict(self.card, action="edit", revision=self.machine.revision,
                    station="新台", code="M-03", supported_processes="卷带")
        self.assertEqual(self.client.post(target, edit).status_code, 302)
        self.machine.refresh_from_db()
        self.prepare("UNSIGNED", signed=False)
        self.schedule(self.machine, operator="乙班", station="新台")
        old = self.observe(original)
        self.assertNotContains(old[3], "UNSIGNED")
        self.incident(self.machine, "stop", 50)
        outage = self.observe(original)
        worker = EmailVerifiedClient(enforce_csrf_checks=True)
        worker.force_login(member)
        path = reverse("enterprise-trade-tasks")
        page = worker.get(path+f"?order={original.pk}&tab=report")
        self.assertEqual(page.status_code, 200)
        for text in ("UNSIGNED", "M-01", "M-03", "新台"):
            self.assertNotContains(page, text)
        for report in ("risks", "readiness"):
            self.assertEqual(worker.get(path+"?report="+report).status_code, 403)
        self.assertEqual(self.frozen(original), saved)
        self.assertTrue(old[0].get("machine_overlap"))
        self.assertEqual(old[1]["level"], 0)
        self.assertContains(old[4], "指定设备 与 UNSIGNED 排期重叠")
        self.assertContains(outage[4], "指定设备停机中")
        self.assertEqual([f.machine_id for f in outage[0]["stoppages"]], [self.machine.pk])
        self.assertContains(outage[3], "M-03 停机中")

    def test_unblocked_today_counts_even_when_rolling_dates_differ(self):
        parent = self.prepare("CHAIN")
        first = self.step("plan", **dict(self.job, station="备料台"))
        second = self.schedule(self.machine, sequence=2, process="包装", rate=20, operator="乙班")
        self.prepare("SHORT")
        self.schedule(self.machine, operator="丙班")
        self.order = parent
        self.step("report", plan=first.pk, day=day(), good=60, used=60, bad=0, hours=1, waste=0, operator="甲班")
        before = self.observe(parent)
        p = before[4].context["plans"][str(second.pk)]
        self.assertEqual((p.begin, p.next_count), (day(1), 20))
        self.assertContains(before[4], "今日建议任务重叠")
        self.step("report", plan=second.pk, day=day(), good=20, used=0, bad=0, hours=1, waste=0, operator="乙班")
        after = self.observe(parent)
        self.assertNotContains(after[4], "今日建议任务重叠")
        self.assertFalse(after[0].get("machine_overlap"))
        self.assertEqual(after[1]["level"], 2)
        self.assertTrue(before[0].get("machine_overlap"))
        self.assertEqual(before[1]["level"], 0)

    def test_completed_machine_work_releases_warning_without_editing_peer(self):
        a = self.prepare("DONE")
        first = self.schedule(self.machine)
        b = self.prepare("LEFT")
        self.schedule(self.machine, operator="乙班")
        before = self.observe(b)
        old = self.frozen(b)
        self.order = a
        self.step("report", plan=first.pk, day=day(), good=100, used=100, bad=0, hours=2, waste=0, operator="甲班")
        after = self.observe(b)
        self.assertEqual(old, self.frozen(b))
        self.assertFalse(after[0].get("machine_overlap"))
        self.assertEqual(after[1]["level"], 2)
        self.assertNotContains(after[2], "多单占用同一指定设备")
        self.assertTrue(before[0].get("machine_overlap"))
        self.assertEqual(before[1]["level"], 0)
