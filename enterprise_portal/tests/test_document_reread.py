"""PZ34. Sequential views of the same unsaved source input, using real review forms."""
from html import unescape
from io import BytesIO
import re

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook
from django.utils.html import strip_tags

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_incoming_integrity as incoming


class DocumentRereadTests(EmailVerifiedTestCase):
    base = incoming.IncomingIntegrityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client, order, records = base.verified_client, base.order, base.records
    header = "物料编号\t数量\t单位\t日期"
    first = "M-1\t10\t米\t2026-02-01"
    middle = "M-2\t20\t米\t2026-02-02"
    last = "M-3\t30\t米\t2026-02-03"

    def setUp(self):
        super().setUp()
        self.client, self.token = self.verified_client()
        self.a = self.order("Source-A")
        self.b = self.order("Source-B")
        self.route = reverse("enterprise-trade-operations")+f"?order={self.a.pk}&tab=documents&kind=receipt"

    def text(self, *lines):
        return "\n".join((self.header,)+lines)

    def fields(self, page):
        html = page.content.decode()
        form, = [block for block in re.findall(r"<form\b[^>]*>(.*?)</form>",html,re.S) if 'name="pasted"' in block]
        data = {name:unescape(value) for name,value in re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"',form)}
        data["pasted"] = unescape(re.search(r'<textarea[^>]*name="pasted"[^>]*>(.*?)</textarea>',form,re.S)[1])
        data["action"] = "read"
        return data

    def two_views(self, text, count, batch="Source-X"):
        # An invalid optional count gives two copies of the existing draft/retry view with identical text.
        before = self.records()
        entry = self.fields(self.client.get(self.route))
        seed = dict(entry, batch=batch, expected_rows="?", pasted=text)
        views = []
        for _ in range(2):
            draft = self.client.post(self.route,seed)
            self.assertContains(draft,"原表明细行数")
            fields = self.fields(draft)
            self.assertEqual((fields["pasted"], fields["batch"], fields["revision"]),(text,batch,"0"))
            views.append(dict(fields,expected_rows=str(count)))
        self.assertEqual(self.records(),before)
        return views

    def conflict(self, latest, previous):
        response = self.client.post(self.route, latest)
        self.assertEqual(response.status_code,302)
        self.a.refresh_from_db()
        self.assertEqual(self.a.revision,1)
        before = self.records()
        result = self.client.post(self.route,previous)
        self.assertContains(result,"本单有新记录")
        self.assertEqual(self.records(),before)
        for k in ("pasted","batch","expected_rows"):
            self.assertEqual(self.fields(result)[k],previous[k])
        self.assertFalse(self.a.steps.exclude(kind__in=("contract","paper")).exists())
        return result

    def panel(self, page):
        html = page.content.decode()
        marker = 'id="source-reread"'
        self.assertTrue(marker in html,"Rejected edit has no versioned source comparison")
        block = html.split(marker,1)[1].split("</aside>",1)[0]
        self.assertNotIn("<form",block)
        self.assertNotIn("<button",block)
        return " ".join(strip_tags(block).split())

    def test_delete_middle_line_compare_before_retry_and_reopen(self):
        original = self.text(self.first,self.middle,self.last)
        new,old = self.two_views(original,3)
        result = self.conflict(dict(new,pasted=self.text(self.first,self.last)),old)
        self.assertEqual(result.context["read_attempt"]["actual"],3)
        saved, = result.context["source_batches"]
        self.assertEqual((saved["expected"],saved["actual"],saved["checked"]),(3,2,0))
        self.assertContains(result,"少读 1 行")
        panel = self.panel(result)
        for label in ("本次输入来自本单第 0 版","实读 3 行","本单当前第 1 版","已读入 2 行",
                      "仅本次输入","第 3 行","M-2","20","米","2026-02-02"):
            self.assertIn(label,panel)
        self.assertNotIn("M-3",panel,"A shifted source line is not a replacement")
        self.assertContains(result,'href="#source-current"')
        self.assertContains(result,'id="source-current"',count=1)
        self.assertContains(result,'href="#source-input"')
        self.assertContains(result,'id="source-input"',count=1)
        before = self.records()
        reread = self.client.get(self.route)
        self.assertEqual(reread.context["source_batches"][0]["actual"],2)
        self.assertNotContains(reread,'id="source-reread"')
        self.assertEqual(self.fields(reread)["pasted"],"")
        self.assertEqual(self.records(),before)

    def test_replacement_at_same_count_and_total_keeps_both_inputs(self):
        oldline = "Old<&>\t20\t米\t2026-02-02"
        newordered = "New-B\t20\t米\t2026-02-02"
        oldtext = self.text(self.first,oldline,self.last)
        new,old = self.two_views(oldtext,3)
        replacement = self.text(self.first,newordered,self.last)
        for text in (oldtext,replacement):
            self.assertEqual(sum(int(line.split("\t")[1]) for line in text.splitlines()[1:]),60)
        result = self.conflict(dict(new,pasted=replacement),old)
        self.assertEqual(result.context["read_attempt"]["actual"],3)
        self.assertEqual(result.context["source_batches"][0]["actual"],3)
        panel = self.panel(result)
        self.assertIn("仅本次输入",panel)
        self.assertIn("仅当前记录",panel)
        self.assertIn("Old&lt;&amp;&gt;",panel)
        self.assertIn("New-B",panel)
        self.assertEqual(panel.count("第 3 行"),2)
        self.assertNotIn("M-1",panel)
        self.assertNotIn("M-3",panel)
        self.assertContains(result,"Old&lt;&amp;&gt;")
        self.assertNotContains(result,"Old<&>")
        self.assertEqual(self.fields(result)["pasted"],oldtext)
        before = self.records()
        again = self.client.post(self.route,self.fields(result))
        self.assertContains(again,"本单已读过该表号")
        self.assertIn("New-B",self.panel(again))
        self.assertEqual(self.records(),before)
        correction = dict(self.fields(again),batch="Source-X-fix",expected_rows="1",pasted=self.text(oldline))
        self.assertEqual(self.client.post(self.route,correction).status_code,302)
        fresh = self.client.get(self.route)
        batches = {b["batch"]:b["actual"] for b in fresh.context["source_batches"]}
        self.assertEqual(batches,{"Source-X":3,"Source-X-fix":1})
        self.assertFalse(self.a.steps.exclude(kind__in=("contract","paper")).exists())

    def test_duplicate_and_blank_rows_use_actual_multiplicity(self):
        new,old = self.two_views(self.text(self.first," \t ",self.first,self.last),3)
        result = self.conflict(dict(new,pasted=self.text(self.first,self.last),expected_rows="2"),old)
        self.assertEqual(result.context["read_attempt"]["blank"],1)
        panel = self.panel(result)
        self.assertIn("实读 3 行",panel)
        self.assertIn("已读入 2 行",panel)
        self.assertEqual(panel.count("M-1"),1)
        self.assertIn("第 4 行",panel)
        self.assertNotIn("M-3",panel)

    def test_equal_rows_after_reordering_are_not_a_content_change(self):
        new,old = self.two_views(self.text(self.first,self.last),2)
        result = self.conflict(dict(new,batch="SOURCE-x",pasted=self.text(self.last,self.first)),old)
        panel = self.panel(result)
        self.assertIn("内容和出现次数相同",panel)
        self.assertIn("SOURCE-x",panel)
        self.assertNotIn("仅本次输入",panel)
        self.assertNotIn("仅当前记录",panel)
        self.assertEqual(self.fields(result)["batch"],"Source-X")

    def test_other_batch_order_or_kind_is_not_a_new_version(self):
        text = self.text(self.first,self.last)
        new,old = self.two_views(text,2)
        other = self.route.replace(f"order={self.a.pk}",f"order={self.b.pk}")
        self.assertEqual(self.client.post(other,dict(new,pasted=self.text("Other-order\t1\t米"))).status_code,302)
        purchase = self.route.replace("kind=receipt","kind=purchase")
        self.assertEqual(self.client.post(purchase,dict(new,pasted=self.text("Other-kind\t1\t米"))).status_code,302)
        different = dict(new,batch="Different",revision="1",pasted=self.text("Another-batch\t1\t米"))
        self.assertEqual(self.client.post(self.route,different).status_code,302)
        before = self.records()
        stale = self.client.post(self.route,old)
        self.assertContains(stale,"本单有新记录")
        self.assertEqual(self.fields(stale)["pasted"],text)
        self.assertNotContains(stale,"Other-order")
        # The independent purchase/receipt comparison should still show the purchase.
        comparison = stale.content.decode().split("采购计划与入库记录对照",1)[1].split("</section>",1)[0]
        self.assertIn("Other-kind",comparison)
        self.assertNotIn("Other-kind",self.panel(stale))
        self.assertNotContains(stale,'id="source-current"')
        self.assertEqual(self.records(),before)
        self.assertIn("未找到同类型同表号",self.panel(stale))
        self.assertNotIn("已读入 0 行",self.panel(stale))
        self.assertNotIn("Another-batch",self.panel(stale))
        self.assertIn("本单当前第 2 版",self.panel(stale))

    def test_sheet_reselection_and_shipment_reference_are_explicit(self):
        path = self.route.replace("kind=receipt","kind=shipment")
        fields = self.fields(self.client.get(path))
        pasted = "单据号\t金额\t币种\nS-new\t10\tCNY"
        saved = dict(fields,batch="Parcel",pasted=pasted,expected_rows="1")
        self.assertEqual(self.client.post(path,saved).status_code,302)
        book = Workbook()
        book.active.append(["单据号","金额","币种"])
        book.active.append(["S-old","10","CNY"])
        stream = BytesIO()
        book.save(stream)
        book.close()
        before = self.records()
        old = dict(saved,pasted="",sheet=SimpleUploadedFile("fixture.xlsx",stream.getvalue()))
        response = self.client.post(path,old)
        self.assertContains(response,"本单有新记录")
        self.assertEqual(self.records(),before)
        panel = self.panel(response)
        for text in ("S-new","S-old","文件未保存","重新选择","实读 1 行","已读入 1 行"):
            self.assertIn(text,panel)
        self.assertNotContains(response,'href="#source-input"')
        self.assertEqual(self.fields(response)["pasted"],"")

    def test_invalid_paste_cannot_be_reported_as_zero_read_rows(self):
        new,old = self.two_views(self.text(self.first,self.last),2)
        self.assertEqual(self.client.post(self.route,new).status_code,302)
        before = self.records()
        invalid = self.client.post(self.route,dict(old,pasted=self.header+"\n\t\t"))
        self.assertContains(invalid,"只有列名")
        self.assertEqual(self.fields(invalid)["pasted"],self.header+"\n\t\t")
        self.assertNotContains(invalid,"实读 0 行")
        self.assertEqual(self.records(),before)
