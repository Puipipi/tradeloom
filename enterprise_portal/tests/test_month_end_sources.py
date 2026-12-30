"""Month-end readback through the regular owner, assigned member and monthly download views."""
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_wages import totals, wage_lines
from . import test_trade_incoming_integrity as incoming


class MonthEndSources(EmailVerifiedTestCase):
    base = incoming.IncomingIntegrityTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    order = base.order
    url = base.url
    records = base.records

    def setUp(self):
        super().setUp()
        self.assertFalse(self.owner.is_superuser or self.owner.is_staff)
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.ops = reverse("enterprise-trade-operations")
        self.later = timezone.localdate().replace(day=1)
        self.earlier = self.later - timedelta(days=1)
        self.month = str(self.earlier)[:7]
        self.next_month = str(self.later)[:7]

    def row(self, order, kind, *, date=None, **details):
        return order.steps.create(kind=kind, actor=order.owner,
                                  details=dict(day=str(date or self.earlier), **details))

    def cash(self, order, ref, amount, direction="客户到账", **changes):
        return self.row(order, "payment", direction=direction, amount=amount, ref=ref, note="Fixture", **changes)

    def export(self, month, rates=False):
        args = dict(month=month, csrfmiddlewaretoken=self.csrf)
        if rates:
            args["include_rates"] = "on"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            direct, packed = root / "direct.xlsx", root / "packed.xlsx"
            for action, dest in (("month_book", direct), ("month_evidence", root / "bundle.zip")):
                response = self.client.post(self.shipping, dict(args, action=action))
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                dest.write_bytes(b"".join(response.streaming_content) if response.streaming else response.content)
            with ZipFile(root / "bundle.zip") as pack:
                name = f"tradeloom-{month}.xlsx"
                self.assertCountEqual(pack.namelist(), ["index.txt", name])
                index = pack.read("index.txt").decode("utf-8-sig")
                packed.write_bytes(pack.read(name))
            outputs = []
            for path in (direct, packed):
                book = load_workbook(path, data_only=False)
                values = {sheet.title: list(sheet.values)[1:] for sheet in book}
                links = {}
                for sheet in book:
                    for row in sheet:
                        for cell in row:
                            self.assertNotEqual(cell.data_type, "f")
                            if cell.hyperlink:
                                self.assertEqual((sheet.title, cell.column), ("核对说明", 7))
                                self.assertIsNone(cell.hyperlink.target)
                                links[cell.row] = cell.hyperlink.location
                book.close()
                outputs.append((values, links))
            self.assertEqual(outputs[0], outputs[1])
        return (*outputs[0], index)

    def source_links(self, values, links):
        expected = {}
        for pos, row in enumerate(values["核对说明"], 2):
            if row[1] in ("人工核对", "资料缺项"):
                sheet, number = row[5:7]
                original = values[sheet][number - 2]
                self.assertEqual(original[:2], (row[3], row[4]))
                expected[pos] = f"'{sheet}'!A{number}"
        self.assertTrue(expected)
        self.observed.update(expected=len(expected), linked=len(links))
        self.assertEqual(links, expected, "source target missing")

    def test_shared_receipt_two_instalments_pending_refund_and_internal_review(self):
        a, b, usd = self.order("A"), self.order("B"), self.order("U", "USD")
        self.cash(a, "Shared", "37.125", receipt_total="100")
        self.cash(b, "Shared", "62.875", receipt_total="100")
        self.cash(a, "Further", "62.875")
        self.cash(usd, "Foreign", "24")
        a.steps.create(actor=self.owner, kind="release", details={"paid_at_release":"100"})
        refund = self.cash(a, "Adjustment", "1.125", "客户退款", date=self.later)
        before = self.records()
        previous, _, _ = self.export(self.month)
        current, _, index = self.export(self.next_month)
        self.assertEqual(previous["按币种汇总"], [(self.month, "CNY", 162.875, 0, 0, 162.875),
                                                 (self.month, "USD", 24, 0, 0, 24)])
        self.assertEqual(current["按币种汇总"], [(self.next_month, "CNY", 0, 1.125, 0, -1.125)])
        split = [r[4] for r in previous["收支流水"] if r[5] == "Shared"]
        self.assertEqual((len(split), sum(split)), (2, 100))
        self.assertIn("收支流水 第 2 行　未附", index)
        self.assertEqual(current["收支流水"][0][1:6], ("A", "CNY", "客户退款", 1.125, "Adjustment"))
        for code, expected in (("CNY", ["162.875", "-1.125"]), ("USD", ["24", "0"])):
            report = self.client.get(self.ops + "?report=turnover&currency=" + code).context["turnover"]
            self.assertEqual([point["amounts"][-1] for point in report["series"][-2:]], expected)
        page = self.client.get(self.url(a))
        self.assertEqual(page.context["paid"], Decimal("98.875"))
        self.assertEqual(page.context["order_review"]["cash"], Decimal("98.875"))
        self.assertEqual([r.pk for r in page.context["pending_cash"]], [refund.pk])
        self.assertContains(page, f'id="order-entry-{refund.pk}"', count=1)
        release = self.client.get(self.url(a).replace("tab=payment", "tab=release"))
        self.assertContains(release, "1 笔待核对")
        def panel(response):
            return response.content.decode().split('id="cash_review"', 1)[1].split("</details>", 1)[0]
        local = f'href="#order-entry-{refund.pk}"' in panel(page)
        target = self.url(a).split("?", 1)[1].replace("&", "&amp;")
        remote = f'href="?{target}#order-entry-{refund.pk}"' in panel(release)
        self.assertEqual(before, self.records())
        # Historical internal review status only. No signature, external evidence or bank action.
        a.steps.create(kind="cash_review", actor=self.owner, details={
            "payments":[refund.pk], "balance":"1.125", "received_total":"98.875"})
        reviewed = self.records()
        again = self.client.get(self.url(a))
        self.assertFalse(again.context["pending_cash"])
        self.assertContains(again, "0 笔待核对")
        self.assertEqual(again.context["paid"], page.context["paid"])
        self.assertEqual(current, self.export(self.next_month)[0])
        self.assertEqual(reviewed, self.records())
        self.observed = dict(previous=previous["按币种汇总"], adjustment=current["按币种汇总"],
                             net_a=str(again.context["paid"]), expected=2, linked=int(local)+int(remote))
        self.assertTrue(local and remote, "source target missing")

    def test_unattached_receipt_and_shipment_review_link_only_to_their_original_rows(self):
        a, b = self.order("A"), self.order("B", "USD")
        self.cash(a, "SOURCE", "11")
        self.cash(b, "=1+1", "4", "实际支出", expense_type="货代", expense_budget="5")
        self.row(a, "ship", stage="已报关", note=" ")
        self.cash(b, "Next", "7", date=self.later)
        other = TradeOrder.objects.create(owner=self.other_owner, number="Private", customer="Same",
                                          currency="USD", due=self.later)
        self.cash(other, "Hidden", "999")
        before = self.records()
        values, links, index = self.export(self.month)
        self.assertEqual(values["收支流水"][1][5], "=1+1")
        self.assertEqual(values["按币种汇总"], [(self.month,"CNY",11,0,0,11),(self.month,"USD",0,0,4,-4)])
        self.assertNotIn("Hidden", str(values))
        self.assertNotIn("Next", str(values))
        self.assertIn("收支流水 第 3 行　未附　未找到同号原件", index)
        self.assertIn("出运凭证索引 第 2 行（报关单）　未附　未填编号", index)
        self.assertContains(self.client.get(self.url(b)), "待核对凭证位置")
        self.assertEqual(before, self.records())
        self.observed = dict(ledger_row=3, shipping_row=2, missing_original=True)
        self.source_links(values, links)

    def test_next_month_rate_correction_stays_in_production_month_and_out_of_cash(self):
        a = self.order("Labour")
        plan = self.row(a, "plan", item="A", process="Work")
        reports = [self.row(a, "report", plan=str(plan.pk), operator="Team", hours="2", good=9, bad=1)
                   for _ in range(2)]
        args = dict(report_id=str(reports[0].pk), payee="Team", shift="Day", method="按人时", quantity="2")
        self.row(a, "work_rate", wage_rate="10", amount="20", **args)
        initial = self.export(self.month, rates=True)[0]
        self.assertEqual(initial["工钱核对"][0][11], 20)
        last = self.row(a, "work_rate", date=self.later, wage_rate="15", amount="30", **args)
        before = self.records()
        previous, links, _ = self.export(self.month, rates=True)
        current = self.export(self.next_month, rates=True)[0]
        self.assertEqual([r[5] for r in previous["工钱核对"]], ["已核算", "待核对"])
        self.assertEqual(previous["工钱核对"][0][11:], (30, str(last.pk)))
        self.assertEqual(current["工钱核对"], [])
        self.assertEqual(previous["按币种汇总"], [])
        self.assertEqual(totals(wage_lines(a))["subtotal"], 30)
        wage = self.client.get(self.ops + f"?order={a.pk}&tab=report&wages=1")
        self.assertEqual((wage.context["subtotal"], wage.context["remaining"]), (30, 1))
        self.assertContains(wage, "本单工钱核对")
        plain, hidden, _ = self.export(self.month)
        self.assertNotIn("工钱核对", plain)
        self.assertEqual(hidden, {})
        self.assertEqual(before, self.records())
        self.observed = dict(original=20, corrected=30, pending=1, cash=None)
        self.source_links(previous, links)

    def test_no_dead_link_when_invalid_history_withholds_the_order_entry_anchor(self):
        a = self.order("Invalid")
        self.cash(a, "In", "100")
        a.steps.create(actor=self.owner, kind="release", details={"paid_at_release":"100"})
        self.cash(a, "Bad", "NaN", "实际支出")
        pending = self.cash(a, "Still pending", "1", "客户退款")
        before = self.records()
        for tab in ("payment", "release"):
            page = self.client.get(self.url(a).replace("tab=payment", "tab=" + tab))
            self.assertTrue(page.context["payment_issue"])
            self.assertContains(page, f"记录号 {pending.pk}")
            self.assertNotContains(page, f'id="order-entry-{pending.pk}"')
            self.assertNotContains(page, f'#order-entry-{pending.pk}')
        self.assertEqual(before, self.records())

    def test_staff_assignment_and_owner_access_do_not_confer_export_rights_after_withdrawal(self):
        a = self.order("Own")
        self.cash(a, "OwnerOnly", "50")
        member = get_user_model().objects.create_user(username="fixture-member")
        assignment = TradeAssignment.objects.create(order=a, member=member, duty="payment")
        worker = EmailVerifiedClient()
        worker.force_login(member)
        task = reverse("enterprise-trade-tasks") + f"?order={a.pk}&tab=payment"
        member_page = worker.get(task)
        self.assertEqual(member_page.status_code, 200)
        self.assertNotContains(member_page, "month_evidence")
        self.assertNotContains(member_page, "OwnerOnly")
        self.assertEqual(worker.get(self.url(a)).status_code, 403)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url(a)).status_code, 404)
        before = self.records()
        self.assertTrue(self.export(self.month)[0]["收支流水"])
        assignment.delete()
        self.assertEqual(worker.get(task).status_code, 403)
        self.owner.groups.clear()
        self.assertEqual(self.client.get(self.url(a)).status_code, 403)
        for action in ("month_book", "month_evidence"):
            fields = dict(action=action, month=self.month, csrfmiddlewaretoken=self.csrf)
            for client in (worker, self.client):
                self.assertEqual(client.post(self.shipping, fields).status_code, 403)
        self.assertEqual(before, self.records())
        self.observed = dict(member_before=200, member_after=403, revoked_owner=403)
