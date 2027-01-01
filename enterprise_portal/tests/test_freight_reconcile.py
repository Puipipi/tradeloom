"""M8-06 and M8-08. Synthetic freight entries, byte fixtures and owner-only downloads."""
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import OrderAttachment, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_order_review_freight_basis as basis
from . import test_month_evidence as archive


class FreightReconcileTests(EmailVerifiedTestCase):
    base = basis.FreightBasisTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url, signed, row, read = base.step_url, base.signed, base.row, base.read
    file, pack, post = archive.MonthEvidenceTests.file, archive.MonthEvidenceTests.pack, archive.MonthEvidenceTests.post
    original = b"%PDF-1.5\nSYNTHETIC-A\n%%EOF"
    different = b"%PDF-1.5\nSYNTHETIC-B\n%%EOF"
    marker = "货代凭证文件内容相同"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.shipping = reverse("enterprise-trade-shipping")
        self.fields = dict(action="month_evidence", month="2026-03", csrfmiddlewaretoken=self.csrf)
        self.a, self.b = self.signed("A"), self.signed("B")

    def entry(self, order, amount, ref="F-10", *, raw=None, **kwargs):
        row = self.row(order, amount, ref, **kwargs)
        self.file(order, ref, self.original if raw is None else raw)
        return row

    def snapshot(self):
        return self.base.snapshot(self), list(OrderAttachment.objects.order_by("step_id").values_list("step_id", "content"))

    def report(self):
        before = self.snapshot()
        archive_file, index = self.pack()
        book = load_workbook(BytesIO(archive_file.read("tradeloom-2026-03.xlsx")))
        self.addCleanup(book.close)
        direct = load_workbook(BytesIO(self.post(action="month_book").content))
        self.addCleanup(direct.close)
        for sheet in direct:
            self.assertEqual(list(sheet.values), list(book[sheet.title].values))
        self.assertEqual(book.sheetnames, direct.sheetnames)
        self.assertEqual(before, self.snapshot())
        self.assertNotIn("Voucher-index", index)
        self.assertNotIn("SYNTHETIC-", index)
        return archive_file, index, book

    def test_shared_document_has_two_order_shares_without_duplicate_verdict(self):
        first = self.entry(self.a, 4, "F-A", expense_budget="5", expense_lines="1 拖车\n3 货代")
        second = self.entry(self.b, 6, "F-B", expense_lines="6 货代")
        before = self.snapshot()
        for order, row, other, paid in ((self.a, first, second, 4), (self.b, second, first, 6)):
            review, html = self.read(order)
            self.assertEqual((review["cash"], len(review["expenses"])), (-paid, 1))
            self.assertIn(f"#order-entry-{row.pk}", html)
            self.assertNotIn(f"#order-entry-{other.pk}", html)
            self.assertIn("仅凭相同编号无法判断是否重复分摊", html)
        data, index, book = self.report()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))
        self.assertEqual(list(book["支出预算核对"].values)[1][3:10], (2, 10, 1, 6, 4, 5, -1))
        self.assertEqual([data.read(f"originals/{i:04}.pdf") for i in (1, 2)], [self.original]*2)
        self.assertTrue(self.marker in index, "No link between the two matching filed originals")
        self.assertIn("2 单，2 笔，本月登记合计 10 USD", index)
        self.assertIn("收支流水 第 2 行（4 USD）", index)
        self.assertIn("收支流水 第 3 行（6 USD）", index)
        self.assertIn("整票金额", index)
        self.assertNotIn("同单同额", index)

    def test_exact_reference_denied_and_changed_reference_retry_stays_visible(self):
        def submit(order, ref, amount):
            self.order = order
            data = dict(direction="实际支出", day="2026-03-16", amount=str(amount), note="Fixture",
                        expense_type="货代", evidence="Voucher-index", container_no="Box", ref=ref,
                        revision=order.revision, csrfmiddlewaretoken=self.csrf)
            page = self.client.post(self.step_url("payment"), data)
            order.refresh_from_db()
            return page

        def record(order, ref, amount):
            page = submit(order, ref, amount)
            self.assertEqual(page.status_code, 302, page.context and page.context["form"].errors)
            self.file(order, ref, self.original)

        record(self.a, "F-10", 4)
        before = self.snapshot()
        for ref in ("F-10", "f-10"):
            self.assertContains(submit(self.a, ref, 4), "该流水号已登记")
        self.assertContains(submit(self.b, "F-10", 6), "只有从首笔就注明整笔金额的客户到账可以分给多单")
        self.assertEqual(before, self.snapshot())
        record(self.b, "F-B", 6)
        record(self.a, "F-RETRY", 4)
        data, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (14, -14))
        self.assertEqual([r[5] for r in list(book["收支流水"].values)[1:]], ["F-10", "F-RETRY", "F-B"])
        self.assertEqual(len([n for n in data.namelist() if n.startswith("originals/")]), 3)
        self.assertTrue("同单同额、编号不同" in index, "No changed-reference retry cue")
        self.assertIn("2 单，3 笔，本月登记合计 14 USD", index)
        retry, = [line for line in index.splitlines() if "同单同额" in line]
        self.assertIn("第 2 行", retry)
        self.assertIn("第 3 行", retry)
        self.assertNotIn("第 4 行", retry)
        self.assertIn("请核对是否重复", retry)
        self.assertEqual(self.read(self.a)[0]["cash"], -8)

    def test_equal_whole_amounts_across_orders_do_not_certify_a_duplicate(self):
        for order in (self.a, self.b):
            self.entry(order, 10, expense_budget="10")
        _, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (20, -20))
        self.assertTrue("2 单，2 笔，本月登记合计 20 USD" in index, "No aggregate for comparison with the external total")
        self.assertIn("请核对各单份额与整票金额", index)
        self.assertNotIn("同单同额", index)
        self.assertNotIn("已重复", index)

    def test_conflicting_breakdown_points_only_to_its_existing_ledger_row(self):
        self.order = self.a
        fields = dict(direction="实际支出", day="2026-03-16", amount="4", ref="OLD", note="Fixture",
                      expense_type="货代", expense_lines="1 拖车\n2 货代",
                      revision=self.a.revision, csrfmiddlewaretoken=self.csrf)
        before = self.snapshot()
        self.assertContains(self.client.post(self.step_url("payment"), fields), "分项合计 3，与流水金额不一致")
        self.assertEqual(before, self.snapshot())
        self.entry(self.a, 4, "OLD", expense_lines=fields["expense_lines"])
        self.entry(self.b, 6, expense_lines="1 拖车\n5 货代")
        _, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))
        flags = [row for row in book["核对说明"].iter_rows() if row[1].value == "人工核对"
                 and "分项合计 3，与流水金额不一致" in row[2].value]
        self.assertEqual(len(flags), 1, "Saved freight breakdown conflict missing from review notes")
        self.assertIn("本笔登记金额 4", flags[0][2].value)
        self.assertEqual(tuple(c.value for c in flags[0][4:8]), ("A", "收支流水", 2, "USD"))
        self.assertEqual(flags[0][6].hyperlink.location, "'收支流水'!A2")
        self.assertIn(self.marker, index)

    def test_same_order_other_amount_and_equal_amount_other_file_stay_distinct(self):
        self.entry(self.a, "4.125", "A1")
        self.entry(self.a, "5.875", "A2")
        self.entry(self.a, "4.125", "A3", raw=self.different)
        _, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (14.125, -14.125))
        self.assertTrue("1 单，2 笔，本月登记合计 10 USD" in index, "Distinct files and amounts were not scoped")
        self.assertIn("第 2 行（4.125 USD）", index)
        self.assertIn("第 3 行（5.875 USD）", index)
        self.assertNotIn("第 4 行（4.125 USD）", index)
        self.assertNotIn("同单同额", index)

    def test_changed_file_same_labels_owner_and_month_scope(self):
        self.entry(self.a, 4)
        self.entry(self.b, 4)
        self.file(self.b, "F-10", self.different)
        self.entry(self.signed("C", self.other_owner), 4)
        self.entry(self.signed("D"), 4, day="2026-04-01")
        self.row(self.signed("E"), 4)  # text-only location
        data, index, book = self.report()
        self.assertEqual(data.read("originals/0002.pdf"), self.different)
        self.assertIn("第 2 版", index)
        self.assertIn("共附 2 份，未附 1 条", index)
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (12, -12))
        self.assertNotIn(self.marker, index)

    def test_nonfreight_unconfirmed_and_other_currency_are_not_one_group(self):
        self.entry(self.a, 4)
        self.entry(self.b, 4, expense_type="工资")
        self.entry(self.signed("C"), "NaN")
        euro = self.signed("E")
        TradeOrder.objects.filter(pk=euro.pk).update(currency="EUR")
        euro.refresh_from_db()
        self.entry(euro, 4)
        self.entry(self.signed("F"), 4, direction="客户到账", expense_type="货代")
        _, index, book = self.report()
        self.assertNotIn(self.marker, index)
        self.assertEqual({(r[1], r[4]) for r in list(book["按币种汇总"].values)[1:]}, {("USD", 8), ("EUR", 4)})

    def test_ambiguous_reference_and_missing_latest_never_reuse_an_older_file(self):
        self.entry(self.a, 4)
        self.entry(self.b, 6)
        self.row(self.b, 6, day="2026-02-28")
        c = self.signed("C")
        self.entry(c, 4)
        c.steps.create(actor=self.owner, kind="attachment", details={
            "category": "收付款", "reference": "F-10", "edition": 2, "filename": "latest.pdf"})
        _, index, _ = self.report()
        self.assertIn("本单同号记录不唯一", index)
        self.assertIn("最新版原件缺失", index)
        self.assertIn("共附 1 份，未附 2 条", index)
        self.assertNotIn(self.marker, index)
