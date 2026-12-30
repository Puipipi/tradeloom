"""The attribution denominator is a count of records and names, not proof of distinct buyers."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_channels import channel_report
from workbench.models import Customer
from . import test_trade_attribution_journey as journey
from . import test_trade_handoff as flow


class BuyerBasisTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.path = self.ops = reverse("enterprise-trade-operations")
        self.today = timezone.localdate()

    def contract(self, number, label, record=None, *, channel="展会", age=0, marker=False, owner=None):
        owner = owner or self.owner
        order = TradeOrder.objects.create(number=number, customer=label, owner=owner,
                                          currency="CNY", due=self.today)
        lead = dict(channel=channel, stage="老客维护" if marker else "已联系")
        if record:
            lead["buyer_record"] = str(record)
        with patch("django.utils.timezone.now", return_value=timezone.now() - timedelta(days=age)):
            order.steps.create(actor=owner, kind="lead", details=lead)
            order.steps.create(actor=owner, kind="contract", details={"amount": "800"})
        return order

    def report(self, channel="展会"):
        before = list(TradeStep.objects.values_list("pk", "details"))
        page = self.client.post(self.path + "?report=channels", dict(start=self.today, end=self.today,
                channel=channel, spend=120, contribution=180, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(list(TradeStep.objects.values_list("pk", "details")), before)
        return page, page.context["channel_report"]

    def basis(self, result, signed, linked, labels):
        self.observed = {"new": sum(r["new"] for r in result["rows"]),
                         "channels": [{**r, "rate": str(r["rate"])} for r in result["rows"]],
                         "trial": {k: str(result[k]) for k in ("acquired", "cost", "profit", "roi")},
                         "basis_present": "basis" in result}
        self.assertTrue(self.observed["basis_present"], "buyer basis missing")
        audit = result["basis"]
        self.assertEqual((audit["signed"], audit["linked"], audit["labels"]), (signed, linked, labels))
        self.assertEqual(audit["total"], linked + labels)
        self.assertEqual(self.observed["new"], linked + labels)
        self.assertEqual(result["rows"], [{k: v for k, v in row.items() if k not in ("linked", "labels")}
                                          for row in audit["rows"]])
        self.assertTrue(all(row["new"] == row["linked"] + row["labels"] for row in audit["rows"]))
        groups = {g["name"]: g for g in audit["groups"]}
        self.assertEqual(sum(g["signed"] for g in groups.values()), signed)
        for row in result["rows"]:
            g = groups.get(row["name"], {})
            self.assertEqual(row["new"], g.get("linked", 0) + g.get("labels", 0))
        for g in groups.values():
            self.assertEqual(g["signed"], g["linked"] + g["labels"] + g["excluded"])
            self.assertEqual(g["excluded"], sum(item["count"] for item in g["reasons"]))
            self.assertEqual(len(g["orders"]) + g["omitted"], g["signed"])
        return groups

    def test_mixed_summary_cost_and_private_order_reasons(self):
        link = Customer.objects.create(display_name="Shared")
        forms = journey.AttributionJourneyTests
        orders = []
        for number, profile in (("A-1", link), ("A-2", None)):
            forms.start(self, number, "Shared")
            forms.touch(self, "展会", "Synthetic", profile)
            forms.sign(self)
            orders.append(self.order)
        linked, unlinked = orders
        self.contract("PEER", "Shared", link.pk, owner=self.other_owner)
        page, result = self.report()
        self.assertEqual((result["acquired"], result["cost"], result["profit"], result["roi"]), (2, 60, 60, 50))
        self.assertEqual(result["rows"], [dict(name="展会", inquiries=2, converted=2, new=2, rate=100)])
        self.assertNotContains(page, "PEER")
        group = self.basis(result, 2, 1, 1)["展会"]
        self.assertContains(page, "新增计数 2 项（档案 1 份，简称 1 个）")
        self.assertContains(page, "已关联档案 1 份")
        self.assertContains(page, "未关联简称 1 个")
        self.assertContains(page, "同一客户可能重复计入")
        self.assertContains(page, "按 2 项试算，每项获客费用 60.00 元")
        self.assertNotContains(page, "新客 2 家")
        self.assertNotContains(page, "每家新客花费")
        self.assertNotContains(page, str(link.pk))
        self.assertEqual({r["number"]:r["reason"] for r in group["orders"]},
                         {"A-1":"计入 · 已关联档案", "A-2":"暂计 · 未关联简称"})
        peer, _ = self.verified_client(self.other_owner)
        for order in (linked, unlinked):
            query = f"?order={order.pk}&tab=lead"
            self.assertContains(page, query.replace("&", "&amp;"), count=1)
            self.assertEqual(self.client.get(self.path + query).context["order"].pk, order.pk)
            self.assertEqual(peer.get(self.path + query).status_code, 404)
        self.assertNotContains(peer.get(self.path + "?report=channels"), "A-1")
        self.assertIsNone(Customer.objects.get(pk=link.pk).merged_into_id)

    def test_homonyms_name_variants_blank_and_bad_link_stay_separate(self):
        one, two = [Customer.objects.create(display_name="Same") for _ in range(2)]
        self.contract("P1", "Same", one.pk)
        self.contract("P2", "Same", two.pk)
        self.contract("P3", "Other label", one.pk)
        self.contract("P4", "Same")
        self.contract("P5", " ＳＡＭＥ ")
        self.contract("P6", "  ")
        self.contract("P7", "Same", "gone")
        self.contract("P8", "", channel="其他", marker=True)
        self.contract("P9", "Different", marker=True)
        page, result = self.report()
        self.assertEqual((result["acquired"], result["cost"], result["unresolved"]), (3, 40, 1))
        groups = self.basis(result, 9, 2, 1)
        self.assertEqual(groups["展会"]["excluded"], 5)
        self.assertEqual(groups["其他"]["excluded"], 1)
        for phrase in ("档案已有签约单", "简称已有签约单", "缺少客户简称", "档案待核对", "签约前已标老客"):
            self.assertContains(page, phrase)
        self.assertContains(page, "同名也可能少计")
        self.assertEqual(Customer.objects.filter(display_name="Same", merged_into=None).count(), 2)

    def test_prior_period_channel_split_late_lead_and_missing_label(self):
        a, b = [Customer.objects.create(display_name="Fixture") for _ in range(2)]
        self.contract("OLD", "Prior", a.pk, age=1)
        self.contract("NOW", "Alias", a.pk)
        self.contract("LINK", "", b.pk, channel="公开目录")
        self.contract("NO-LINK", "Alias", channel="其他")
        late = TradeOrder.objects.create(number="Late", customer="Late", owner=self.owner, currency="USD", due=self.today)
        late.steps.create(actor=self.owner, kind="contract", details={"amount":"999"})
        late.steps.create(actor=self.owner, kind="lead", details={"channel":"展会"})
        late.steps.create(actor=self.owner, kind="contract", details={"amount":"999"})
        page, result = self.report()
        self.assertEqual((result["acquired"], result["cost"]), (0, None))
        groups = self.basis(result, 4, 1, 2)
        self.assertEqual(groups["未登记来源"]["orders"][0]["number"], "Late")
        self.assertEqual(groups["展会"]["signed"], 1)
        self.assertEqual(groups["公开目录"]["linked"], 1)
        self.assertNotContains(page, ">OLD</a>")
        self.assertContains(page, "没有新客，无法计算单客成本")
        self.assertEqual(self.report("公开目录")[1]["cost"], Decimal("120.00"))

    def test_blank_and_unresolved_are_not_a_claim_of_no_actual_customers(self):
        self.contract("Empty", " ")
        self.contract("Unresolved", "Not a fallback", "unresolved")
        page, result = self.report()
        self.assertEqual((result["acquired"], result["cost"]), (0, None))
        group = self.basis(result, 2, 0, 0)["展会"]
        self.assertEqual(group["excluded"], 2)
        self.assertContains(page, "本渠道有 2 单客户身份待核对")
        self.assertNotContains(page, "没有新客")
        self.assertNotContains(page, "新客 0 家")
        self.assertNotContains(page, "每家新客花费")

    def test_bounded_examples_do_not_truncate_totals_or_expose_names(self):
        for n in range(24):
            self.contract(f"B{n:02}", "Private label")
        self.contract("<em>25</em>", "Private label")
        with self.assertNumQueries(1):
            direct = channel_report(self.owner, self.today, self.today, spend=Decimal("120"))
        page, result = self.report()
        self.assertEqual(result["rows"], direct["rows"])
        self.assertEqual(result["rows"][0]["converted"], 25)
        group = self.basis(result, 25, 0, 1)["展会"]
        self.assertEqual((group["excluded"], group["omitted"]), (24, 5))
        self.assertEqual(len(group["orders"]), 20)
        self.assertContains(page, "另有 5 单未列出")
        self.assertContains(page, "按 1 个简称暂估，每家新客花费 120.00 元")
        self.assertContains(page, "&lt;em&gt;25&lt;/em&gt;")
        self.assertNotContains(page, "<em>25</em>")
        self.assertNotContains(page, "Private label")
