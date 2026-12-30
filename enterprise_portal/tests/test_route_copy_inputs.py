from types import SimpleNamespace
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_routes import capture


class RouteCopyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def target(self):
        self.prepare_reports(two_stages=True)
        self.step("labor", item="A", process="卷带", seconds=86, pieces=10, wage="11.23", factor=80, actual="0.09")
        response = self.client.post(self.step_url("plan"), dict(action="save_route", shape="线轴打卷", style="A",
                                    title="模拟路线", revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.template = self.order.steps.last()
        self.order = TradeOrder.objects.create(owner=self.owner, number="TARGET", currency="USD", customer="示例",
                                               due=workflow.day(10))
        self.step("design", item="B", name="新品", request="模拟", spec="新品", color="蓝", qty=150,
                  per_box=50, sample="样")
        self.labor = self.step_url("labor") + f"&route={self.template.pk}&operation="

    def test_route_capture_numeric_sequence_latest_measurement_and_only_selected_item(self):
        def plan(item, n, process):
            return SimpleNamespace(details=dict(item=item, sequence=str(n), process=process, station="工位" + str(n),
                                                machines=3, workers=2, rate=500, operator="不可带入", task_sample="柜"))
        def time(item, seconds):
            return SimpleNamespace(details=dict(item=item, process="卷带", seconds=seconds, pieces=20, factor=95,
                                                actual="100", wage="200"))
        snapshot = dict(plans={"1": plan("A",10,"包装"), "2": plan("B",1,"测试"), "3": plan("A",2,"卷带")},
                        groups={"labor": [time("A",7), time("A",10), time("B",77)]})
        rows = capture(snapshot, "A")
        self.assertEqual(rows, [
            dict(sequence="2", process="卷带", station="工位2", machines=3, workers=2, rate=500,
                 seconds=10, pieces=20, factor=95),
            dict(sequence="10", process="包装", station="工位10", machines=3, workers=2, rate=500)])
        self.assertEqual(snapshot["plans"]["3"].details["operator"], "不可带入")

    def test_route_target_edits_survive_invalid_post_and_save_only_on_confirmation(self):
        self.target()
        url = self.labor + "1"
        initial = self.client.get(url).context["form"].initial
        self.assertEqual(initial["item"], "B")
        self.assertEqual(initial["process"], "卷带")
        self.assertEqual(str(initial["seconds"]), "86")
        self.assertFalse({"station", "wage", "actual", "operator", "start", "task_sample"} & initial.keys())
        revision = self.order.revision
        values = dict(item="B", process="新工序", seconds=42, pieces=8, factor=90,
                      revision=revision, csrfmiddlewaretoken=self.csrf)
        error = self.client.post(url, values)
        self.assertEqual(error.status_code, 200)
        self.assertIn("wage", error.context["form"].errors)
        self.assertEqual(error.context["form"]["process"].value(), "新工序")
        self.assertEqual(str(error.context["form"]["seconds"].value()), "42")
        self.assertFalse(self.order.steps.filter(kind="labor").exists())
        saved = self.client.post(url, dict(values, wage="8.5"))
        self.assertEqual(saved.status_code, 302)
        row = self.order.steps.get(kind="labor")
        self.assertEqual((row.details["item"], row.details["process"], str(row.details["seconds"])),
                         ("B", "新工序", "42"))

    def test_route_and_local_copy_cannot_mix_different_operations_and_prices(self):
        self.target()
        local = self.step("labor", item="B", process="新工序", seconds=93, pieces=5, wage=17, factor=70, actual="0.29")
        original = self.client.get(self.step_url("labor") + f"&copy={local.pk}").context["form"].initial
        for index in (1, 2):
            with self.subTest(operation=index):
                page = self.client.get(self.labor + str(index) + f"&copy={local.pk}")
                self.assertEqual(page.context["form"].initial, original)
                self.assertContains(page, "未叠加")
                self.assertFalse(page.context.get("operation"))
        self.assertEqual(self.order.steps.filter(kind="labor").count(), 1)

    def test_route_operation_requires_visible_owner_template_and_valid_stage(self):
        self.target()
        for index in ("0", "3", "-1", "1.5", "１"):
            self.assertEqual(self.client.get(self.labor + index).status_code, 404)
        other, _ = self.verified_client(self.other_owner)
        foreign = TradeOrder.objects.create(owner=self.other_owner, number="Other", customer="模拟",
                                            currency="CNY", due=workflow.day(3))
        url = self.ops + f"?order={foreign.pk}&tab=labor&route={self.template.pk}&operation=1"
        self.assertEqual(other.get(url).status_code, 404)
        page = self.client.get(self.step_url("plan") + f"&route={self.template.pk}&operation=2")
        initial = page.context["form"].initial
        self.assertEqual((initial["item"], initial["process"], str(initial["sequence"])), ("B", "贴标", "2"))
        self.assertFalse({"operator", "start", "note", "task_sample", "seconds", "pieces", "factor"} & initial.keys())
