"""One synthetic correction across rendered payment, evidence and review forms."""
from decimal import Decimal
from html import unescape
import re
from urllib.parse import urljoin

from django.urls import reverse
from django.utils.html import strip_tags

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_accounting_draft_review as prior


class AccountingReturnTests(EmailVerifiedTestCase):
    base = prior.AccountingDraftTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client, order, url = base.verified_client, base.order, base.url
    receipt, records, released, refund = base.receipt, base.records, base.released, base.refund
    add, draft, review = base.add, base.draft, base.review

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.shipping = reverse("enterprise-trade-shipping")
        self.a = self.released("CORR-A")
        self.b = self.order("CORR-B")
        self.route = self.url(self.a)

    def restore(self, kind, version):
        page = self.client.get(self.route)
        links = re.findall(r'href="([^"]+)"',page.content.decode())
        path, = [urljoin(self.route,unescape(href)).split("#")[0] for href in links
                 if f"resume_draft={kind}&" in href and f"draft_version={version}#" in href]
        result = self.client.get(path)
        self.assertEqual(result.status_code,200)
        return path,result

    def submit(self, path, response, kind, **changes):
        # Use the revision, order, draft version and values actually returned by the form.
        form = response.context["form" if kind=="payment" else "cash_review_form"]
        html = response.content.decode()
        selector = 'id="step-form"' if kind=="payment" else 'id="cash_review"'
        block = html.split(selector,1)[1].split("</form>",1)[0]
        data = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"',block))
        for name in ("revision","draft_order","draft_version","csrfmiddlewaretoken"):
            self.assertIn(name,data)
        for field in form:
            if field.name!="confirmed" and field.value() is not None:
                data[field.name]=field.value()
        if kind=="cash_review":
            data["action"]="cash_review"
        return self.client.post(path,data|changes)

    def evidence(self, order, receipt, batch):
        doc = reverse("enterprise-trade-operations")+f"?order={order.pk}&tab=documents&kind=payment"
        def post(**values):
            result=self.client.post(doc,dict(values,revision=order.revision,csrfmiddlewaretoken=self.csrf))
            order.refresh_from_db()
            self.assertEqual(result.status_code,302)
        ref=receipt.details["ref"]
        amount=receipt.details["amount"]
        post(action="read",batch=batch,pasted=f"银行流水号\t回款金额\t币种\n{ref}\t{amount}\tCNY")
        line,=self.client.get(doc).context["pending"]
        self.assertEqual(line["payment_id"],receipt.pk)
        post(action="confirm",source=line["pk"])
        decision=order.steps.get(kind="paper_check", details__source=line["pk"])
        self.assertEqual(decision.details["snapshot"]["payment_id"],receipt.pk)
        self.assertEqual(decision.order_id,receipt.order_id)
        checked = self.client.get(doc)
        line, = [r for r in checked.context["checked"] if r["batch"]==batch]
        self.assertEqual((line["payment_id"],line["status"]),(receipt.pk,"已核对"))
        self.assertContains(checked,order.number)
        self.assertContains(checked,ref)
        return decision

    def start(self,ref="Extra-A"):
        draft=self.draft(self.a,ref=ref,amount="5.125",receipt_total="13.75")
        self.assertEqual(self.client.post(self.route,draft).status_code,302)
        return self.restore("payment",1)

    def test_correction_evidence_review_and_clean_reopen(self):
        order=self.a
        original=order.steps.get(kind="payment",details__ref="CORR-A-in")
        proof=self.evidence(order,original,"Original")
        frozen=proof.details
        self.assertEqual(self.client.post(self.route,self.review(order,statement="Decision-1")).status_code,302)
        order.refresh_from_db()
        first=order.steps.get(kind="cash_review")
        decision=first.details
        release=order.steps.get(kind="release")
        before=self.records()
        path,page=self.start()
        invalid=self.submit(path,page,"payment",amount="14.25")
        self.assertContains(invalid,"整笔到账金额不能小于本单金额")
        self.assertEqual(invalid.context["form"]["amount"].value(),"14.25")
        self.assertEqual(self.records(),before)
        path,page=self.restore("payment",1)
        self.assertEqual(page.context["form"]["amount"].value(),"5.125")
        edited=self.submit(path,page,"payment",amount="6.875",action="keep_payment")
        self.assertEqual(edited.status_code,302)
        conflict=self.submit(path,page,"payment")
        self.assertEqual(conflict.status_code,409)
        self.assertContains(conflict,"重新核对本单",status_code=409)
        self.assertNotContains(conflict,"Extra-A",status_code=409)
        self.assertEqual(self.client.get(path).status_code,409)
        self.assertEqual(self.records(),before)
        selected,second=self.restore("payment",2)
        self.assertEqual(second.context["form"]["amount"].value(),"6.875")
        self.assertEqual(self.submit(selected,second,"payment").status_code,302)
        order.refresh_from_db()
        correction=order.steps.get(kind="payment",details__ref="Extra-A")
        self.assertEqual(Decimal(correction.details["amount"]),Decimal("6.875"))
        self.assertEqual(state(order)["paid"],Decimal("56.875"))
        self.assertEqual(self.client.get(selected).status_code,409)
        # Both orders have the same reference and share, so text alone cannot identify the evidence.
        other=self.receipt(ref="Extra-A",amount="6.875",receipt_total="13.75")
        self.assertEqual(self.client.post(self.url(self.b),other).status_code,302)
        self.b.refresh_from_db()
        sibling=self.b.steps.get(kind="payment")
        foreign=self.evidence(self.b,sibling,"Adjustment")
        chosen=self.evidence(order,correction,"Adjustment")
        self.assertNotEqual(foreign.details["snapshot"]["payment_id"],chosen.details["snapshot"]["payment_id"])
        self.assertEqual([r.pk for r in state(order)["pending_cash"]],[correction.pk])
        self.assertEqual(self.client.post(self.route,self.review(order,statement="Decision-2",
                                                                  received_total="56.875")).status_code,302)
        order.refresh_from_db()
        first.refresh_from_db()
        proof.refresh_from_db()
        self.assertEqual((first.details,proof.details),(decision,frozen))
        self.assertEqual(order.steps.get(kind="release").pk,release.pk)
        reviews=list(order.steps.filter(kind="cash_review").order_by("pk"))
        self.assertEqual([r.actor_id for r in reviews],[self.owner.pk,self.owner.pk])
        self.assertEqual(reviews[1].details["payments"],[correction.pk])
        self.assertEqual(state(order)["pending_cash"],[])
        before=self.records()
        page=self.client.get(self.route)
        reopened,_=self.verified_client()
        fresh=reopened.get(self.route)
        for label in ("Decision-1","Decision-2","Extra-A","CORR-A-in","56.875"):
            self.assertContains(fresh,label)
            self.assertContains(page,label)
        for label in ("取回流水草稿","14.25","已取回草稿","两人复核","双人复核","两名复核人"):
            self.assertNotContains(page,label)
            self.assertNotContains(fresh,label)
        self.assertFalse(page.context["form"].is_bound)
        self.assertFalse(fresh.context["form"].is_bound)
        self.assertFalse(fresh.context["form"]["ref"].value())
        self.assertNotContains(fresh,"CORR-B")
        self.assertFalse(page.context["form"]["ref"].value())
        self.assertEqual(self.records(),before)

    def test_saved_payment_and_failed_edit_are_distinguishable(self):
        before=self.records()
        path,page=self.start("Old-A")
        failed=self.submit(path,page,"payment",amount="14.25",ref="New-A",receipt_total="13")
        self.assertContains(failed,"整笔到账金额不能小于本单金额")
        self.assertEqual(failed.context["form"]["ref"].value(),"New-A")
        self.assertEqual(self.records(),before)
        form=failed.content.decode().split('id="step-form"',1)[1].split("</form>",1)[0]
        visible=" ".join(strip_tags(form).split())
        self.assertIn("Old-A",visible,"Saved reference missing beside rejected fields")
        self.assertIn("5.125 CNY",visible)
        self.assertIn("整笔 13.75 CNY",visible)
        self.assertIn("原流水草稿第 1 版",visible)
        self.assertIn("本次修改未登记",visible)
        self.assertIn('value="14.25"',form)
        self.assertIn('value="New-A"',form)
        self.assertEqual(self.submit(path,failed,"payment",action="keep_payment",amount="6.875").status_code,302)
        _,latest=self.restore("payment",2)
        self.assertEqual(latest.context["form"]["ref"].value(),"New-A")
        self.assertNotContains(latest,"Old-A")
        self.assertEqual(self.records(),before)

    def test_review_draft_error_preserves_original_and_requires_fresh_check(self):
        before=self.records()
        body=self.draft(self.a,"cash_review",statement="Old-Review")
        self.assertEqual(self.client.post(self.route,body).status_code,302)
        path,page=self.restore("cash_review",1)
        failed=self.submit(path,page,"cash_review",statement="Changed-Review",received_total="49",confirmed="on")
        self.assertContains(failed,"净额与登记结果不符")
        form=failed.context["cash_review_form"]
        self.assertFalse(form["confirmed"].value())
        self.assertEqual(form["statement"].value(),"Changed-Review")
        self.assertEqual(self.records(),before)
        block=failed.content.decode().split('id="cash_review"',1)[1].split("</form>",1)[0]
        visible=" ".join(strip_tags(block).split())
        self.assertIn("Old-Review",visible,"Saved review evidence missing beside rejected fields")
        self.assertIn("原复核草稿第 1 版",visible)
        self.assertIn("实收净额 50 CNY",visible)
        self.assertIn("Changed-Review",block)
        self.assertNotRegex(block,r'name="confirmed"[^>]*checked')
        self.assertEqual(self.submit(path,failed,"cash_review",received_total="50",confirmed="on").status_code,302)
        self.assertEqual(self.a.steps.get(kind="cash_review").details["statement"],"Changed-Review")

    def test_missing_required_field_shows_only_the_selected_expense_draft(self):
        body=self.draft(self.a,ref="Sample-E",direction="实际支出",amount="12",expense_type="装柜劳务",
                        expense_lines="5 A\n7 B",container_no="Lot-X",expense_budget="15",
                        evidence="Demo & Copy",note="Cost <sample>")
        before=self.records()
        self.assertEqual(self.client.post(self.route,body).status_code,302)
        path,page=self.restore("payment",1)
        failed=self.submit(path,page,"payment",ref="",expense_lines="12 all",note="Edit",evidence="New")
        self.assertIn("ref",failed.context["form"].errors)
        block=failed.content.decode().split('id="step-form"',1)[1].split("</form>",1)[0]
        self.assertIn("Sample-E",strip_tags(block),"Missing original reference after field error")
        self.assertIn("5 A<br>7 B",block)
        self.assertIn("Demo &amp; Copy",block)
        self.assertIn("Cost &lt;sample&gt;",block)
        self.assertIn("Lot-X",block)
        self.assertIn("预计 15",block)
        self.assertNotIn("Cost <sample>",block)
        self.assertEqual(self.records(),before)

    def test_draft_value_does_not_leak_to_unrelated_errors_or_stale_revisions(self):
        path,page=self.start("Scope-Old")
        before=self.records()
        normal=self.client.get(self.route)
        self.assertNotContains(normal,"Scope-Old")
        bad=self.submit(self.route,normal,"payment",amount="14.25",receipt_total="13",ref="Other")
        self.assertNotContains(bad,"Scope-Old")
        self.assertEqual(self.submit(path,page,"payment",draft_order=str(self.b.pk)).status_code,403)
        self.assertEqual(self.records(),before)
        self.add(self.a,"1","Revision-change")
        before=self.records()
        response=self.submit(path,page,"payment",ref="Scope-New")
        self.assertContains(response,"本单已更新")
        self.assertNotContains(response,"Scope-Old")
        self.assertEqual(self.client.get(path).status_code,409)
        self.assertEqual(self.records(),before)
