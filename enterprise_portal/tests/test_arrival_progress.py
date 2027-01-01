"""One local owner. Progress dates, purchase quantities and usable stock have different sources."""
from datetime import date
from unittest.mock import patch

from django.urls import reverse

from enterprise_portal.deadlines import summary
from enterprise_portal.models import PurchaseReceipt, PurchaseReturn
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_readiness import production_queue
from enterprise_portal.trade_scorecard import History, collect_order
from . import test_spare_receipts as spares
from .test_trade_handoff import day


class ArrivalProgressTests(EmailVerifiedTestCase):
    base = spares.SpareReceiptTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    start = base.start
    line = base.line
    terms = base.terms
    receipt = base.receipt
    snapshot = base.snapshot

    def setUp(self):
        super().setUp()
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 3, 6)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.home = reverse("enterprise-deadlines")
        self.assertFalse(self.owner.is_superuser or self.owner.is_staff)

    def open_order(self, name, spare, count=1):
        self.start(name)
        self.step("contract", contract="Contract", amount=500, deposit=0, balance_date=day(11), terms="Synthetic")
        for i in range(count):
            code = f"Side{i}" if i != count-1 else "M"
            fields = self.line(code, spare=spare if code == "M" else 0)
            if code != "M":
                item = "Item" + str(i)
                self.step("design", item=item, name="Band", request="Test", spec="Ribbon", color="Red",
                          qty=100, per_box=10, sample="Sample")
                fields.update(item=item, arrival=day(-2))
            line = self.step("material", **dict(fields, sequence=i+1))
        self.terms(line, 200*count)
        self.board = self.home + f"?order={self.order.pk}"
        self.detail = self.board + f"&line={line.pk}"
        current = self.client.get(self.detail)
        self.assertEqual(current.status_code, 200)
        self.assertContains(current, "计划到货 " + str(day(-3)))
        self.payload = dict(action="supplier_progress", csrfmiddlewaretoken=self.csrf, progress_line=line.pk,
                            order_revision=self.order.revision, progress_note="Supplier milestone",
                            sample_due=day(-8), sample_done=day(-8), production_due=day(-7), production_done=day(-7),
                            dispatch_due=day(-5), dispatch_done=day(-5))
        self.assertEqual(self.client.post(self.detail, self.payload).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.client.post(self.detail, self.payload).status_code, 409)
        self.assertContains(self.client.get(self.board), "已登记阶段均已完成")
        self.assertFalse(self.order.steps.filter(kind="stock").exists())
        return line

    def readback(self, required, received, *, held=False):
        before = self.snapshot()
        snapshot = state(self.order)
        m = snapshot["materials"]["M"]
        gap = required - received
        self.assertEqual((m.required, m.billable, m.received, m.shortage), (required,100,received,gap))
        self.assertEqual(snapshot["obligations"]["Mill","P"]["paid"], 0)
        row = next(r for r in production_queue(self.owner,day())["rows"] if r["pk"] == self.order.pk)
        self.assertEqual("0007" in row["ready"], gap == 0)
        self.assertEqual(row["urgent"], bool(gap))
        if gap:
            self.assertIn(f"缺 {gap} 码 · {day(-3)} 到期未齐", " ".join(row["missing"]))
        stock = self.client.get(self.step_url("stock"))
        self.assertEqual(bool(stock.context["held_lots"]), held)
        self.assertEqual(stock.context["materials"]["M"].received, received)
        self.assertContains(self.client.get(self.step_url("material")), f"应到 {required} 码 · 计费 100 码")
        label = (f"应到 {required} 码 · 计费 100 码 · 合格到货 {received} 码 · 到货缺口 {gap} 码")
        present = []
        for url in (self.board, self.detail):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200)
            text = page.content.decode().split('id="supplier-progress"',1)[1].split("</section>",1)[0]
            present.append(label in text and str(day(-3)) in text and ("待复检，未入库" in text) == held)
        self.assertEqual(self.snapshot(), before)
        return present

    def score(self):
        history = History()
        events = self.order.steps.order_by("pk").values_list("kind","details")
        self.assertTrue(collect_order({"Mill":history},events,str(day())))
        return [history.due,history.on_time,history.inspected,history.clean]

    def test_separate_orders_after_dispatch_hold_return_and_replacement(self):
        self.open_order("Agreed", 3)
        prior = self.order.steps.get(kind="supplier_progress")
        follow = summary(self.owner)["follow"]
        visible = [self.readback(103,0)]
        self.step("stock", **self.receipt("M","Shared",100,-3))
        visible.append(self.readback(103,100))
        self.assertContains(self.client.get(self.step_url("stock")), "免费备品还差 3 码")
        self.step("stock", **self.receipt("M","Hold",3,-2,failed=1))
        visible.append(self.readback(103,100,held=True))
        change = dict(self.payload, order_revision=self.order.revision, dispatch_done=day(-4),
                      progress_note="Corrected dispatch")
        self.assertEqual(self.client.post(self.detail, change).status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.client.post(self.detail, change).status_code, 409)
        self.assertEqual(self.order.steps.get(pk=prior.pk).details["dispatch_done"], str(day(-5)))
        detail = self.client.get(self.detail)
        self.assertEqual(detail.context["progress"]["current"]["dispatch_done"], str(day(-4)))
        self.assertContains(detail, "逾期完成")
        self.assertEqual(self.order.steps.filter(kind="supplier_progress").count(), 2)
        visible.append(self.readback(103,100,held=True))
        self.step("stock", movement="整批退回", material="M", lot="hold", day=day(-1),
                  amount=3, bad=0, location="Shelf", note="Fixture return")
        visible.append(self.readback(103,100))
        self.assertEqual(self.score(), [1,0,2,1])
        self.assertIsNone(state(self.order)["obligations"]["Mill","P"]["due"])
        self.step("stock", "不能重复验收", **self.receipt("M","SHARED",100,0))
        self.step("stock", "不能重复验收", **self.receipt("M","Hold",3,0))
        self.step("stock", **self.receipt("M","Corrected",3,0))
        visible.append(self.readback(103,103))
        self.assertEqual(self.score(), [1,0,3,2])
        self.assertEqual(state(self.order)["obligations"]["Mill","P"]["due"], day(5))
        agreed = self.order
        previous = self.snapshot()
        addr = self.board
        self.open_order("Ordinary", 0)
        self.step("stock", **self.receipt("M","Shared",100,-3))
        visible.append(self.readback(100,100))
        self.assertEqual(self.score(), [1,1,1,1])
        self.assertEqual(state(self.order)["obligations"]["Mill","P"]["due"], day(2))
        self.assertNotContains(self.client.get(self.board), "应到 103 码")
        self.assertNotContains(self.client.get(addr), "应到 100 码")
        peer,_ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(addr).status_code, 404)
        self.assertFalse(PurchaseReceipt.objects.exists() or PurchaseReturn.objects.exists())
        self.assertEqual(summary(self.owner)["follow"], follow)
        for order in (self.order, agreed):
            self.assertFalse(order.steps.filter(kind__in=["claim","settle","payment","ship"]).exists())
        self.order = agreed
        self.assertEqual(self.snapshot(), previous)
        self.observed = dict(visible=visible, approved_units=[103,100], billed=[100,100],
                             on_time=[False,True], corrected_dispatch=str(day(-4)), signature_records=0)
        self.assertEqual(visible, [[True,True]]*7, "missing purchase receipt summary")

    def test_nine_ready_one_partial_and_conflicting_duplicate(self):
        self.open_order("Mixed", 3, count=10)
        for i in range(9):
            self.step("stock", **self.receipt(f"Side{i}","Shared",100,-3))
        first = self.step("stock", **self.receipt("M","Shared",100,-3))
        partial = self.readback(103,100)
        row, = production_queue(self.owner,day())["rows"]
        self.assertEqual((len(row["ready"]), len(row["missing"]), row["label"]), (9,1,"部分齐套，整单仍缺料"))
        factory = self.client.get(self.ops + "?report=readiness")
        self.assertContains(factory, "缺 3 码")
        self.assertContains(factory, "部分齐套，整单仍缺料")
        details = self.client.get(self.detail).context["progress"]["lines"]
        self.assertEqual([d["arrival"] for d in details], [str(day(-2))]*9 + [str(day(-3))])
        path = reverse("enterprise-assistant-records")
        header = {"HTTP_X_TRADELOOM_REVISION":ui_policy_snapshot(self.owner)["ui_revision"]}
        response = self.client.get(path,dict(kind="order",key=self.order.number),**header)
        self.assertEqual(response.status_code, 200)
        order, = response.json()["orders"]
        self.assertEqual(order["progress"],dict(styles=10,materials=10,instructions_checked=True,
                                                scheduled_steps=0,packed_styles=0,ready_to_ship=False))
        # Historical copy only. A fresh repeated acceptance is already rejected at the form.
        self.order.steps.create(kind="stock", actor=self.owner,
            details=dict(first.details,lot="SHARED",amount="103",day=str(day(-4)),note="Legacy duplicate"))
        before = self.snapshot()
        self.assertEqual(state(self.order)["materials"]["M"].received,100)
        self.assertIsNone(state(self.order)["obligations"]["Mill","P"]["full"])
        self.assertContains(self.client.get(self.ops + "?report=readiness"), "合格数量不一致")
        conflicts = []
        for url in (self.board,self.detail):
            text = self.client.get(url).content.decode()
            conflicts.append("同批合格数量不一致" in text)
            self.assertNotIn("合格到货 103 码",text)
        self.assertEqual(self.snapshot(),before)
        self.observed = dict(ready=9,required=103,billed=100,accepted=100,missing=3,visible=partial,
                             conflicts=conflicts,assistant_fields=sorted(order["progress"]))
        self.assertEqual(partial + conflicts, [True]*4, "missing material shortage review")

    def test_transfer_can_cover_production_without_covering_the_supplier_gap(self):
        self.open_order("Transfer",3)
        self.step("stock", **self.receipt("M","First",100,-3))
        self.order.steps.create(actor=self.owner,kind="stock",
            details=dict(material="M",movement="余料转入",day=str(day(-1)),amount="3",bad="0"))
        before = self.snapshot()
        materials = state(self.order)["materials"]
        self.assertEqual((materials["M"].received, materials["M"].available, materials["M"].shortage), (100,103,0))
        row, = production_queue(self.owner,day())["rows"]
        self.assertEqual(row["ready"], ["0007"])
        self.assertIsNone(state(self.order)["obligations"]["Mill","P"]["full"])
        pages = [self.client.get(url).content.decode() for url in (self.board,self.detail)]
        visible = ["合格到货 100 码 · 到货缺口 3 码" in text and "免费备品还差 3 码" in text
                   and "转入余料不计入供应商到货" in text for text in pages]
        self.assertEqual(self.snapshot(),before)
        self.observed = dict(factory_gap=0,supplier_gap=3,visible=visible)
        self.assertEqual(visible,[True,True],"missing transfer distinction")

    def test_incomplete_legacy_line_keeps_its_dates_and_withholds_quantities(self):
        self.open_order("Legacy",3)
        # A synthetic incomplete import has a material but no matching design.
        old = self.order.steps.get(kind="material")
        self.order.steps.create(actor=self.owner,kind="material", details=dict(old.details,item="Missing"))
        before = self.snapshot()
        page = self.client.get(self.board)
        self.assertContains(page, "物料已变更")
        self.assertNotContains(page, "合格到货 0 码")
        self.assertEqual(self.snapshot(),before)
        visible = "到货数量待核对" in page.content.decode() and str(day(-3)) in page.content.decode()
        self.observed = dict(visible=visible,stale=True)
        self.assertTrue(visible,"legacy quantity not marked")
