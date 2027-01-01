"""Read-only comparison of what a carton complaint recorded and today's receipt remedies."""
import re
from html import unescape

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class ComplaintTraceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def shipment(self, number, *, second_lot=False):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=workflow.day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红",
                  qty=100, per_box=50, sample="样")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="模拟甲厂",
                  name="带", purchase="P", tax="含税", arrival=workflow.day(), sequence=1, checks="对样",
                  unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        args = dict(material="M", day=workflow.day(), amount=100, bad=0, location="仓", note="模拟")
        delivery = dict(args, movement="到货验收", amount=50 if second_lot else 100, lot_units=20,
                        draw_pct=10, drawn=2, failed=0, allowed_bad=0, inspection_rule="对样")
        receipt = self.step("stock", lot="LOT-1", **delivery)
        if second_lot:
            other = self.step("stock", lot="LOT-2", **delivery)
            self.remedy(other, "UNRELATED-REMEDY")
        self.step("stock", movement="生产领料", **args)
        self.step("pack", item="A", first=21, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        link = self.step("pack", action="lot_link", receipt=receipt.pk, box=21, through=22, evidence=number)
        self.order.steps.create(actor=self.owner, kind="ship", details={"stage":"已出运", "day":str(workflow.day())})
        return receipt, link

    def report(self, issue, **changes):
        args = dict(action="complaint", case_no="CC-1", box=22, reported=workflow.day(), affected=2,
                    contact="甲", issue=issue, status="待核实", follow_up=workflow.day(), replacement=0, credit=0)
        return self.step("pack", **dict(args, **changes))

    def remedy(self, receipt, issue, **changes):
        args = dict(action="claim", receipt=receipt.pk, issue=issue, contact="甲", remedy="调换",
                    deadline=workflow.day(), status="待整改", expected=0, repaid=0, offset=0)
        return self.step("stock", **dict(args, **changes))

    def trace(self, box=22):
        page = self.client.get(self.step_url("pack") + f"&box={box}")
        self.assertEqual(page.status_code, 200)
        return page.content.decode().split('<section id="trace">')[1].split("</section>")[0]

    def test_same_carton_case_and_lot_stay_on_their_order_and_require_manual_comparison(self):
        orders = []
        for name in ("ALPHA", "BETA"):
            receipt, link = self.shipment(name, second_lot=True)
            claim = self.remedy(receipt, "RECEIVING-" + name)
            case = self.report("BUYER-" + name)
            self.assertEqual(case.details["link_ids"], [link.pk])
            orders.append((self.order, name, receipt, claim))
        for order, name, receipt, claim in orders:
            before = order.revision, order.steps.count()
            self.order = order
            trace = self.trace()
            self.assertNotIn("BETA" if name == "ALPHA" else "ALPHA", trace)
            self.assertTrue("BUYER-" + name in trace, "The carton trace omits this carton's complaint")
            self.assertIn("RECEIVING-" + name, trace)
            self.assertIn("LOT-2", trace)
            self.assertNotIn("UNRELATED-REMEDY", trace)
            self.assertIn("请人工确认", trace)
            self.assertIn("与客诉的关系待确认", trace)
            self.assertIn("不认定供应商责任", trace)
            links = re.findall(r'<a href="([^"]+)">查看收货与处理凭据</a>', trace)
            self.assertEqual([unescape(href) for href in links],
                             [f"{self.ops}?order={order.pk}&tab=stock&claim={receipt.pk}#claim"])
            edit = self.client.get(unescape(links[0]))
            self.assertEqual(edit.context["claim_form"]["prior"].value(), str(claim.pk))
            order.refresh_from_db()
            self.assertEqual(before, (order.revision, order.steps.count()))

    def test_replacing_a_link_to_the_same_receipt_does_not_rewrite_the_complaint(self):
        receipt, link = self.shipment("HISTORY")
        case = self.report("BOX-TWENTY-TWO")
        self.assertIn("暂无整改与追偿记录", self.trace())
        claim = self.remedy(receipt, "OLD-REMEDY")
        self.step("pack", action="lot_link", box=22, cancel=link.pk, evidence="重新核实")
        self.assertNotIn("OLD-REMEDY", self.trace())
        fresh = self.step("pack", action="lot_link", box=22, through=22, receipt=receipt.pk, evidence="更正")
        trace = self.trace()
        self.assertIn("用料关联已有变化", trace)
        self.assertIn("暂无可对照的用料关联", trace)
        self.assertNotIn("OLD-REMEDY", trace)
        self.assertNotIn("查看收货与处理凭据", trace)
        self.assertNotIn("BOX-TWENTY-TWO", self.trace(21))
        case.refresh_from_db()
        self.assertEqual(case.details["link_ids"], [link.pk])
        current = self.report("UPDATED-CASE", prior=case.pk)
        self.assertEqual(current.details["link_ids"], [fresh.pk])
        self.remedy(receipt, "CURRENT-REMEDY", prior=claim.pk, status="待复验")
        trace = self.trace()
        self.assertIn("UPDATED-CASE", trace)
        self.assertIn("CURRENT-REMEDY", trace)
        self.assertNotIn("BOX-TWENTY-TWO", trace)
        self.assertNotIn("OLD-REMEDY", trace)

    def test_per_case_evidence_and_owner_access_are_required(self):
        from django.contrib.auth import get_user_model

        receipt, link = self.shipment("PRIVACY")
        self.remedy(receipt, "PRIVATE-REMEDY")
        self.step("pack", action="lot_link", box=22, cancel=link.pk, evidence="核实中")
        self.report("NO-LINK")
        self.step("pack", action="lot_link", box=22, through=22, receipt=receipt.pk, evidence="核实完成")
        self.assertNotIn("PRIVATE-REMEDY", self.trace())
        case = self.report("PRIVATE-CASE", case_no="CC-2")
        self.order.steps.create(actor=self.owner, kind="complaint", details=dict(
            case.details, case_no="OTHER-PACK", pack=case.details["pack"] + 1, issue="STALE-PACK"))
        trace = self.trace()
        self.assertIn("NO-LINK", trace)
        self.assertIn("PRIVATE-CASE", trace)
        self.assertEqual(trace.count("PRIVATE-REMEDY"), 1)
        self.assertEqual(trace.count("查看收货与处理凭据"), 1)
        self.assertNotIn("STALE-PACK", trace)
        url = self.step_url("pack") + "&box=22"
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(url), "PRIVATE-", status_code=404)
        worker = get_user_model().objects.create_user(username="carton-store")
        self.step("assign", member=worker.username, duty="stock", method="分配")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab="
        self.assertNotContains(staff.get(tasks + "pack&box=22"), "PRIVATE-", status_code=403)
        self.assertNotContains(staff.get(tasks + "stock&box=22"), "PRIVATE-")
        self.assertNotContains(staff.get(url), "PRIVATE-", status_code=403)
