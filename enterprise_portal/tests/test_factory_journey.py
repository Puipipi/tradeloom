"""One synthetic order through the actual shop-floor, office and scoped read views."""
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_readiness import production_queue
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from .test_report_retry_review import ReportEditor, ReportSetup


class FactoryJourneyTests(ReportSetup):
    def setUp(self):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()

    def prepare_reports(self):
        flow.TradeHandoffTests.pricing_case(self)
        today = flow.day()
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟", name="带",
                  purchase="P", tax="含税", arrival=today, sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        stock = dict(material="M", movement="到货验收", day=flow.day(-1), amount=102, bad=0, location="仓", note="模拟")
        lot = dict(stock, lot="X12", lot_units=21, draw_pct=10, drawn=3, failed=1, allowed_bad=0, inspection_rule="对样")
        self.step("stock", **lot)
        self.assertEqual(state(self.order)["materials"]["M"].available, 0)
        issue = dict(stock, movement="生产领料", day=today)
        self.step("stock", "超过可用数量", **issue)
        passed = self.step("stock", **dict(lot, failed=0, day=today))
        self.assertEqual(passed.details["inspection"], "复检通过")
        self.assertEqual(state(self.order)["materials"]["M"].available, 102)
        self.step("stock", **issue)
        self.assertEqual(state(self.order)["materials"]["M"].available, 0)
        self.first, self.second = [
            self.step("plan", item="A", process=stage, station="机", operator="班", start=today, task_sample="样品柜 2",
                      machines=1, workers=1, rate=100, sequence=seq) for seq, stage in enumerate(("卷带", "贴标"), 1)]
        return (self.first,)

    def saved(self, data):
        receipt = self.worker.post(self.url, data)
        self.assertEqual(receipt.status_code, 302, receipt.context and
                         (receipt.context.get("warning"), receipt.context["form"].errors))
        identity = parse_qs(urlsplit(receipt.url).query)
        self.assertEqual(identity["order"], [str(self.order.pk)])
        self.assertEqual(identity["tab"], ["report"])
        self.order.refresh_from_db()
        return self.order.steps.filter(kind="report").latest("pk")

    def test_withdrawn_line_requires_manual_rewrite(self):
        first = "今天，A款，卷带，甲班，3人时，合格17件，不良0件，投入17码，报废0码"
        second = first.replace("甲班", "乙班").replace("17", "11")
        token = self.entry(self.worker, self.url)["csrfmiddlewaretoken"]

        def preview(note, **choice):
            data = dict(action="read_report", entry_text="\r\n".join((first, second, note)),
                        revision=self.start, csrfmiddlewaretoken=token)
            page = self.worker.post(self.url, {**data, **(choice or {"entry_mode": "lines"})})
            self.assertContains(page, "尚未保存")
            self.expect_reports()
            return page

        def available(page):
            return [r["number"] for r in page.context["entry_rows"] if not r["notes"]]

        for note in ("第1条取消加班", "不要撤回第1条", "第1条重复报工吗？"):
            self.assertEqual(available(preview(note)), [1, 2])
        for note in ("撤回第1条", "第１行已撤销", "第一条重复报工", "第一条取消", "请撤销第一行。", "第1条重复录入"):
            page = preview(note)
            self.assertEqual(available(page), [2], note)
            self.assertContains(page, first)
            self.assertNotContains(page, "预填第 1 行")
            stale = preview(note, entry_line="1:" + first)
            self.assertContains(stale, "该行尚不能带入")
            self.assertFalse(any(stale.context["form"].initial.values()))
        self.assertEqual(available(preview("上一条重复报工")), [1])
        page = preview("撤回第1条", entry_line="2:" + second)
        self.assertEqual(page.context["form"].initial["good"], "11")
        first = first.replace("17", "13")
        selected = preview("", entry_line="1:" + first)
        data = ReportEditor(selected).values
        self.assertEqual(data["good"], "13")
        self.saved(data)
        self.assertContains(self.worker.post(self.url, data), "本单已更新")
        self.expect_reports(13)

    def test_two_stages_scrap_reinspection_and_office_readback(self):
        draft = dict(self.entry(self.worker, self.url), bad=2, used=21, waste=2)
        original = self.saved(draft)
        self.assertContains(self.worker.post(self.url, draft), "本单已更新")
        self.expect_reports(17)
        attempt = dict(self.entry(self.worker, self.url, 18), plan=self.second.pk, used=0)
        self.assertContains(self.worker.post(self.url, attempt), "超过前一道工序")
        self.expect_reports(17)
        self.saved(dict(self.entry(self.worker, self.url, 2), used=0, note="返工复检合格，仅新增两件"))
        original.refresh_from_db()
        self.assertEqual([int(original.details[k]) for k in ("good", "bad", "used", "waste")], [17, 2, 21, 2])
        self.saved(dict(self.entry(self.worker, self.url, 19), plan=self.second.pk, used=0))
        self.expect_reports(17, 2, 19)
        for client, url in ((self.worker, self.url), (self.client, self.owner_url), (self.client, self.step_url("plan"))):
            page = client.get(url)
            self.assertEqual(page.context["order"].pk, self.order.pk)
            for plan in (self.first, self.second):
                job = page.context["plans"][str(plan.pk)]
                self.assertEqual((job.done, job.left), (19, 81))
        self.saved(self.entry(self.worker, self.url, 81))
        self.saved(dict(self.entry(self.worker, self.url, 81), plan=self.second.pk, used=0))
        self.expect_reports(17, 2, 19, 81, 81)
        check = dict(item="A", day=flow.day(), checked=10, defects=0, decision="复检通过", note="模拟")
        self.step("quality", "没有待返工记录", **check)
        hold = self.step("quality", **dict(check, defects=1, decision="待返工"))
        passed = self.step("quality", **check)
        self.assertEqual(passed.details["rework_from"], hold.pk)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 5)
        plans = self.client.get(self.owner_url).context["plans"]
        self.assertEqual([(p.done, p.left) for p in plans.values()], [(100, 0), (100, 0)])

    def test_revoke_report_keep_stock_and_return(self):
        self.step("assign", member=self.member.username, duty="stock", method="分配")
        draft = self.entry(self.worker, self.url)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertContains(self.worker.get(self.url), "查看我的待办", status_code=403)
        denied = self.worker.post(self.url, draft)
        self.assertContains(denied, "本次没有提交任何内容", status_code=403)
        self.assertNotContains(denied, self.order.number, status_code=403)
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        stock = self.url.replace("tab=report", "tab=stock")
        data = dict(movement="余料退库", day=flow.day(), material="M", amount=1, bad=0,
                    location="仓", note="模拟", revision=self.order.revision, csrfmiddlewaretoken=draft["csrfmiddlewaretoken"])
        self.assertEqual(self.worker.post(stock, data).status_code, 302)
        self.assertContains(self.worker.post(stock, data), "本单已更新")
        self.assertEqual(state(self.order)["materials"]["M"].available, 1)
        self.order.refresh_from_db()
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.assertContains(self.worker.post(self.url, draft), "本单已更新")
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        self.saved(self.entry(self.worker, self.url, 9))
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)

    def test_assistant_order_summary_is_scoped_and_read_only(self):
        self.saved(self.entry(self.worker, self.url))
        path = reverse("enterprise-assistant-records")
        query = dict(kind="order", key=self.order.number)
        header = "HTTP_X_TRADELOOM_REVISION"
        owner = {header: ui_policy_snapshot(self.owner)["ui_revision"]}
        response = self.client.get(path, query, **owner)
        self.assertEqual(response.status_code, 200)
        order, = response.json()["orders"]
        self.assertEqual(order["progress"], dict(styles=1, materials=1, instructions_checked=True, scheduled_steps=2,
                                                 packed_styles=0, ready_to_ship=False))
        self.assertEqual(self.worker.get(path, query, **{header: ui_policy_snapshot(self.member)["ui_revision"]}).status_code, 403)
        self.assertEqual(self.client.get(path, query, **{header: "stale"}).status_code, 403)
        self.assertEqual(self.client.get(path, dict(query, key=[self.order.number, "B"]), **owner).status_code, 400)
        self.assertEqual(self.client.post(path, dict(query, csrfmiddlewaretoken=self.csrf), **owner).status_code, 405)
        other, _ = self.verified_client(self.other_owner)
        empty = other.get(path, query, **{header: ui_policy_snapshot(self.other_owner)["ui_revision"]})
        self.assertEqual(empty.json()["total"], 0)
        self.expect_reports(17)


class FactoryStockTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def prepare(self, styles):
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Stock", customer="模拟",
                                               currency="CNY", due=flow.day(8))
        for item in styles:
            self.step("design", item=item, name="带", request="模拟", spec="卷带", color="红", qty=100,
                      per_box=50, sample="样")
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=flow.day(10), terms="模拟")
        for seq, item in enumerate(styles, 1):
            self.step("material", item=item, material="M" + item, category="标准件", spare=0, vendor="模拟",
                      name="纸管", purchase="P", tax="含税", arrival=flow.day(), sequence=seq, checks="对样",
                      unit="个", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.delivery = dict(movement="到货验收", day=flow.day(), amount=100, bad=0, location="仓甲", note="模拟")

    def test_five_styles_missing_tubes_clear_only_after_receipt(self):
        self.prepare("ABCDE")
        for item in "ABCD":
            self.step("stock", material="M" + item, **self.delivery)
        queue = self.ops + "?report=readiness"
        row, = production_queue(self.owner, flow.day())["rows"]
        self.assertEqual((row["pk"], set(row["ready"]), row["urgent"]), (self.order.pk, set("ABCD"), True))
        self.assertContains(self.client.get(queue), "部分齐套，整单仍缺料")
        self.assertIn("E · ME 纸管 缺 100 个", row["missing"][0])
        self.step("stock", material="MA", **dict(self.delivery, movement="生产领料"))
        self.step("plan", item="A", process="卷带", station="机", operator="班", start=flow.day(),
                  machines=1, workers=1, rate=100, sequence=1)
        self.step("stock", material="ME", **self.delivery)
        row, = production_queue(self.owner, flow.day())["rows"]
        self.assertEqual(set(row["ready"]), set("ABCDE"))
        self.assertEqual((row["urgent"], row["missing"]), (False, []))
        self.assertContains(self.client.get(queue), "已齐套，待排工序")

    def test_partial_stock_returns_cannot_reuse_consumption(self):
        self.prepare("A")
        stock = dict(self.delivery, material="MA")
        self.step("stock", **dict(stock, amount=120))
        self.step("stock", **dict(stock, amount=110, movement="生产领料"))
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=flow.day(),
                         machines=1, workers=1, rate=100, sequence=1)
        self.step("report", plan=plan.pk, day=flow.day(), operator="班", hours=3, good=100, bad=0, used=102, waste=2)
        back = dict(stock, movement="余料退库", location="仓乙")
        for amount, reason in ((9, "最多可退 8"), (3, ""), (6, "最多可退 5"), (5, ""), (1, "最多可退 0")):
            self.step("stock", reason, **dict(back, amount=amount))
        material = state(self.order)["materials"]["MA"]
        self.assertEqual((material.available, material.issued), (18, 102))
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
