"""Freight evidence belongs to an unambiguous order and entry. Synthetic inputs only."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.models import TradeAssignment
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_freight_reconcile as previous


class FreightAttributionTests(EmailVerifiedTestCase):
    fixture = previous.FreightReconcileTests
    base = fixture.base
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    verified_client, signed, row = fixture.verified_client, fixture.signed, fixture.row
    entry, file, step_url = fixture.entry, fixture.file, fixture.step_url
    post, pack, snapshot = fixture.post, fixture.pack, fixture.snapshot
    read, report = fixture.read, fixture.report
    original, different, marker = fixture.original, fixture.different, fixture.marker
    ambiguous = "货代流水或收付款原件的编号写法不一致"

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.shipping = reverse("enterprise-trade-shipping")
        self.fields = dict(action="month_evidence", month="2026-03", csrfmiddlewaretoken=self.csrf)
        self.a, self.b = self.signed("A"), self.signed("B")

    def register(self, order, ref, amount, container="Box"):
        self.order = order
        data = dict(direction="实际支出", day="2026-03-16", amount=str(amount), note="Fixture",
                    expense_type="货代", evidence="Voucher-index", container_no=container, ref=ref,
                    revision=order.revision, csrfmiddlewaretoken=self.csrf)
        page = self.client.post(self.step_url("payment"), data)
        self.assertEqual(page.status_code, 302, page.context and page.context["form"].errors)
        order.refresh_from_db()

    def shared(self):
        for order, ref, amount in ((self.a, "F-10", 4), (self.b, "F-B", 6)):
            self.register(order, ref, amount)
            self.file(order, ref, self.original)

    def test_reupload_or_renaming_a_file_alone_never_creates_an_expense(self):
        self.shared()
        before = self.snapshot()
        url = self.ops + f"?order={self.a.pk}&tab=documents"
        data = dict(action="file_original", csrfmiddlewaretoken=self.csrf, revision=self.a.revision,
                    category="收付款", reference="F-10", confirm_file="on",
                    attachment=SimpleUploadedFile("again.pdf", self.original))
        self.assertContains(self.client.post(url, data), "文件内容与上次相同")
        self.assertEqual(before, self.snapshot())
        self.file(self.a, "F-OTHER", self.original)
        self.assertEqual(self.a.steps.filter(kind="payment").count(), 1)
        _, index, book = self.report()
        self.assertIn("2 单，2 笔，本月登记合计 10 USD", index)
        self.assertNotIn("同单同额", index)
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))

    def test_changed_reference_retry_and_real_shares_keep_their_actual_ledger_rows(self):
        self.shared()
        self.register(self.a, "F-RETRY", 4)
        self.file(self.a, "F-RETRY", self.original)
        _, index, book = self.report()
        rows = [(r[1], r[4], r[5]) for r in list(book["收支流水"].values)[1:]]
        self.assertEqual(rows, [("A", 4, "F-10"), ("A", 4, "F-RETRY"), ("B", 6, "F-B")])
        self.assertIn("2 单，3 笔，本月登记合计 14 USD", index)
        warning, = [line for line in index.splitlines() if "同单同额" in line]
        self.assertIn("第 2 行", warning)
        self.assertIn("第 3 行", warning)
        self.assertNotIn("第 4 行", warning)
        self.assertIn("请核对是否重复登记", warning)
        self.assertEqual([self.read(o)[0]["cash"] for o in (self.a, self.b)], [-8, -6])

    def test_renamed_retry_with_conflicting_original_does_not_reuse_earlier_bytes(self):
        self.shared()
        self.register(self.a, "F-RETRY", 4)
        self.file(self.a, "F-RETRY", self.original)
        self.file(self.a, "f-retry", self.different)
        archive, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (14, -14))
        self.assertIn("收支流水 第 3 行　未附　" + self.ambiguous, index,
                      "ambiguous retry attributed to stale original")
        self.assertIn("2 单，2 笔，本月登记合计 10 USD", index)
        self.assertIn("共附 2 份，未附 1 条", index)
        self.assertNotIn("同单同额", index)
        self.assertNotIn("originals/0003.pdf", archive.namelist())
        self.assertEqual(archive.read("originals/0002.pdf"), self.original)

    def test_alias_must_not_fabricate_a_cross_order_file_match(self):
        self.shared()
        self.file(self.b, "f-b", self.different)
        archive, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))
        self.assertNotIn(self.marker, index, "unresolved B file grouped with A")
        self.assertIn("收支流水 第 3 行　未附　" + self.ambiguous, index)
        self.assertIn("共附 1 份，未附 1 条", index)
        self.assertNotIn("originals/0002.pdf", archive.namelist())
        self.assertEqual(archive.read("originals/0001.pdf"), self.original)

    def test_other_month_movement_with_equivalent_spelling_prevents_exact_attribution(self):
        # Historical imports may predate the current same-order reference check.
        self.row(self.a, 9, " strasse-9 ", day="2026-02-28")
        self.entry(self.a, 4, "Straße-9")
        self.entry(self.b, 6, "B")
        archive, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))
        self.assertIn("收支流水 第 2 行　未附　" + self.ambiguous, index,
                      "equivalent historical movement ignored")
        self.assertNotIn(self.marker, index)
        self.assertNotIn("originals/0002.pdf", archive.namelist())
        self.assertNotIn("strasse-9", index)

    def test_missing_latest_alias_cannot_restore_an_older_exact_file(self):
        self.shared()
        self.a.steps.create(actor=self.owner, kind="attachment", details={
            "category": "收付款", "reference": "f-10", "edition": 1, "filename": "unavailable.pdf"})
        _, index, _ = self.report()
        self.assertIn("收支流水 第 2 行　未附　" + self.ambiguous, index,
                      "missing competing original revived earlier file")
        self.assertNotIn(self.marker, index)
        self.assertIn("共附 1 份，未附 1 条", index)

    def test_missing_exact_number_never_selects_a_similarly_named_file(self):
        self.row(self.a, 4, "Freight-X")
        self.file(self.a, "freight-x", self.original)
        archive, index, _ = self.report()
        self.assertIn("共附 0 份，未附 1 条", index)
        self.assertFalse(any(n.startswith("originals/") for n in archive.namelist()))

    def test_separate_shipments_repeated_amounts_and_unrelated_aliases_stay_independent(self):
        for ref, label, raw in (("F-A", "box-1", self.original), ("F-A2", "box-2", self.different)):
            self.register(self.a, ref, 4, label)
            self.file(self.a, ref, raw)
        self.file(self.a, "f-a", self.different, "销售合同")
        self.file(self.b, "f-a", self.different)
        self.entry(self.signed("Peer", self.other_owner), 4, "f-a")
        self.file(self.a, "F-A2", self.original)
        self.file(self.a, "F-A2", self.different)
        archive, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (8, -8))
        self.assertIn("共附 2 份，未附 0 条", index)
        self.assertIn("第 3 版", index)
        self.assertEqual([archive.read(f"originals/{i:04}.pdf") for i in (1, 2)], [self.original, self.different])
        self.assertNotIn(self.marker, index)
        self.assertNotIn(self.ambiguous, index)

    def test_unfinished_reference_scan_withholds_freight_only(self):
        self.entry(self.a, 4, "A")
        self.row(self.a, 1, "Older", day="2026-01-01")
        self.entry(self.b, 6, "B", expense_type="工资", raw=self.different)
        with patch("enterprise_portal.trade_month_evidence.MAX_ROWS", 2):
            archive, index, book = self.report()
        self.assertEqual(list(book["按币种汇总"].values)[1][4:], (10, -10))
        self.assertIn("货代编号核对超出范围", index)
        self.assertIn("共附 1 份，未附 1 条", index)
        self.assertEqual(archive.read("originals/0001.pdf"), self.different)

    def test_operator_and_peer_cannot_export_the_owners_freight(self):
        self.shared()
        worker = get_user_model().objects.create_user(username="freight-test-member")
        TradeAssignment.objects.create(order=self.a, member=worker, duty="payment")
        staff = EmailVerifiedClient()
        staff.force_login(worker)
        task = reverse("enterprise-trade-tasks") + f"?order={self.a.pk}&tab=payment"
        before = self.snapshot()
        page = staff.get(task)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("order_review", page.context)
        self.assertNotContains(page, "month_evidence")
        peer, _ = self.verified_client(self.other_owner)
        self.order = self.a
        self.assertEqual(peer.get(self.step_url("payment")).status_code, 404)
        for action in ("month_book", "month_evidence"):
            self.assertEqual(staff.post(self.shipping, {"action": action, "month": "2026-03"}).status_code, 403)
        self.assertEqual(before, self.snapshot())
        self.assertIn("2 单，2 笔", self.report()[1])

    def test_assistant_summary_and_preview_are_not_confirmation(self):
        url = reverse("enterprise-assistant-records")
        header = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        args = {"kind": "order", "key": self.a.number}
        self.order = self.a
        def inspect():
            before = self.snapshot()
            preview = self.client.get(self.step_url("payment"))
            self.assertContains(preview, "expense-preview.js")
            response = self.client.get(url, args, **header)
            self.assertEqual(response.status_code, 200)
            row, = response.json()["orders"]
            self.assertEqual(row["number"], self.a.number)
            self.assertFalse({"paid", "expenses", "cash", "evidence"} & row.keys())
            self.assertNotContains(response, "Freight-Private")
            self.assertEqual(self.client.post(url, dict(args, csrfmiddlewaretoken=self.csrf), **header).status_code, 405)
            self.assertEqual(self.snapshot(), before)
        inspect()
        self.assertFalse(self.a.steps.filter(kind="payment").exists())
        self.register(self.a, "Freight-Private", 4)
        self.file(self.a, "Freight-Private", self.original)
        inspect()
        self.assertEqual(self.a.steps.filter(kind="payment").count(), 1)
        self.assertEqual(self.read(self.a)[0]["cash"], -4)
        self.assertIn("共附 1 份，未附 0 条", self.report()[1])
