"""PZ31. Source detail counts and human decisions use different denominators."""
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_incoming_integrity as incoming
from . import test_trade_document_variance as stock


class SourceCountTests(EmailVerifiedTestCase):
    base = incoming.IncomingIntegrityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client, order, records = base.verified_client, base.order, base.records
    header = "单据号\t金额\t币种"
    first = "R1\t42.25\tCNY"
    second = "R2\t17.75\tCNY"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.a = self.order("Source-A")
        self.b = self.order("Source-B")
        self.path = reverse("enterprise-trade-operations") + f"?order={self.a.pk}&tab=documents&kind=payment"
        # Existing synthetic movements only. No payment form submissions.
        for ref, amount in (("R1", "42.25"), ("R2", "17.75")):
            self.a.steps.create(kind="payment", actor=self.owner, details={
                "day": "2026-01-05", "direction": "客户到账", "amount": amount, "ref": ref})
        self.original = self.ledger()

    def ledger(self):
        return list(self.a.steps.exclude(kind__in=("paper", "paper_check")).order_by("pk").values())

    def tearDown(self):
        self.assertEqual(self.ledger(), self.original)
        super().tearDown()

    def post(self, action, path=None, **fields):
        data = dict(revision=self.a.revision, csrfmiddlewaretoken=self.csrf, action=action) | fields
        response = self.client.post(path or self.path, data)
        self.a.refresh_from_db()
        return response

    def paste(self, *lines, batch="Sheet-A", **fields):
        return self.post("read", batch=batch, pasted="\n".join((self.header,) + lines), **fields)

    def summary(self, page=None, batch="Sheet-A"):
        page = page or self.client.get(self.path)
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context.get("source_batches"), "Missing source counts and coverage warning")
        row, = [r for r in page.context["source_batches"] if r["batch"] == batch]
        return row

    def test_two_original_rows_one_pasted_warning_survives_confirmation_and_retry(self):
        original = [self.first, self.second]
        self.assertEqual(self.paste(*original[:1], expected_rows="2").status_code, 302)
        page = self.client.get(self.path)
        item, = page.context["pending"]
        self.assertEqual(item["payment_id"], self.a.steps.get(kind="payment", details__ref="R1").pk)
        self.assertFalse(self.a.steps.filter(kind="paper_check").exists())
        self.assertEqual(self.post("confirm", source=item["pk"]).status_code, 302)
        before = self.records()
        retry = self.paste(*original, batch="sheet-a", expected_rows="2")
        self.assertContains(retry, "本单已读过该表号")
        self.assertContains(self.post("confirm", source=item["pk"]), "已经处理")
        self.assertEqual(self.records(), before)
        self.assertEqual(self.a.steps.filter(kind="paper_check").count(), 1)
        for response, pending, checked in [(page, 1, 0), (retry, 0, 1), (self.client.get(self.path), 0, 1)]:
            row = self.summary(response)
            self.assertEqual((row["expected"], row["actual"], row["pending"], row["checked"]), (2, 1, pending, checked))
            self.assertContains(response, "少读 1 行")
            self.assertContains(response, "原表预计 2 行")
            self.assertContains(response, "实读 1 行")
        self.assertContains(retry, "本次未保存")
        self.assertContains(retry, 'name="expected_rows" value="2"')
        self.assertEqual(self.records(), before)

    def test_unknown_and_legacy_counts_never_certify_completeness(self):
        self.assertEqual(self.paste(self.first, self.second).status_code, 302)
        self.a.steps.create(kind="paper", actor=self.owner, details={"kind": "payment", "batch": "Legacy",
            "row": {"reference": "R3", "amount": "5", "currency": "CNY", "line": 2}})
        page = self.client.get(self.path)
        for batch, actual in (("Sheet-A", 2), ("Legacy", 1)):
            row = self.summary(page, batch)
            self.assertIsNone(row["expected"])
            self.assertEqual(row["actual"], actual)
        self.assertIsNone(self.summary(page,"Legacy")["blank"])
        self.assertContains(page, "原表行数未知", count=2)
        self.assertNotContains(page, "行数相符")
        self.assertContains(page, "空行数未记录")
        other = self.client.get(self.path.replace(f"order={self.a.pk}",f"order={self.b.pk}"))
        self.assertNotContains(other, "Sheet-A")

    def test_xlsx_blank_amount_mismatch_and_skip_are_separate(self):
        book = Workbook()
        for line in (self.header.split("\t"), ["R1","42.25","CNY"], [None,None,None],
                     ["R2","17.70","CNY"], ["R3","8","CNY"]):
            book.active.append(line)
        data = BytesIO()
        book.save(data)
        book.close()
        upload = SimpleUploadedFile("example.xlsx", data.getvalue())
        self.assertEqual(self.post("read", batch="Sheet-A", sheet=upload, expected_rows="3").status_code, 302)
        page = self.client.get(self.path)
        rows = {r["line"]:r for r in page.context["pending"]}
        self.assertEqual(set(rows), {2,4,5})
        self.assertContains(self.post("confirm", source=rows[4]["pk"]), "有未解决的问题")
        self.assertEqual(self.post("skip", source=rows[4]["pk"]).status_code, 302)
        self.assertEqual(self.post("confirm", source=rows[5]["pk"]).status_code, 302)
        current = self.client.get(self.path)
        row = self.summary(current)
        self.assertEqual((row["actual"],row["blank"],row["skipped"],row["checked"],row["pending"]), (3,1,1,1,1))
        self.assertEqual((self.summary(page)["unmatched"],row["unmatched"]), (2,1))
        self.assertContains(current, "忽略空行 1 行")
        self.assertContains(current, "已跳过 1 行")
        self.assertContains(current, "未匹配或有差异 1 行")
        self.assertContains(current, "行数相符")
        self.assertContains(current, "不代表结清")

    def test_pending_duplicates_and_reimport_do_not_auto_match(self):
        self.assertEqual(self.paste(self.first,self.first.lower(),expected_rows="1").status_code,302)
        before = self.client.get(self.path)
        row1,row2 = before.context["pending"]
        self.assertEqual(self.post("confirm",source=row1["pk"]).status_code,302)
        self.assertContains(self.post("confirm",source=row2["pk"]),"有未解决的问题")
        self.assertEqual(self.post("skip",source=row2["pk"]).status_code,302)
        self.assertEqual(self.paste(self.first,batch="Revision",expected_rows="1").status_code,302)
        page=self.client.get(self.path)
        self.assertContains(page,"同一单据号已核对")
        self.assertEqual(self.a.steps.filter(kind="paper_check", details__status="已核对").count(),1)
        self.assertEqual(self.summary(before)["unmatched"],2)
        self.assertContains(before,"多读 1 行")
        first=self.summary(page)
        self.assertEqual((first["checked"],first["skipped"],first["unmatched"]),(1,1,0))
        self.assertEqual(self.summary(page,"Revision")["unmatched"],1)

    def test_invalid_or_ambiguous_count_never_creates_a_batch(self):
        before=self.records()
        for count in ("0","-1","1.5","2e1","1234567890",["1","2"]):
            result=self.paste(self.first,expected_rows=count)
            self.assertEqual(result.status_code,200,"Invalid count accepted")
            self.assertContains(result,"原表明细行数")
            self.assertEqual(self.records(),before)
        self.assertEqual(self.paste(self.first,expected_rows="").status_code,302)
        self.assertIsNone(self.summary()["expected"])

    def test_stale_paste_displays_unsaved_gap_and_preserves_retriable_input(self):
        before=self.records()
        empty=self.paste("  ","\t\t",expected_rows="2")
        self.assertContains(empty,"只有列名")
        self.assertEqual(self.records(),before)
        stale=self.paste(self.first,expected_rows="2",revision="999")
        self.assertContains(stale,"本单有新记录")
        self.assertEqual(self.records(),before)
        self.assertTrue(stale.context.get("read_attempt"),"Missing preview on rejected read")
        self.assertContains(stale,"本次未保存")
        self.assertContains(stale,"少读 1 行")
        self.assertContains(stale,'name="expected_rows" value="2"')
        self.assertEqual(stale.context["pasted"],self.header+"\n"+self.first)
        self.assertEqual(self.post("read",batch=stale.context["batch"],pasted=stale.context["pasted"],
                                   expected_rows=stale.context["expected_rows"]).status_code,302)
        self.assertContains(self.client.get(self.path),"少读 1 行")

    def test_source_gap_survives_first_row_skip_a_separate_draft_and_reopen(self):
        self.assertEqual(self.paste(self.first, self.second, expected_rows="3").status_code, 302)
        first = next(row for row in self.client.get(self.path).context["pending"] if row["line"] == 2)
        self.assertEqual(self.post("skip", source=first["pk"]).status_code, 302)
        before = self.records()
        route = reverse("enterprise-trade-shipping") + f"?order={self.a.pk}&tab=payment"
        result = self.post("keep_payment", route, draft_order=self.a.pk, draft_version="0",
                           ref="Draft-only", amount="9", direction="客户到账")
        self.assertEqual(result.status_code, 302)
        self.assertContains(self.client.get(route), "取回流水草稿第 1 版")
        fresh, _ = self.verified_client()
        for client in (self.client, fresh):
            page = client.get(self.path)
            row = self.summary(page)
            self.assertEqual((row["expected"],row["actual"],row["skipped"],row["pending"]),(3,2,1,1))
            self.assertContains(page, "少读 1 行")
            self.assertNotContains(page, "Draft-only")
        self.assertEqual(self.records(), before)

    def test_blank_paste_and_shipment_have_no_invented_match(self):
        self.assertEqual(self.paste(self.first," \t\t ",self.second,expected_rows="2").status_code,302)
        path=self.path.replace("kind=payment","kind=shipment")
        self.assertEqual(self.post("read",path,batch="Sheet-A",expected_rows="4",
                                   pasted=self.header+"\n"+self.first).status_code,302)
        row=self.summary()
        self.assertEqual((row["actual"],row["blank"],row["unmatched"]),(2,1,0))
        page=self.client.get(path)
        self.assertIsNone(self.summary(page)["unmatched"])
        self.assertContains(page,"出货单未自动匹配")
        self.assertContains(page,"少读 3 行")


class MaterialSourceCountTests(EmailVerifiedTestCase):
    base = stock.StockPaperReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client, pricing_case = base.verified_client, base.pricing_case
    step_url, step, material, url = base.step_url, base.step, base.material, base.url

    def test_material_matches_do_not_assert_receipt_or_stock(self):
        self.client,self.csrf = self.verified_client()
        self.ops=reverse("enterprise-trade-operations")
        self.pricing_case()
        self.material(1)
        for kind in ("purchase","receipt"):
            path=self.url(kind)
            body=dict(action="read",batch="Material",revision=self.order.revision,expected_rows="3",
                      pasted="物料编号\t数量\t单位\nM1\t5\t码\nM9\t7\t码",csrfmiddlewaretoken=self.csrf)
            self.assertEqual(self.client.post(path,body).status_code,302)
            self.order.refresh_from_db()
            page=self.client.get(path)
            self.assertFalse(self.order.steps.filter(kind__in=("payment","stock","payable")).exists())
            self.assertTrue(page.context.get("source_batches"),"Missing material source counts")
            summary,=page.context["source_batches"]
            self.assertEqual((summary["actual"],summary["expected"],summary["unmatched"]),(2,3,1))
            self.assertContains(page,"本单备料")
