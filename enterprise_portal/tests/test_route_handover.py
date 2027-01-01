"""Route previews must describe the posted plan and the immutable reported operations."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_machine_eligibility as equipment
from . import test_trade_handoff as flow


class RouteHandoverTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    create = equipment.MachineEligibilityTests.create
    schedule = equipment.MachineEligibilityTests.schedule

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.cards = self.ops + "?report=equipment"
        self.card = dict(code="QA-BOW", name="PRIVATE-machine", station="机", keeper="模拟",
                         interval=30, next_service=flow.day(5), csrfmiddlewaretoken=self.csrf)
        self.job = dict(item="A", process="机器结", station="机", operator="甲班", start=flow.day(),
                        machines=1, workers=1, rate=100, sequence=1, task_sample="样柜 3")
        self.machine = self.create(supported_processes="机器结", excluded_processes="手结蝴蝶结")

    def prepare(self, number):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="PRIVATE-buyer",
                                               currency="CNY", due=flow.day(10))
        self.step("design", item="A", name="蝴蝶结", request="模拟", spec="样", color="红",
                  qty=100, per_box=10, sample="样")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟",
                  name="带", purchase="P", tax="含税", arrival=flow.day(), sequence=1,
                  checks="对样", unit="码", unit_price=2, usage=1)
        return self.order

    def approve(self):
        self.step("review", decision="核对通过", sample="样", note="核对通过")

    def report(self, plan, quantity, used):
        self.step("report", plan=plan.pk, operator="甲班", day=flow.day(), hours=2,
                  good=quantity, bad=0, used=used, waste=0)

    def confirmed(self):
        order = self.prepare("Confirmed")
        self.approve()
        for movement in ("到货验收", "生产领料"):
            self.step("stock", movement=movement, material="M", day=flow.day(), amount=100, bad=0,
                      location="仓", note="模拟")
        first = self.schedule(self.machine)
        self.assertEqual(first.details["machine_snapshot"]["fit"], "supported")
        second = self.step("plan", **dict(self.job, sequence=2, station="整形台", process="整形"))
        third = self.step("plan", **dict(self.job, sequence=3, station="包装台", process="装袋贴标"))
        self.step("labor", item="A", process="机器结", seconds=36, pieces=1, wage=12, factor=80, actual="0.2")
        saved = self.client.post(self.step_url("plan"), dict(action="save_route", style="A",
            shape="蝴蝶结 · 机器结", title="小花", revision=order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(saved.status_code, 302)
        order.refresh_from_db()
        self.route = order.steps.get(kind="route_template")
        rows = self.route.details["operations"]
        self.assertEqual([r["process"] for r in rows], ["机器结", "整形", "装袋贴标"])
        self.assertEqual(str(rows[0]["seconds"]), "36")
        self.assertFalse({"operator", "machine_snapshot", "task_sample", "wage"} & rows[0].keys())
        self.member = get_user_model().objects.create_user("route-worker")
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.worker = EmailVerifiedClient(enforce_csrf_checks=True)
        self.worker.force_login(self.member)
        self.tasks = reverse("enterprise-trade-tasks") + f"?order={order.pk}&tab="
        self.report(first, 28, 28)
        self.original = list(order.steps.filter(kind__in=("plan", "labor", "route_template")).values_list("pk", "details"))
        return order, first, second, third

    def check_progress(self, order, counts):
        self.assertEqual(list(order.steps.filter(kind__in=("plan", "labor", "route_template"))
                              .values_list("pk", "details")), self.original)
        member = self.worker.get(self.tasks + "report&route=hand&operation=1")
        owner = self.client.get(self.ops + f"?order={order.pk}&tab=report")
        self.assertNotContains(member, "PRIVATE-")
        self.assertNotContains(member, "QA-BOW")
        self.assertNotContains(member, "手结蝴蝶结")
        self.assertContains(owner, "排期时指定 QA-BOW · PRIVATE-machine · 已登记支持")
        for page in (member, owner):
            self.assertEqual(page.context["order"].pk, order.pk)
            plans = list(page.context["plans"].values())
            self.assertEqual([p.details["process"] for p in plans], ["机器结", "整形", "装袋贴标"])
            self.assertEqual([(p.done, p.left, p.next_count) for p in plans], counts)
            for p in plans:
                self.assertContains(page, f"{p.done} / {p.left}")
            self.assertContains(page, "样柜 3")
        return member

    def test_route_change_on_pending_order_preserves_partial_then_completed_work(self):
        active, first, second, third = self.confirmed()
        before = active.revision
        self.prepare("Pending")
        url = self.step_url("plan")
        template = self.client.get(url + f"&route={self.route.pk}&operation=1")
        self.assertContains(template, "36 秒 / 1 件")
        self.assertEqual(template.context["form"].initial["process"], "机器结")
        self.assertFalse(template.context["form"]["machine"].value())
        self.step("plan", "请先完成指令核对", **self.job)
        self.approve()
        revision = self.order.revision
        for key, operation in (("bow", "机器结"), ("pail", "制桶"), ("hand", "手结蝴蝶结")):
            page = self.client.get(url + f"&route={key}&operation=1")
            self.assertEqual(page.context["form"].initial["process"], operation)
            self.assertNotIn("operator", page.context["form"].initial)
            self.assertFalse(page.context["form"]["machine"].value())
            self.assertContains(page, "保存后才生效")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertFalse(self.order.steps.filter(kind="plan").exists())
        self.assertFalse(self.order.assignments.exists())
        manual = dict(self.job, process="手结蝴蝶结", station="手工台", operator="乙班")
        result = self.client.post(url + "&route=hand&operation=1", dict(manual, revision=revision,
                                                                    csrfmiddlewaretoken=self.csrf))
        self.assertEqual(result.status_code, 302)
        hand = self.order.steps.get(kind="plan")
        self.assertEqual(hand.details["process"], "手结蝴蝶结")
        self.assertNotIn("machine_snapshot", hand.details)
        self.assertFalse(self.order.assignments.exists())
        self.assertEqual(self.worker.get(self.tasks + "plan").status_code, 403)
        self.assertEqual(self.worker.get(self.tasks.replace(str(active.pk), str(self.order.pk)) + "report").status_code, 404)
        self.order = active
        active.refresh_from_db()
        self.assertEqual(active.revision, before)
        self.check_progress(active, [(28, 72, 72), (0, 100, 28), (0, 100, 0)])
        self.report(first, 72, 72)
        self.report(second, 100, 0)
        self.report(third, 100, 0)
        completed = active.revision
        self.client.get(self.step_url("plan") + "&route=pail&operation=3")
        self.check_progress(active, [(100, 0, 0)] * 3)
        active.refresh_from_db()
        self.assertEqual(active.revision, completed)

    def test_locked_plan_preview_does_not_promise_a_route_change(self):
        active, *_ = self.confirmed()
        url = self.step_url("plan") + "&route=hand&operation=1"
        draft = self.client.get(url)
        self.assertEqual(draft.context["form"].initial["process"], "手结蝴蝶结")
        revision = active.revision
        refused = self.client.post(url, dict(self.job, sequence=4, process="手结蝴蝶结", station="手工台",
                                             revision=revision, csrfmiddlewaretoken=self.csrf))
        self.assertContains(refused, "已有日报，工序顺序已锁定")
        active.refresh_from_db()
        self.assertEqual(active.revision, revision)
        self.check_progress(active, [(28, 72, 72), (0, 100, 28), (0, 100, 0)])
        for page in (draft, refused):
            self.assertNotContains(page, "保存后才生效")
            self.assertContains(page, "路线仅供查看，不会替换已排工序。")

    def test_edited_plan_rejection_names_no_stale_prefill(self):
        self.prepare("Edit")
        self.approve()
        url = self.step_url("plan") + "&route=bow&operation=1"
        self.assertEqual(self.client.get(url).context["form"].initial["process"], "机器结")
        changed = dict(self.job, process="手结蝴蝶结", machine=f"{self.machine.pk}.{self.machine.revision}",
                       revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        denied = self.client.post(url, changed)
        self.assertContains(denied, "已登记不支持工序「手结蝴蝶结」")
        self.assertEqual(denied.context["form"]["process"].value(), "手结蝴蝶结")
        self.assertFalse(self.order.steps.filter(kind="plan").exists())
        valid = self.create(code="QA-PACK", supported_processes="装桶")
        self.assertEqual(self.schedule(valid, process="装桶").details["machine_snapshot"]["fit"], "supported")
        self.assertNotContains(denied, "已带入「机器结」")
        self.assertContains(denied, "本次排期未保存，请核对表中的工序和设备。")

    def test_unknown_fit_and_changed_machine_do_not_rewrite_original(self):
        active, first, *_ = self.confirmed()
        original = first.details["machine_snapshot"]
        target = self.cards + f"&machine={self.machine.pk}"
        change = dict(self.card, action="edit", revision=self.machine.revision,
                      supported_processes="", excluded_processes="机器结")
        self.assertEqual(self.client.post(target, change).status_code, 302)
        self.prepare("Later")
        self.approve()
        self.schedule(self.machine, "设备记录已更新或不可用")
        self.machine.refresh_from_db()
        self.schedule(self.machine, "已登记不支持工序")
        self.schedule(self.machine, "请核对工位或设备组", station="异地")
        row = self.schedule(self.machine, process="制桶")
        self.assertEqual(row.details["machine_snapshot"]["fit"], "unknown")
        self.assertContains(self.client.get(self.step_url("plan")), "适用性待核对")
        first.refresh_from_db()
        self.assertEqual(first.details["machine_snapshot"], original)
        self.check_progress(active, [(28, 72, 72), (0, 100, 28), (0, 100, 0)])
