"""Receipt history on synthetic read-only review pages. No payment or confirmation requests."""
from django.urls import reverse
from django.utils.html import strip_tags

from enterprise_portal.models import OrderAttachment
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_documents import read_rows, review_list
from enterprise_portal.trade_logic import state
from . import test_trade_incoming_integrity as incoming


class ReceiptSourceHistoryTests(EmailVerifiedTestCase):
    base = incoming.IncomingIntegrityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client, order, records = base.verified_client, base.order, base.records

    def setUp(self):
        super().setUp()
        self.client, _ = self.verified_client()
        self.a = self.order("Synthetic-A")
        self.b = self.order("Synthetic-B")
        self.ops = reverse("enterprise-trade-operations")

    def movement(self, order, reference, direction="客户到账"):
        return order.steps.create(actor=self.owner, kind="payment", details={
            "direction":direction, "day":"2026-01-05", "amount":"10", "ref":reference})

    def paper(self, order, batch, ref, amount="10", *, gaps=0, expected=1, day="2026-01-05"):
        text = "单据号\t金额\t币种\t日期\n" + "\n"*gaps + f"{ref}\t{amount}\tCNY\t{day}"
        rows, blank = read_rows("payment", None, text, with_blanks=True)
        self.assertEqual((len(rows), rows[0]["line"], blank), (1, gaps+2, gaps))
        return order.steps.create(actor=self.owner, kind="paper", details={
            "kind":"payment", "batch":batch, "row":rows[0], "source_counts":{"expected":expected, "blank":blank}})

    def previous(self, order, source, status):
        row, = [r for r in review_list(order,state(order),"payment") if r["pk"]==source.pk]
        return order.steps.create(actor=self.owner, kind="paper_check", details={
            "source":source.pk, "status":status, "snapshot":row})

    def attachment(self, order, ref, edition, marker, category="收付款", name="same-name"):
        entry = order.steps.create(actor=self.owner, kind="attachment", details={
            "category":category, "reference":ref, "edition":edition, "filename":name})
        if marker is not None:
            # In-memory markers only. No file upload, file decoding or real document.
            OrderAttachment.objects.create(step=entry, content=marker)
        return entry

    def page(self, order):
        before = self.records()
        attachments = list(OrderAttachment.objects.values_list("step_id","content").order_by("pk"))
        page = self.client.get(f"{self.ops}?order={order.pk}&tab=documents&kind=payment")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(self.records(), before)
        self.assertEqual(list(OrderAttachment.objects.values_list("step_id","content").order_by("pk")), attachments)
        return page

    @staticmethod
    def unmatched(page):
        return {b["batch"]:b["unmatched"] for b in page.context["source_batches"]}

    def visible_history(self, page):
        html = page.content.decode()
        marker = 'id="receipt-history"'
        self.assertTrue(marker in html, "No inline history for the selected reference")
        self.assertLess(html.index(marker), html.index('value="confirm"'))
        group = html.split(marker,1)[1].split("</section>",1)[0]
        self.assertNotIn("<form",group)
        return " ".join(strip_tags(group).split())

    def test_same_source_on_another_line_does_not_present_two_independent_matches(self):
        self.movement(self.a,"A-10")
        self.paper(self.a,"First","A-10","10.00")
        self.paper(self.a,"Reimport","a-10","10",gaps=2)
        page = self.page(self.a)
        self.assertEqual(self.unmatched(page),{"First":1,"Reimport":1})
        self.assertNotContains(page,"与已登记到账一致")
        history = self.visible_history(page)
        self.assertIn("First 第 2 行",history)
        self.assertIn("Reimport 第 4 行",history)
        self.assertNotIn("同号金额有差异",history)
        self.assertContains(page,"同号待核对",count=2)
        self.assertEqual(len(page.context["pending"]),2)
        self.assertFalse(self.a.steps.filter(kind="paper_check").exists())

    def test_checked_source_retains_its_decision_but_shows_the_new_difference(self):
        entry = self.movement(self.a,"Ref-X")
        source = self.paper(self.a,"Accepted","REF-X")
        decision = self.previous(self.a,source,"已核对")
        frozen = decision.details
        self.paper(self.a,"Corrected","Ref-X","11.25",gaps=1,expected=None)
        page = self.page(self.a)
        self.assertEqual(self.unmatched(page),{"Accepted":0,"Corrected":1})
        self.assertContains(page,"同一单据号已核对")
        self.assertContains(page,"原表行数未知")
        self.assertContains(page,'value="confirm" disabled')
        history = self.visible_history(page)
        for label in ("Accepted 第 2 行","Corrected 第 3 行","同号金额有差异","已核对","待核对","11.25 CNY","10 CNY"):
            self.assertIn(label,history)
        decision.refresh_from_db()
        self.assertEqual(decision.details,frozen)
        self.assertEqual(decision.details["snapshot"]["payment_id"],entry.pk)

    def test_identical_amounts_and_reused_reference_across_orders_stay_separate(self):
        for order, batch in ((self.a,"Local"),(self.b,"Other")):
            self.movement(order,"Same-Ref")
            self.paper(order,batch,"Same-Ref")
        self.movement(self.a,"Distinct")
        self.paper(self.a,"Unrelated","Distinct")
        self.attachment(self.b,"Same-Ref",1,b"foreign",name="Other-only")
        local = self.page(self.a)
        self.assertEqual(self.unmatched(local),{"Local":0,"Unrelated":0})
        self.assertContains(local,"与已登记到账一致",count=2)
        for label in ("Other-only","Synthetic-B","同号待核对",'id="receipt-history"'):
            self.assertNotContains(local,label)
        self.assertEqual(self.unmatched(self.page(self.b)),{"Other":0})

    def test_two_different_contents_on_one_number_are_unassigned_versions(self):
        self.movement(self.a,"A-10")
        self.paper(self.a,"Register","A-10")
        one = self.attachment(self.a,"A-10",1,b"marker-one")
        two = self.attachment(self.a,"A-10",2,b"marker-two")
        self.assertNotEqual(bytes(one.original.content),bytes(two.original.content))
        self.attachment(self.a,"A-10",9,b"other category",category="销售合同")
        page = self.page(self.a)
        history = self.visible_history(page)
        self.assertIn("对应的原件版本未知",history)
        self.assertIn("第 1 版",history)
        self.assertIn("第 2 版",history)
        self.assertNotIn("第 9 版",history)
        self.assertIn("不能证明真伪",history)
        self.assertEqual(self.unmatched(page),{"Register":0})
        self.assertContains(page,'value="confirm"')
        self.assertNotContains(page,"重复凭证")
        for row in (one,two):
            self.assertContains(page,f'original={row.pk}"',count=1)

    def test_missing_newest_original_is_unknown_even_if_amount_matches(self):
        self.movement(self.a,"Q-1")
        self.paper(self.a,"Trace","Q-1",expected=None)
        one = self.attachment(self.a,"Q-1",1,b"only-older-marker")
        missing = self.attachment(self.a,"Q-1",2,None)
        page = self.page(self.a)
        self.assertContains(page,"原表行数未知")
        self.assertContains(page,f'original={one.pk}"',count=1)
        self.assertFalse(f'original={missing.pk}"' in page.content.decode(),"Unavailable edition still offered for download")
        history = self.visible_history(page)
        self.assertIn("第 2 版 · 原件缺失",history)
        self.assertIn("对应的原件版本未知",history)
        self.assertNotContains(page,"原件一致")
        self.assertNotContains(page,"行数相符")

    def test_skipped_history_stays_visible_without_counting_the_skipped_copy(self):
        self.movement(self.a,"Only")
        old = self.paper(self.a,"Earlier","Only","9")
        self.previous(self.a,old,"已跳过")
        self.paper(self.a,"Later","Only","10")
        page = self.page(self.a)
        self.assertEqual(self.unmatched(page),{"Earlier":0,"Later":0})
        self.assertContains(page,"与已登记到账一致",count=1)
        history = self.visible_history(page)
        self.assertIn("Earlier 第 2 行",history)
        self.assertIn("已跳过",history)
        self.assertIn("Later 第 2 行",history)
        self.assertNotContains(page,"同号待核对")

    def test_one_batch_two_lines_keep_both_rows_and_do_not_double_count_a_match(self):
        self.movement(self.a,"Twice")
        text = "单据号\t金额\t币种\nTwice\t10\tCNY\ntwice\t10.00\tCNY"
        for n, row in enumerate(read_rows("payment",None,text)):
            data = {"kind":"payment","batch":"Repeated","row":row}
            if n == 0:
                data["source_counts"] = {"expected":2,"blank":0}
            self.a.steps.create(actor=self.owner, kind="paper", details=data)
        page = self.page(self.a)
        batch, = page.context["source_batches"]
        self.assertEqual((batch["actual"],batch["pending"],batch["unmatched"]),(2,2,2))
        self.assertFalse("与已登记到账一致" in page.content.decode(),"Two positive labels for one ledger row")
        history = self.visible_history(page)
        self.assertIn("Repeated 第 2 行",history)
        self.assertIn("Repeated 第 3 行",history)
        self.assertEqual(history.count("Repeated 第"),2)
        self.assertNotIn("同号金额有差异",history)

    def test_ambiguous_ledger_entries_are_not_hidden_by_repeat_source_history(self):
        self.movement(self.a,"Tr-10")
        self.movement(self.a,"TR-10")
        self.paper(self.a,"Input","Tr-10")
        self.paper(self.a,"Next","Tr-10",gaps=1)
        page = self.page(self.a)
        self.assertEqual(self.unmatched(page),{"Input":1,"Next":1})
        self.assertContains(page,"多条同号流水",count=2)
        self.assertContains(page,'value="confirm" disabled',count=2)
        for row in page.context["pending"]:
            self.assertNotIn("payment_id",row)
        self.assertNotContains(page,"与已登记到账一致")

    def test_equal_expense_amount_and_number_are_not_a_receipt(self):
        self.movement(self.a,"Expense","实际支出")
        self.paper(self.a,"Expense-source","Expense")
        page = self.page(self.a)
        self.assertContains(page,"同号流水为实际支出")
        self.assertContains(page,'value="confirm" disabled')
        self.assertNotContains(page,"与已登记到账一致")
        self.assertEqual(self.unmatched(page),{"Expense-source":1})
