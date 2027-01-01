"""Synthetic owner receipts using the real accounting forms and a verified Django test client."""
from datetime import timedelta
from decimal import Decimal
import re

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeAssignment
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_cash import forecast
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_turnover import months
from . import test_trade_incoming_integrity as incoming
from . import test_trade_refund_review as refunds


class AccountingDraftTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(incoming.IncomingIntegrityTests.setUpTestData.__func__)
    verified_client = incoming.IncomingIntegrityTests.verified_client
    order = incoming.IncomingIntegrityTests.order
    url = incoming.IncomingIntegrityTests.url
    receipt = incoming.IncomingIntegrityTests.receipt
    records = incoming.IncomingIntegrityTests.records
    released = refunds.RefundReviewTests.released
    refund = refunds.RefundReviewTests.refund

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a = self.order("CASH-A")
        self.b = self.order("CASH-B")

    def add(self, order, amount, ref, direction="客户到账"):
        response = self.client.post(self.url(order), self.receipt(
            revision=order.revision, direction=direction, amount=amount, receipt_total="", ref=ref))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        return order.steps.get(kind="payment", details__ref=ref)

    def review(self, order, **changes):
        return dict(action="cash_review", received_total="50", statement="Review-X", confirmed="on",
                    revision=order.revision, csrfmiddlewaretoken=self.csrf) | changes

    def test_old_confirmation_cannot_cover_same_total_new_rows(self):
        order = self.released("CASH-C")
        old = self.review(order)
        old_count = len(state(order)["pending_cash"])
        self.add(order, "1.125", "Correction", "客户退款")
        self.add(order, "1.125", "Received-again")
        before = self.records()
        response = self.client.post(self.url(order), old)
        self.assertContains(response, "本单已更新")
        self.assertEqual(self.records(), before)
        self.assertEqual(len(state(order)["pending_cash"]),old_count+2)
        self.assertEqual(state(order)["paid"],Decimal("50"))
        self.assertEqual(response.context["cash_review_form"]["statement"].value(), "Review-X")
        tag = re.search(r'<input[^>]*name="confirmed"[^>]*>',response.content.decode())[0]
        self.assertNotIn("checked",tag)
        self.assertContains(response, "请重新逐笔核对")
        self.assertFalse(response.context["cash_review_form"]["confirmed"].value())

    def test_stale_entry_does_not_silently_take_current_version(self):
        old = self.receipt(ref="Typed", amount="7.50", receipt_total="")
        self.add(self.a,"10","Other")
        before = self.records()
        response = self.client.post(self.url(self.a),old)
        self.assertContains(response,"本单已更新")
        self.assertEqual(self.records(),before)
        form = response.content.decode().split('id="step-form"',1)[1].split("</form>",1)[0]
        self.assertIn('value="Typed"',form)
        self.assertTrue(re.search(r'type="checkbox" name="revision" value="1" required',form))
        self.assertNotIn('type="hidden" name="revision"',form)
        self.assertContains(response,"原第 0 版")
        self.assertEqual(self.client.post(self.url(self.a),dict(old,revision="1")).status_code,302)
        self.assertEqual(state(self.a)["paid"],Decimal("17.50"))

    def test_review_correction_and_second_review_keep_old_decision(self):
        order = self.released("CASE")
        url = self.url(order)
        receipt = order.steps.get(kind="payment",details__ref="CASE-in")
        doc = reverse("enterprise-trade-operations")+f"?order={order.pk}&tab=documents&kind=payment"
        pasted = "银行流水号\t回款金额\t币种\nCASE-in\t100\tCNY"
        common = dict(revision=order.revision,csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(doc,dict(common,action="read",batch="CASE-evidence",pasted=pasted)).status_code,302)
        order.refresh_from_db()
        paper, = self.client.get(doc).context["pending"]
        self.assertEqual(paper["payment_id"],receipt.pk)
        check = dict(common,action="confirm",source=paper["pk"],revision=order.revision)
        self.assertEqual(self.client.post(doc,check).status_code,302)
        order.refresh_from_db()
        evidence = order.steps.get(kind="paper_check")
        snapshot = evidence.details
        self.assertEqual(snapshot["snapshot"]["payment_id"],receipt.pk)
        self.assertEqual(state(order)["paid"],50)
        self.assertEqual(len(state(order)["pending_cash"]),2)
        self.assertFalse(order.steps.filter(kind="cash_review").exists())
        before = self.records()
        self.assertContains(self.client.post(url,self.refund(order,"over","50.000001")),"退款超过累计实收")
        self.assertEqual(self.records(),before)
        bad = self.client.post(url,self.review(order,received_total="49"))
        self.assertContains(bad,"净额与登记结果不符")
        self.assertEqual(self.records(),before)
        self.assertFalse(bad.context["cash_review_form"]["confirmed"].value())
        pending = [r.pk for r in state(order)["pending_cash"]]
        self.assertEqual(self.client.post(url,self.review(order)).status_code,302)
        order.refresh_from_db()
        first = order.steps.get(kind="cash_review")
        self.assertEqual(first.details["payments"], pending)
        old = first.details
        release = order.steps.get(kind="release")
        returned = self.add(order,"0.125","refund-3","客户退款")
        credit = self.add(order,"0.125","credit-1")
        self.assertEqual(state(order)["paid"],Decimal("50"))
        self.assertEqual([r.pk for r in state(order)["pending_cash"]],[returned.pk,credit.pk])
        self.assertEqual(self.client.post(url,self.draft(order,"cash_review",statement="Review-Y")).status_code,302)
        form = self.client.get(url+"&resume_draft=cash_review&draft_version=1").context["cash_review_form"]
        agreed = self.review(order,statement=form["statement"].value(),draft_order=str(order.pk),draft_version="1")
        self.assertEqual(self.client.post(url,agreed).status_code,302)
        order.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual(first.details,old)
        second = order.steps.filter(kind="cash_review").last()
        self.assertEqual(second.details["payments"],[returned.pk,credit.pk])
        self.assertEqual(order.steps.get(kind="release").pk,release.pk)
        self.assertFalse(state(order)["pending_cash"])
        page = self.client.get(url)
        for text in ("Review-X","Review-Y"):
            self.assertContains(page,text)
        self.assertEqual(order.steps.filter(kind="cash_review").count(),2)
        evidence.refresh_from_db()
        self.assertEqual(evidence.details,snapshot)
        self.assertEqual(order.steps.get(kind="payment",details__ref="CASE-in").pk,receipt.pk)
        self.assertEqual(order.steps.filter(kind="payment").count(),5)

    def test_cash_receipt_pasted_evidence_and_correction(self):
        paid = self.add(self.a,"37.125","A-1")
        self.add(self.a,"62.875","A-2")
        doc = reverse("enterprise-trade-operations")+f"?order={self.a.pk}&tab=documents&kind=payment"
        def submit(**data):
            response = self.client.post(doc, dict(revision=self.a.revision,csrfmiddlewaretoken=self.csrf,**data))
            self.a.refresh_from_db()
            return response
        lines = "银行流水号\t回款金额\t币种\nA-1\t37.125\tCNY\nA-2\t62\tCNY\nA-1\t37.125\tCNY"
        self.assertEqual(submit(action="read",batch="Synthetic-list",pasted=lines).status_code,302)
        rows = {x["line"]:x for x in self.client.get(doc).context["pending"]}
        self.assertEqual(rows[2]["payment_id"],paid.pk)
        self.assertContains(submit(action="confirm",source=rows[3]["pk"]),"有未解决的问题")
        self.assertEqual(submit(action="confirm",source=rows[2]["pk"]).status_code,302)
        self.assertContains(self.client.get(doc),"同一单据号已核对")
        self.assertContains(submit(action="confirm",source=rows[2]["pk"]),"已经处理")
        self.assertEqual(submit(action="skip",source=rows[3]["pk"]).status_code,302)
        skipped = self.a.steps.filter(kind="paper_check").last().details
        self.assertEqual((skipped["source"],skipped["status"]),(rows[3]["pk"],"已跳过"))
        self.assertEqual(self.a.steps.filter(kind="payment").count(),2)
        self.add(self.a,"1.125","A-3","客户退款")
        self.assertEqual(state(self.a)["paid"],Decimal("98.875"))
        self.assertEqual(state(self.b)["paid"],0)

    def test_contract_and_unposted_other_order_do_not_increase_cash(self):
        today = timezone.localdate()
        self.assertEqual(self.a.steps.get(kind="contract").details["amount"],"100")
        self.assertEqual(months(self.owner,today,"CNY")["names"],[])
        self.add(self.a,"37.125","Part")
        posted = months(self.owner,today,"CNY")
        self.assertEqual(dict(posted["totals"])["收支净额"],"37.125")
        self.assertEqual(state(self.b)["paid"],0)
        self.add(self.a,"1.125","Correction","客户退款")
        self.assertEqual(Decimal(dict(months(self.owner,today,"CNY")["totals"])["收支净额"]),Decimal("36"))

    def test_missing_evidence_row_does_not_reconcile_the_other_receipt(self):
        first = self.add(self.a,"37.125","A-1")
        second = self.add(self.a,"62.875","A-2")
        doc = reverse("enterprise-trade-operations")+f"?order={self.a.pk}&tab=documents&kind=payment"
        post = dict(revision=self.a.revision,csrfmiddlewaretoken=self.csrf,action="read",batch="One-row",
                    pasted="银行流水号\t回款金额\t币种\nA-1\t37.125\tCNY")
        self.assertEqual(self.client.post(doc,post).status_code,302)
        self.a.refresh_from_db()
        row, = self.client.get(doc).context["pending"]
        self.assertEqual(row["payment_id"],first.pk)
        check = dict(action="confirm",source=row["pk"],revision=self.a.revision,csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(doc,check).status_code,302)
        decisions = self.a.steps.filter(kind="paper_check")
        self.assertEqual(decisions.get().details["snapshot"]["payment_id"],first.pk)
        self.assertFalse(decisions.filter(details__snapshot__payment_id=second.pk).exists())
        self.assertEqual(self.a.steps.filter(kind="payment").count(),2)
        self.assertEqual(state(self.a)["paid"],100)

    def test_midmonth_gap_separate_from_period_end(self):
        today = timezone.localdate()
        before = self.records()
        early = today + timedelta(days=2)
        report = forecast(self.owner,today,"CNY",Decimal("10"),[(early,Decimal("30"),"Synthetic")])
        self.assertEqual([p["horizon"] for p in report["periods"]],[30,60,90])
        for p in report["periods"]:
            self.assertEqual((p["low_day"],p["gap"],p["balance"]),(early,Decimal("20"),Decimal("180")))
        self.assertEqual(self.records(),before)

    def test_duplicate_expense_reference_is_not_another_payment(self):
        url = self.url(self.a)
        body = self.receipt(direction="实际支出",amount="30",ref="Slip-1",receipt_total="",
                            expense_type="装柜劳务",expense_lines="10 甲\n20 乙",expense_budget="25",
                            evidence="Synthetic",container_no="C-1")
        self.assertEqual(self.client.post(url,body).status_code,302)
        self.a.refresh_from_db()
        before = self.records()
        duplicate = self.client.post(url,dict(body,revision=self.a.revision,ref="slip-1"))
        self.assertContains(duplicate,"该流水号已登记")
        self.assertEqual(self.records(),before)
        self.assertEqual(self.a.steps.filter(kind="payment").count(),1)
        self.assertEqual(state(self.a)["paid"],0)

    def test_assistant_read_only_order_scope(self):
        self.add(self.a,"37.125","PRIVATE-EVIDENCE")
        other = self.order("PRIVATE-ORDER")
        other.owner = self.other_owner
        other.save(update_fields=["owner"])
        route = reverse("enterprise-assistant-records")
        header = {"HTTP_X_TRADELOOM_REVISION":ui_policy_snapshot(self.owner)["ui_revision"]}
        args = {"kind":"order","key":self.a.number}
        before = self.records()
        response = self.client.get(route,args,**header)
        self.assertEqual(response.status_code,200)
        row, = response.json()["orders"]
        self.assertEqual(row["number"],self.a.number)
        self.assertNotIn("paid",row)
        self.assertNotContains(response,"PRIVATE-EVIDENCE")
        self.assertEqual(self.client.get(route,dict(args,key=other.number),**header).json()["orders"],[])
        self.assertEqual(self.client.get(route,{"kind":"payment"},**header).status_code,400)
        self.assertEqual(self.client.get(route,args).status_code,403)
        self.assertEqual(self.client.post(route,dict(args,csrfmiddlewaretoken=self.csrf),**header).status_code,405)
        self.assertEqual(self.records(),before)

    def draft(self, order=None, kind="payment", version=0, **fields):
        order = order or self.a
        body = self.receipt(ref="Unposted-A", amount="", receipt_total="") if kind=="payment" else self.review(order)
        return dict(body,action="keep_"+kind,draft_version=str(version),draft_order=str(order.pk),revision=str(order.revision)) | fields

    def test_explicit_payment_draft_restore_conflict_and_real_save(self):
        url = self.url(self.a)
        before = self.records()
        form = self.client.get(url)
        self.assertContains(form,'value="keep_payment"')
        first = self.client.post(url,self.draft())
        self.assertEqual(first.status_code,302)
        listed = self.client.get(first.url)
        self.assertContains(listed,"草稿第 1 版")
        self.assertNotContains(listed,"Unposted-A")
        restored = self.client.get(url+"&resume_draft=payment&draft_version=1")
        self.assertEqual(restored.context["form"]["ref"].value(),"Unposted-A")
        self.assertContains(restored,"尚未登记")
        self.assertEqual(self.client.post(url,self.draft(version=1,ref="Revised-A",amount="20")).status_code,302)
        self.assertEqual(self.client.post(url,self.draft(version=1,ref="Old-A")).status_code,409)
        self.assertEqual(self.client.get(url+"&resume_draft=payment&draft_version=1").status_code,409)
        restored = self.client.get(url+"&resume_draft=payment&draft_version=2")
        self.assertEqual(restored.context["form"]["ref"].value(),"Revised-A")
        self.assertEqual(self.records(),before)
        old = self.receipt(ref="Old-A",amount="20",receipt_total="",draft_order=str(self.a.pk),draft_version="1")
        self.assertEqual(self.client.post(url,old).status_code,409)
        self.assertEqual(self.client.post(url,dict(old,draft_order=str(self.b.pk))).status_code,403)
        self.assertEqual(self.records(),before)
        self.assertEqual(self.client.post(url,dict(old,draft_version="2",ref="Revised-A")).status_code,302)
        self.a.refresh_from_db()
        self.assertEqual(self.client.get(url+"&resume_draft=payment&draft_version=2").status_code,409)
        self.assertEqual(self.a.steps.filter(kind="payment").count(),1)
        self.assertEqual(state(self.a)["paid"],Decimal("20"))

    def test_draft_scope_and_ambiguous_input(self):
        url=self.url(self.a)
        before=self.records()
        self.assertEqual(self.client.post(url,self.draft()).status_code,302)
        other, _=self.verified_client()
        link="&resume_draft=payment&draft_version=1"
        for client,path in [(other,url),(self.client,self.url(self.b))]:
            result=client.get(path+link)
            self.assertEqual(result.status_code,409)
            self.assertNotContains(result,"Unposted-A",status_code=409)
        peer,_=self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url+link).status_code,404)
        member=get_user_model().objects.create_user("ledger-operator")
        TradeAssignment.objects.create(order=self.a,member=member,duty="payment")
        staff=EmailVerifiedClient()
        staff.force_login(member)
        duty=reverse("enterprise-trade-tasks")+f"?order={self.a.pk}&tab=payment"
        self.assertNotContains(staff.get(duty),"keep_payment")
        self.assertEqual(staff.post(duty,self.draft()).status_code,403)
        for mutation in (dict(ref=["first","second"]),dict(draft_version=["0","1"]),
                         dict(draft_order=str(self.b.pk)),dict(unknown="ignored"),dict(currency="USD")):
            response=self.client.post(url,self.draft(version=1,**mutation))
            self.assertEqual(response.status_code,403)
        self.assertEqual(self.client.post(url,self.draft(version=1,revision="9")).status_code,409)
        self.assertEqual(self.client.get(url+link).context["form"]["ref"].value(),"Unposted-A")
        self.assertEqual(self.records(),before)

    def test_cash_review_draft_never_recalls_consent(self):
        order=self.released("DRAFT")
        url=self.url(order)
        before=self.records()
        page=self.client.get(url)
        self.assertContains(page,'value="keep_cash_review"')
        self.assertEqual(self.client.post(url,self.draft(order,"cash_review")).status_code,302)
        restored=self.client.get(url+"&resume_draft=cash_review&draft_version=1")
        draft=restored.context["cash_review_form"]
        self.assertEqual(draft["statement"].value(),"Review-X")
        self.assertFalse(draft["confirmed"].value())
        self.assertFalse(re.search(r'<input[^>]*name="confirmed"[^>]*checked',restored.content.decode()))
        self.assertEqual(self.records(),before)
        old = self.review(order,draft_order=str(order.pk),draft_version="0")
        self.assertEqual(self.client.post(url,old).status_code,409)
        self.assertEqual(self.records(),before)
        self.add(order,"0.125","change","客户退款")
        stale=self.client.get(url+"&resume_draft=cash_review&draft_version=1")
        self.assertEqual(stale.status_code,409)
        self.assertNotContains(stale,"Review-X",status_code=409)
        self.assertFalse(order.steps.filter(kind="cash_review").exists())
