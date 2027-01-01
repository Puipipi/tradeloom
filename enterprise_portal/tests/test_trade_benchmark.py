from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeAssignment, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_wage_reconciliation as wages


class BenchmarkTests(EmailVerifiedTestCase):
    base = wages.WageReconciliationTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    report = base.report
    submit = base.submit

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="Bench", customer="模拟",
                                               currency="USD", due=date(2026, 1, 12))
        self.url = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=report&wages=1"
        self.plan = self.make_plan("卷带")
        self.first = self.report(hours="1", good=7)
        self.assertEqual(self.submit(self.first, payee="甲").status_code, 302)

    def make_plan(self, process):
        return self.order.steps.create(actor=self.owner, kind="plan", details=dict(item="A", process=process))

    def compare(self, **changes):
        self.order.refresh_from_db()
        data = dict(action="wage_benchmark", revision=self.order.revision, scope=str(self.first.pk),
                    target="9.5", individual="on", csrfmiddlewaretoken=self.csrf)
        return self.client.post(self.url, data | changes)

    def test_weighted_output_and_approved_positive_excess_only(self):
        self.submit(self.report("2025-12-30", "2", 26), "按合格件", "0.5", payee="甲")
        self.submit(self.report("2025-12-31", "1", 999), payee="甲")
        self.submit(self.report(good=999), payee="乙")
        self.report(good=999)
        self.plan = self.make_plan("贴标")
        self.submit(self.report(good=999), payee="甲")
        self.order.refresh_from_db()
        before = (self.order.revision, list(self.order.steps.values_list("pk", "details")))
        scope = dict(start="2025-12-29", end="2025-12-30")
        page = self.compare(**scope)
        self.assertContains(page, "个人产量对标")
        b = page.context["comparison"]
        self.assertEqual((b["hours"], b["good"], b["speed"], b["threshold"]), (3, 33, 11, 29))
        self.assertIsNone(b["reward"])
        self.assertEqual([r["current"]["method"] for r in b["rows"]], ["按人时", "按合格件"])
        self.assertNotContains(page, "奖励试算：")
        result = self.compare(**scope, bonus="0.12625", approved_bonus="on")
        self.assertEqual(result.context["comparison"]["reward"], Decimal("0.51"))
        self.assertContains(result, "未入账")
        low = self.compare(**scope, target="20", bonus="3", approved_bonus="on")
        self.assertEqual(low.context["comparison"]["reward"], 0)
        self.order.refresh_from_db()
        self.assertEqual(before, (self.order.revision, list(self.order.steps.values_list("pk", "details"))))

    def test_invalid_ambiguous_and_stale_inputs_do_not_compute(self):
        for changes in (dict(individual=""), dict(bonus="1"), dict(target="0"), dict(target=["1","2"]),
                        dict(revision=0), dict(start="2027-01-01"), dict(scope="0"),
                        dict(start="2026-01-01", end="2025-01-01"), dict(bonus="-1", approved_bonus="on")):
            with self.subTest(changes=changes):
                page = self.compare(**changes)
                self.assertIsNone(page.context["comparison"])
                self.assertTrue(page.context["benchmark_form"].errors)
        self.submit(self.first, payee="乙")
        self.assertEqual(self.compare().context["comparison"]["label"].split(" · ")[0], "乙")
        self.order.steps.create(actor=self.owner, kind="work_rate", details=dict(report_id=str(self.first.pk)))
        self.assertIsNone(self.compare().context["comparison"])

    def test_exact_threshold_and_invalid_report_basis(self):
        result = self.compare(target="7", bonus="1", approved_bonus="on")
        self.assertContains(result, "已达标，超出 0 件")
        self.assertEqual(result.context["comparison"]["reward"], 0)
        invalid = self.report(hours="0", good=2)
        self.assertEqual(self.submit(invalid, "按合格件", payee="甲").status_code, 302)
        self.assertContains(self.compare(), "请先核对原日报")

    def test_member_and_other_owner_cannot_access_what_if(self):
        member = get_user_model().objects.create_user(username="bench-member")
        TradeAssignment.objects.create(order=self.order, member=member, duty="report")
        client = EmailVerifiedClient()
        client.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report&wages=1"
        self.assertEqual(client.post(url, {"action": "wage_benchmark"}).status_code, 403)
        client.force_login(self.other_owner)
        self.assertEqual(client.get(self.url).status_code, 404)
