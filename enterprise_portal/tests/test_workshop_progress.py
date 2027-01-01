"""Today's production card, through the actual owner and assigned routes."""
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal.models import TradeContact, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow

day = workflow.day


class WorkshopProgressTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.today = self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def stage(self, **changes):
        data = dict(item="A", station="二号台", operator="乙班", start=day(), machines=1, workers=1,
                    rate=70, day_target=30, process="贴标", sequence=2, note="现场安全提醒")
        return self.step("plan", **dict(data, **changes))

    def report(self, stage, good, *, shift="甲", bad=0, offset=0, reject=""):
        self.step("report", reject, plan=stage.pk, day=day(offset), operator=shift, hours=2, good=good, bad=bad,
                  waste=0, used=good, note="PRIVATE-REPORT")

    def row(self, page, stage):
        self.assertEqual(page.status_code, 200)
        card = page.content.decode().split("今日车间任务</h2>", 1)[1].split("</section>", 1)[0]
        d = stage.details
        label = f'<td>{d["item"]} · {d["sequence"]} {d["process"]}'
        self.assertEqual(card.count(label), 1)
        return card.split(label)[1].split("</tr>")[0]

    def test_daily_gap_is_not_available_work_and_counts_only_accepted_good_units(self):
        first, = self.prepare_reports(issued=60)
        second = self.stage()
        self.report(first, 20, offset=-1)
        self.report(first, 19)
        self.report(second, 9, offset=-1)
        self.report(second, 4, bad=6)
        self.report(second, 0, bad=7, shift="乙")
        self.report(second, 27, shift="乙", reject="超过前一道工序已完成数量")
        self.report(second, 6, offset=1, reject="实际发生日期不能晚于今天")
        self.report(second, 6, shift="乙")
        for tab in ("plan", "report"):
            page = self.client.get(self.step_url(tab))
            front, back = self.row(page, first), self.row(page, second)
            self.assertIn("19 / 80", front)
            self.assertIn("按日初剩余量", front)
            self.assertIn("还差 61 件", front)
            self.assertIn("21 件<small>请核对领料", front)
            self.assertIn("10 / 30", back)
            self.assertIn("还差 20 件", back)
            self.assertNotIn("加班", back)
        self.report(second, 20)
        self.assertIn("正好达标", self.row(self.client.get(self.step_url("report")), second))
        self.report(first, 5)
        self.report(second, 5)
        self.assertIn("超出目标 5 件", self.row(self.client.get(self.step_url("report")), second))

    def test_no_target_on_rest_or_before_start_even_with_output_and_missing_target_uses_capacity(self):
        first, = self.prepare_reports()
        closed = self.stage(rest_days=day().isoformat())
        later = self.stage(sequence=3, station="三号台", start=day(1))
        self.report(first, 100)
        self.report(closed, 100)
        page = self.client.get(self.step_url("report"))
        self.assertIn("100 / 100", self.row(page, first))
        for plan, actual in ((closed, 100), (later, 0)):
            row = self.row(page, plan)
            self.assertIn(f"已报合格 {actual} 件", row)
            self.assertIn("今日无目标", row)
            self.assertNotIn("达标", row)
            self.assertNotIn("超出目标", row)
        self.assertIn("按工位日产量", self.row(page, first))
        self.today.return_value = day(1)
        self.assertIn("今日无目标", self.row(self.client.get(self.step_url("report")), first))

    def test_zero_legacy_target_is_neither_a_quota_nor_an_achievement(self):
        first, = self.prepare_reports()
        for seq, value in enumerate((0, "0"), 2):
            legacy = TradeStep.objects.create(
                order=self.order, actor=self.owner, kind="plan",
                details=dict(first.details, day_target=value, sequence=seq, station=f"工位{seq}"),
            )
            page = self.client.get(self.step_url("report"))
            row = self.row(page, legacy)
            self.assertIn("今日无目标", row)
            self.assertNotIn("今日目标已完成", row)
            self.assertEqual(page.context["plans"][str(legacy.pk)].next_count, 0)

    def test_next_operation_matches_item_and_sequence_not_insertion_order(self):
        first, = self.prepare_reports()
        third = self.stage(sequence=5, station="五号台", process="封箱")
        second = self.stage()
        for kind in ("design", "plan"):
            original = self.order.steps.filter(kind=kind).first()
            TradeStep.objects.create(order=self.order, actor=self.owner, kind=kind,
                                     details=dict(original.details, item="B"))
        page = self.client.get(self.step_url("plan"))
        self.assertContains(page, "enterprise_portal/trade-section-links.js", count=1)
        for current, dest in ((first, second), (second, third)):
            self.assertIn(f'href="#operation-{dest.pk}"', self.row(page, current))
            self.assertContains(page, f'id="operation-{dest.pk}"', count=1)
        self.assertNotIn('href="#operation-', self.row(page, third))
        self.assertEqual(page.content.decode().count('href="#operation-'), 2)

    def test_assigned_reopen_is_read_only_and_rechecks_access(self):
        first, = self.prepare_reports()
        second = self.stage()
        self.report(first, 12)
        TradeContact.objects.create(owner=self.owner, kind="staff", label="PRIVATE-CONTACT", status="在岗",
                                    specialty="贴标", source="PRIVATE-SOURCE", notes="PRIVATE-NOTES")
        worker = get_user_model().objects.create_user(username="daily-progress")
        self.step("assign", member=worker.username, duty="report", method="分配")
        staff = workflow.fixtures.EmailVerifiedClient()
        staff.force_login(worker)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        with CaptureQueriesContext(connection) as queries:
            for _ in range(2):
                page = staff.get(url)
                row = self.row(page, second)
                self.assertIn("还差 30 件", row)
                self.assertIn("12 件<small>等待上道工序", row)
                self.assertIn(f'href="#operation-{second.pk}"', self.row(page, first))
                self.assertContains(page, "现场安全提醒")
                for private in ("PRIVATE-CONTACT", "PRIVATE-SOURCE", "PRIVATE-NOTES", "PRIVATE-REPORT",
                                "模拟工厂", "参考总价", "支援人选", "本单工钱"):
                    self.assertNotContains(page, private)
        writes = [q["sql"] for q in queries if q["sql"].lstrip().startswith(("INSERT", "UPDATE", "DELETE"))]
        self.assertFalse([q for q in writes if "enterprise_portal_trade" in q])
        self.assertEqual(staff.get(url.replace("tab=report", "tab=plan")).status_code, 403)
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(self.step_url("report")), "还差 30 件", status_code=404)
        self.step("assign", member=worker.username, duty="report", method="撤回")
        self.assertNotContains(staff.get(url), "还差 30 件", status_code=403)

    def test_no_plans_do_not_create_an_operation(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Empty", customer="模拟",
                                               currency="CNY", due=day(10))
        page = self.client.get(self.step_url("report"))
        self.assertNotContains(page, "今日车间任务")
        self.assertNotContains(page, 'href="#operation-')
