from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_factory_journey as factory
from .test_trade_handoff import day


class ReadyAlertTests(EmailVerifiedTestCase):
    base = factory.FactoryStockTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    prepare = base.prepare

    def setUp(self):
        super().setUp()
        self.prepare("ABCDE")
        self.queue = self.ops + "?report=readiness"
        self.office, _ = self.verified_client()
        initial = self.office.get(self.ops)
        self.assertContains(initial, 'id="readiness-board"')
        self.scope = initial.context["readiness_scope"]
        self.headers = {"HTTP_X_READINESS_SCOPE": self.scope}

    def read(self, summary=False):
        before = self.order.revision
        page = self.office.get(self.queue + ("&summary=1" if summary else "&page=1"), **self.headers)
        self.assertContains(page, 'data-readiness-scope="' + self.scope + '"')
        self.assertIn("no-store", page["Cache-Control"])
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before)
        return page

    def test_second_session_sees_held_rechecked_and_cleared_order(self):
        for code in "ABCD":
            self.step("stock", material="M"+code, **self.delivery)
        for page in (self.office.get(self.ops), self.read(True), self.read()):
            self.assertContains(page, "齐出交期风险 · 1 单")
            self.assertContains(page, "E · ME 纸管 缺 100 个")
            self.assertContains(page, "#ready-"+str(self.order.pk))
        lot = dict(self.delivery, material="ME", amount=75, day=day(-1), lot="REVIEW",
                   lot_units=10, draw_pct=10, drawn=1, failed=1, allowed_bad=0, inspection_rule="抽样")
        self.step("stock", **lot)
        held = self.read()
        self.assertContains(held, "75 个 待复检 · 本次计入 0 个")
        self.assertContains(held, str(day(-1))+" · 到货验收")
        self.assertContains(held, "缺 100 个")
        self.step("stock", **dict(lot, day=day(), failed=0))
        after = self.read()
        self.assertContains(after, "75 个 复检通过 · 本次计入 75 个")
        self.assertContains(after, "缺 25 个")
        self.step("stock", **dict(lot, day=day(), lot="LAST", amount=25, failed=0))
        for page in (self.read(), self.read(True), self.office.get(self.ops)):
            self.assertNotContains(page, "齐出交期风险")
        self.assertContains(self.read(), "按总量已齐 5/5 款")

    def test_alert_links_across_pages_without_reordering(self):
        from enterprise_portal.models import TradeOrder, TradeStep
        self.step("stock", material="MA", **self.delivery)
        rows = list(self.order.steps.exclude(kind="stock"))
        for i in range(20):
            earlier = TradeOrder.objects.create(owner=self.owner, number=f"Early-{i}", customer="模拟",
                                                currency="CNY", due=day(2))
            TradeStep.objects.bulk_create([TradeStep(order=earlier, actor=self.owner, kind=r.kind,
                                                      details=r.details) for r in rows])
        first = self.read()
        self.assertContains(first, f"page=2#ready-{self.order.pk}")
        self.assertNotContains(first, f'id="ready-{self.order.pk}"')
        second = self.office.get(self.queue+"&page=2", **self.headers)
        self.assertContains(second, f'id="ready-{self.order.pk}"')
        self.assertContains(self.office.get(self.ops), f"page=2#ready-{self.order.pk}")

    def test_owner_and_role_changes_do_not_transfer_board(self):
        self.step("stock", material="MA", **self.delivery)
        self.assertEqual(self.office.get(self.queue, HTTP_X_READINESS_SCOPE="old").status_code, 403)
        self.assertEqual(self.office.get(self.queue+"&summary=1").status_code, 403)
        self.assertEqual(self.office.get(self.queue, HTTP_SEC_FETCH_SITE="cross-site", **self.headers).status_code, 403)
        self.assertEqual(self.office.get(self.shipping+"?report=readiness", **self.headers).status_code, 403)
        other = EmailVerifiedClient()
        other.force_login(self.other_owner)
        self.assertNotContains(other.get(self.queue, **self.headers), "齐出交期风险", status_code=403)
        self.assertNotContains(other.get(self.queue), "Stock")
        member = get_user_model().objects.create_user(username="stock-room")
        self.step("assign", member=member.username, duty="stock", method="分配")
        other.force_login(member)
        tasks = reverse("enterprise-trade-tasks")
        self.assertNotContains(other.get(tasks+"?report=readiness", **self.headers), self.scope, status_code=403)
        self.assertNotContains(other.get(tasks+f"?order={self.order.pk}&tab=stock"), "readiness-board")

    def test_warehouse_post_and_revoked_assignment(self):
        member = get_user_model().objects.create_user(username="warehouse")
        self.step("assign", member=member.username, duty="stock", method="分配")
        warehouse = EmailVerifiedClient(enforce_csrf_checks=True)
        warehouse.force_login(member)
        path = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=stock"
        form = warehouse.get(path)
        self.assertEqual(form.status_code, 200)
        payload = dict(self.delivery, revision=self.order.revision, material="MA",
                       csrfmiddlewaretoken=warehouse.cookies["csrftoken"].value)
        self.assertEqual(warehouse.post(path, payload).status_code, 302)
        self.order.refresh_from_db()
        self.assertContains(self.read(True), "齐出交期风险")
        self.step("assign", member=member.username, duty="stock", method="撤回")
        self.assertIn(warehouse.post(path, dict(payload, revision=self.order.revision,
                                                  material="MB")).status_code, (403, 404))
        self.assertContains(self.read(), "按总量已齐 1/5 款")
