"""Manual freight milestones in local time, without carrier access."""
from datetime import date, datetime, timedelta, timezone as tz
from types import SimpleNamespace

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_transport import transport_alerts, update_transit
from . import test_trade_handoff as flow


class RelayTransport(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.step("ship", stage="已订舱", day=flow.day(-3), ref="SO-29", note="模拟")
        self.plan = dict(action="transport", voyage="模拟 29", departure=flow.day(2),
                         arrival_port=flow.day(6), transport_evidence="模拟船期")

    def test_relay_gate_deadline_must_fit_sailing_day_in_beijing(self):
        boundary = timezone.make_aware(datetime.combine(flow.day(3), datetime.min.time()))
        utc = boundary.astimezone(tz.utc)
        for field in ("gate_due", "weight_due"):
            with self.subTest(field=field):
                self.step("ship", "不能晚于预计开船日", **self.plan, **{field: utc.isoformat()})
        self.step("ship", **self.plan, gate_due=(utc - timedelta(minutes=1)).isoformat())
        self.assertEqual(state(self.order)["shipment"], "已订舱")

    def test_relay_latest_departure_also_bounds_transit_until_shipped(self):
        self.step("ship", **self.plan)
        self.step("ship", **dict(self.plan, departure=flow.day(4)))
        change = dict(action="transit", expected=flow.day(3), route="改船", tracking_source="模拟通知",
                      insurance="待确认")
        self.step("ship", "不能早于预计开船日", **change)
        self.step("ship", **dict(change, expected=flow.day(4)))
        self.assertEqual(state(self.order)["transit"]["delay"], -2)
        # After actual departure, the actual date supersedes the earlier forecast.
        shipped = SimpleNamespace(details={"stage": "已出运", "day": flow.day(-1).isoformat()})
        snapshot = state(self.order)
        snapshot["groups"]["ship"].append(shipped)
        actual = dict(change, expected=flow.day(), arrived=flow.day(), premium=None)
        update_transit(actual, snapshot)
        self.assertEqual(actual["delay"], -6)

    def test_relay_actual_late_gate_only_clears_its_own_alert_and_stale_post_is_rejected(self):
        past = timezone.localtime().replace(microsecond=0, second=0) - timedelta(hours=1)
        cutoff = (past - timedelta(hours=1)).isoformat()
        plan = dict(self.plan, docs_due=cutoff, gate_due=cutoff, weight_due=cutoff, truck="模拟车", warehouse="W")
        self.step("ship", **plan)
        old = self.order.revision
        self.step("ship", "磅单号", **plan, weight_kg=10, weight_ticket="T")
        self.step("ship", "请补齐拖车", **plan, gate_in=past.isoformat())
        self.step("ship", **plan, gate_in=past.isoformat(), gate_ticket="R")
        stale = self.client.post(self.step_url("ship"), dict(plan, revision=old, csrfmiddlewaretoken=self.csrf))
        self.assertContains(stale, "本单已更新")
        page = self.client.get(self.step_url("ship"))
        self.assertContains(page, "交单已到期")
        self.assertContains(page, "过磅已到期")
        self.assertNotContains(page, "进仓已到期")
        self.assertEqual(page.context["transport"]["gate_ticket"], "R")
        self.assertEqual(self.order.steps.filter(kind="transport").count(), 2)

    def test_relay_year_boundary_leap_day_and_exact_48_hours(self):
        for local_day in (date(2027, 12, 31), date(2028, 2, 28)):
            with self.subTest(local_day=local_day):
                now = timezone.make_aware(datetime.combine(local_day, datetime.min.time()))
                details = dict(departure=(local_day + timedelta(days=3)).isoformat(),
                               docs_due=now.isoformat(), gate_due=(now + timedelta(hours=48)).isoformat(),
                               weight_due=(now + timedelta(hours=48, minutes=1)).isoformat())
                warnings = transport_alerts(details, "已报关", now.astimezone(tz.utc))
                self.assertEqual(len(warnings), 2)
                self.assertIn("交单已到期", warnings[0])
                self.assertIn("进仓48 小时内到期", warnings[1])
                self.assertEqual(transport_alerts(details, "已出运", now), [])
