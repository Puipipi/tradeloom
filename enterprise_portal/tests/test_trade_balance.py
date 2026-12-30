from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import MachineOutage, TradeOrder, WorkshopMachine
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_support as support

day = support.day


class BalanceTests(EmailVerifiedTestCase):
    base = support.SupportTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    person = base.person

    def line(self, name, is_target):
        self.order = TradeOrder.objects.create(owner=self.owner, number=name, customer="模拟",
                                               currency="CNY", due=day(10 if is_target else 0))
        self.step("design", item="A", name="带", request="模拟", spec="卷带", color="蓝", qty=100,
                  per_box=10, sample="样")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟", name="线",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="米", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="模拟")
        for move in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=move, day=day(), amount=100, bad=0, location="仓", note="模拟")
        job = dict(item="A", operator=name, start=day(), machines=1, workers=3, rate=100)
        first = self.step("plan", **job, process="卷带", station=name, sequence=1)
        if is_target:
            self.b = self.step("plan", **dict(job, rate=20, workers=1), process="包装", station="包装台",
                               sequence=2, machine=f"{self.machine.pk}.{self.machine.revision}")
            self.c = self.step("plan", **job, process="入箱", station="箱", sequence=3)
        else:
            self.a = first
        qty = 100 if is_target else 20
        self.step("report", plan=first.pk, day=day(), operator=name, hours=1, good=qty, bad=0, used=qty, waste=0)
        if is_target:
            self.record(10)
        return self.order

    def record(self, qty):
        self.step("report", plan=self.b.pk, day=day(), operator="包装", hours=1, good=qty, bad=0, used=0, waste=0)

    def setUp(self):
        super().setUp()
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.machine = WorkshopMachine.objects.create(owner=self.owner, code="UNIT", name="模拟", keeper="甲",
            interval=1, station="包装台", next_service=day(10))
        self.origin = self.line("A", False)
        self.line("B", True)
        self.path = self.step_url("report") + "&balance=1"
        page = self.client.get(self.path)
        self.assertContains(page, "积压约 5 个生产日")
        self.fields = dict(action="balance_preview", revision=self.order.revision, snapshot=page.context["snapshot"],
                           people=1, max_workers=2, source_rate=70, target_rate=60, checked="on",
                           origin=self.a.pk, target=self.b.pk, csrfmiddlewaretoken=self.csrf)

    def test_transfer_creates_source_delay_and_moves_queue_downstream(self):
        before = list(TradeOrder.objects.values_list("pk", "revision"))
        result = self.client.post(self.path, self.fields)
        self.assertContains(result, "新增交期风险")
        self.assertContains(result, "积压增加")
        trial = result.context["trial"]
        self.assertEqual((trial["origin_workers"], trial["target_workers"]), (2, 2))
        self.assertEqual((trial["lost"], trial["gain"]), (30, 40))
        self.assertEqual((trial["origin"]["output"], trial["origin"]["remaining"],
                          trial["origin"]["finish"]), (50, 30, day(1)))
        self.assertEqual((trial["target"]["output"], trial["target"]["waiting"]), (50, 40))
        tail, = [r for r in trial["changes"] if r["row"]["plan"].pk == self.c.pk]
        self.assertEqual((tail["before"]["waiting"], tail["after"]["waiting"]), (10, 50))
        self.assertEqual(before, list(TradeOrder.objects.values_list("pk", "revision")))
        self.assertFalse(self.order.assignments.exists())

    def test_unsafe_malformed_and_stale_inputs(self):
        dual = self.client.post(self.path, dict(self.fields, people=3, max_workers=2))
        self.assertEqual(set(dual.context["form"].errors), {"people", "max_workers"})
        self.assertIsNone(dual.context["trial"])
        for values in (dict(people=3, max_workers=5), dict(max_workers=1), dict(people=[1,2]),
                       dict(source_rate=19), dict(target_rate=20), dict(checked="off"), dict(snapshot="stale"),
                       dict(revision=0), dict(target=self.a.pk), dict(people=0)):
            with self.subTest(values=values):
                self.assertIsNone(self.client.post(self.path, self.fields | values).context["trial"])
        self.origin.revision += 1
        self.origin.save(update_fields=["revision"])
        self.assertContains(self.client.post(self.path, self.fields), "重新核对后再试算")

    def test_moved_machine_blocks_candidates_and_trial(self):
        self.person("机动")
        def choices():
            page = self.client.get(self.step_url("plan"))
            ((plan, candidates),) = page.context["support_windows"]
            self.assertEqual(plan.pk, self.b.pk)
            return dict(candidates)
        self.assertIn("机动", choices())
        self.machine.station = "新台"
        self.machine.save(update_fields=["station"])
        MachineOutage.objects.create(machine=self.machine, code="UNIT", station="新台",
                                     started=timezone.now(), reason="模拟")
        self.assertNotIn("机动", choices())
        self.assertIsNone(self.client.post(self.path, self.fields).context["trial"])
        updated = self.client.get(self.path)
        self.assertContains(updated, "设备或工位停机")
        self.assertIsNone(self.client.post(self.path, dict(self.fields, snapshot=updated.context["snapshot"])).context["trial"])

    def test_scope_and_refresh_on_new_report(self):
        office, _ = self.verified_client()
        old = office.get(self.path)
        self.record(80)
        page = office.get(self.path, HTTP_X_BALANCE_SCOPE=old.context["scope"])
        self.assertNotEqual(old.context["snapshot"], page.context["snapshot"])
        self.assertEqual(page.context["monitor"][1]["plan"].waiting, 10)
        self.assertIsNone(self.client.post(self.path, self.fields).context["trial"])
        self.assertEqual(office.get(self.path, HTTP_X_BALANCE_SCOPE="other").status_code, 403)
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(self.path).status_code, 404)
        member = get_user_model().objects.create_user(username="balance-report")
        self.step("assign", member=member.username, duty="report", method="分配")
        worker = EmailVerifiedClient()
        worker.force_login(member)
        path = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.assertNotContains(worker.get(path), "调人试算")
        self.assertEqual(worker.get(path+"&balance=1").status_code, 403)
