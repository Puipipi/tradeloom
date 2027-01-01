"""A moved machine keeps its original plan association for manual outage review."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_machine_eligibility as fixtures
from .test_trade_handoff import day


class MachineOutageReadbackTests(EmailVerifiedTestCase):
    base = fixtures.MachineEligibilityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step = base.step
    step_url = base.step_url
    prepare_reports = base.prepare_reports
    create = base.create
    schedule = base.schedule

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.cards = self.ops + "?report=equipment"
        self.card = dict(code="A-17", name="模拟机", station="机", keeper="甲", interval=30,
                         next_service=day(5), csrfmiddlewaretoken=self.csrf)
        self.job = dict(item="A", process="贴标", station="机", operator="班", start=day(),
                        machines=1, workers=1, rate=100, sequence=2)

    def incident(self, unit, action, minutes_ago):
        at = timezone.localtime().replace(second=0, microsecond=0) - timedelta(minutes=minutes_ago)
        url = self.cards + f"&machine={unit.pk}"
        response = self.client.post(url, dict(csrfmiddlewaretoken=self.csrf, revision=unit.revision,
                                               action=action, at=at.strftime("%Y-%m-%dT%H:%M"), result="模拟"))
        self.assertEqual(response.status_code, 302)
        unit.refresh_from_db()
        return self.client.get(response.url)

    def test_stop_after_move_keeps_only_explicit_link_and_current_station_candidates(self):
        unit = self.create(supported_processes="贴标")
        legacy, = self.prepare_reports()
        selected = self.schedule(unit)
        old = self.incident(unit, "stop", 100)
        self.assertCountEqual([r["plan"].pk for r in old.context["affected"]], [legacy.pk, selected.pk])
        self.incident(unit, "resume", 90)
        page = self.cards + f"&machine={unit.pk}"
        changed = dict(self.card, action="edit", revision=unit.revision, station="新工位", code="B-17")
        self.assertEqual(self.client.post(page, changed).status_code, 302)
        unit.refresh_from_db()
        other = self.create(station="备用工位")
        self.assertFalse(self.incident(other, "stop", 85).context["affected"])
        before = self.order.revision
        current = self.incident(unit, "stop", 75)
        self.assertEqual([r["plan"].pk for r in current.context["affected"]], [selected.pk])
        self.assertContains(current, "排期时指定本机 · 原工位 机")
        self.assertContains(current, "生成紧急外发预案", count=1)
        draft = page + f"&draft={unit.outages.get(resumed=None).pk}.{selected.pk}"
        self.assertContains(self.client.get(draft), "暂按 100 件询价")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before)
        self.step("report", plan=legacy.pk, used=100, good=100, day=day(), operator="甲", hours=2, bad=0, waste=0)
        self.step("report", plan=selected.pk, used=0, good=30, day=day(), operator="甲", hours=1, bad=0, waste=0)
        self.assertContains(self.client.get(draft), "暂按 70 件询价")
        self.assertContains(self.client.get(draft + "&quantity=71"), "询价数量超过当前剩余件数")
        self.incident(unit, "resume", 60)
        self.assertContains(self.client.get(draft), "预案已失效")
        self.step("report", plan=selected.pk, used=0, good=70, day=day(), operator="甲", hours=1, bad=0, waste=0)
        self.assertFalse(self.incident(unit, "stop", 50).context["affected"])
        selected.refresh_from_db()
        self.assertEqual((selected.details["station"], selected.details["machine_snapshot"]["code"]), ("机", "A-17"))
