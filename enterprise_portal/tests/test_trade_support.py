"""Rendered bottleneck checks against synthetic orders and roster entries."""
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import MachineOutage, TradeContact, TradeOrder, TradeStep, WorkshopMachine
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as workflow

day = workflow.day


class SupportTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    prepare_reports = workflow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def backlog(self, good=100, **settings):
        first, = self.prepare_reports()
        fields = dict(item="A", process="包装", station="装箱台", operator="负责乙", start=day(),
                      machines=1, workers=1, rate=20, sequence=2)
        self.job = self.step("plan", **dict(fields, **settings))
        self.step("report", plan=first.pk, day=day(), operator="登记甲", hours=3, bad=0, waste=0,
                  used=good, good=good)

    def person(self, name, **changes):
        fields = dict(label=name, specialty="卷带、包装", status="在岗", employment="临时",
                      first_day=day(), last_day=day(10), source="PRIVATE-SOURCE", notes="PRIVATE-NOTES",
                      csrfmiddlewaretoken=self.csrf)
        response = self.client.post(self.ops + "?directory=staff", dict(fields, **changes))
        self.assertEqual(response.status_code, 302)

    def test_owner_can_review_a_skill_and_date_match_with_the_queue_without_assigning(self):
        self.backlog()
        self.person("机动丙", first_day=day(1), last_day=day(3))
        before = self.order.steps.count(), self.order.revision
        for tab in ("plan", "report"):
            page = self.client.get(self.step_url(tab))
            self.assertContains(page, "约需 5 个生产日")
            self.assertTrue("支援人选与排期空档" in page.content.decode(),
                            "Five-day backlog rendered, but no review of skills against workdays")
            self.assertContains(page, "机动丙")
            self.assertContains(page, "2028-02-29 至 2028-03-02")
            self.assertNotContains(page, "PRIVATE-")
            self.assertContains(page, "需班组长核实")
        self.order.refresh_from_db()
        self.assertEqual(before, (self.order.steps.count(), self.order.revision))
        self.assertFalse(self.order.assignments.exists())

    def candidates(self):
        page = self.client.get(self.step_url("plan"))
        self.assertEqual(page.status_code, 200)
        ((job, people),) = page.context["support_windows"]
        self.assertEqual(job.pk, self.job.pk)
        return dict(people)

    def booking(self, name, start, owner=None, **changes):
        owner = owner or self.owner
        other = TradeOrder.objects.create(owner=owner, number=f"Schedule-{TradeOrder.objects.count()}",
                                          customer="模拟", currency="CNY", due=day(20))
        design = self.order.steps.get(kind="design").details
        TradeStep.objects.create(order=other, actor=owner, kind="design", details=design)
        fields = dict(self.job.details, sequence=1, process="整理", station="整理台", operator=name,
                      start=start.isoformat(), rate=100, rest_days="", extra_days="", week="")
        TradeStep.objects.create(order=other, actor=owner, kind="plan", details=dict(fields, **changes))

    def test_unknown_dates_status_group_partial_skill_and_ambiguous_names_do_not_qualify(self):
        self.backlog()
        for label, change in [
            ("候选人员", {"status": "候选"}), ("等待到岗", {"status": "待到岗"}),
            ("休假人员", {"status": "休假"}), ("已离岗人员", {"status": "已离岗"}),
            ("整班", {"employment": "班组"}), ("未注明", {"employment": ""}),
            ("缺首日", {"first_day": ""}), ("缺末日", {"last_day": "", "employment": "长期"}),
            ("届满", {"first_day": day(-2), "last_day": day(-1)}), ("过晚", {"first_day": day(5)}),
            ("相似", {"specialty": "包装设计"}), ("否定", {"specialty": "不会包装"}),
            ("Same", {}), ("same", {"status": "已离岗"}), ("负责乙", {}),
        ]:
            self.person(label, **change)
        self.assertEqual(self.candidates(), {})
        self.assertContains(self.client.get(self.step_url("report")), "暂无可核对的支援人选")
        self.person("合格", specialty="裁切；包装，复核", employment="暑期")
        self.assertEqual(self.candidates(), {"合格": [(day(), day(4))]})

    def test_named_work_and_station_overlap_split_intervals_and_ignore_other_owners(self):
        self.backlog()
        self.person("Ada")
        self.booking("甲、ada", day(2))
        self.booking("乙", day(3), station="装箱台")
        self.booking("Ada", day(1), owner=self.other_owner)
        self.booking("丙", day(4), owner=self.other_owner, station="装箱台")
        self.assertEqual(self.candidates(), {"Ada": [(day(), day(1)), (day(4), day(4))]})
        page = self.client.get(self.step_url("plan"))
        self.assertContains(page, "排期重叠")
        self.assertContains(page, "2028-02-28 至 2028-02-29、2028-03-03")

    def test_both_working_calendars_apply_with_closures_makeup_days_and_a_bounded_preview(self):
        self.backlog(rate=5, week="双休", rest_days=str(day(2)), extra_days=str(day(5)))
        self.person("机动", last_day=day(40))
        self.booking("机动", day(1), rate=25, week="双休", rest_days=str(day(3)), extra_days=str(day(5)))
        self.assertEqual(self.candidates(), {"机动": [(day(), day()), (day(3), day(3)), (day(7), day(11))]})

    def test_completed_operator_and_reporter_are_still_occupied_today(self):
        self.backlog()
        self.person("班")
        self.person("登记甲")
        self.assertEqual(self.candidates(), {name: [(day(1), day(4))] for name in ("班", "登记甲")})

    def test_unresolved_target_station_outage_withholds_suggestions(self):
        self.backlog()
        self.person("机动")
        for owner in (self.other_owner, self.owner):
            machine = WorkshopMachine.objects.create(owner=owner, code="S", name="模拟", keeper="甲",
                interval=1, station="装箱台", next_service=day(1))
            MachineOutage.objects.create(machine=machine, code="S", station="装箱台",
                                         started=timezone.now(), reason="模拟")
            self.assertEqual(bool(self.candidates()), owner == self.other_owner)

    def test_roster_edit_removes_a_person_on_refresh_and_queue_clearing_removes_the_section(self):
        self.backlog()
        self.person("转岗")
        self.assertIn("转岗", self.candidates())
        person = TradeContact.objects.get(owner=self.owner, kind="staff", label="转岗")
        response = self.client.post(self.ops + f"?directory=staff&edit={person.pk}", dict(
            label=person.label, specialty="包装", status="休假", employment="临时", first_day=day(),
            last_day=day(10), source="模拟", version=person.version, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.candidates(), {})
        self.step("report", plan=self.job.pk, day=day(), operator="负责乙", hours=8,
                  good=100, bad=0, used=0, waste=0)
        self.assertNotContains(self.client.get(self.step_url("report")), "支援人选与排期空档")

    def test_small_queue_does_not_suggest_a_transfer(self):
        self.backlog(good=20)
        self.person("机动")
        self.assertNotContains(self.client.get(self.step_url("plan")), "支援人选与排期空档")

    def test_staff_directory_never_reaches_assigned_member_or_foreign_owner(self):
        self.backlog()
        self.person("本人名录机动人员")
        TradeContact.objects.create(owner=self.other_owner, kind="staff", label="异主机动人员",
                                    specialty="包装", status="在岗", source="PRIVATE-FOREIGN")
        self.assertNotContains(self.client.get(self.step_url("plan")), "异主机动人员")
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(self.step_url("plan")), "本人名录机动人员", status_code=404)
        worker = get_user_model().objects.create_user(username="support-report-worker")
        self.step("assign", member=worker.username, duty="report", method="分配")
        staff = workflow.fixtures.EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        page = staff.get(tasks)
        self.assertContains(page, "约需 5 个生产日")
        self.assertNotContains(page, "支援人选与排期空档")
        self.assertNotContains(page, "本人名录机动人员")
        self.assertNotIn("support_windows", page.context)
        self.assertEqual(staff.get(self.step_url("plan")).status_code, 403)
        self.step("assign", member=worker.username, duty="report", method="撤回")
        self.assertEqual(staff.get(tasks).status_code, 403)
