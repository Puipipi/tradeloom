"""TL-V24-07. Isolated URLConf, synthetic ORM history, real owner views."""
from hashlib import sha256
import json
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, override_settings
from django.urls import include, path, reverse
from django.utils import timezone

from enterprise_portal import erp_paid
from enterprise_portal.models import OrderAttachment, TradeOrder, TradeAssignment, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase, EmailVerifiedClient
from . import test_owner_supplier_quotes as fixtures

urlpatterns = [
    path("enterprise/business/erp/paid/", erp_paid.paid_queue, name="enterprise-erp-paid"),
    path("", include("config.enterprise_urls")),
]


@override_settings(ROOT_URLCONF=__name__)
class PaidQueue(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.url = reverse("enterprise-erp-paid")
        self.client.force_login(self.owner)
        self.reviewer = get_user_model().objects.create_user(username="synthetic-reconciliation")
        self.day = timezone.localdate().isoformat()

    def row(self, order, step_kind, author=None, **data):
        return TradeStep.objects.create(order=order, actor=author or order.owner, kind=step_kind, details=data)

    def order(self, name, customer="甲", amount=100, currency="CNY", owner=None):
        obj = TradeOrder.objects.create(owner=owner or self.owner, number=name, customer=customer,
                                        currency=currency, due=timezone.localdate())
        self.row(obj, "contract", contract="C-"+name, amount=str(amount), deposit="0",
                 balance_date=self.day, deposit_date=None, terms="合成")
        return obj

    def payment(self, order, amount=100, ref=None, *, review=True, direction="客户到账", **extra):
        p = self.row(order, "payment", ref=ref or "B-"+order.number, amount=str(amount), day=self.day,
                     direction=direction, **extra)
        if review:
            self.decision(order, p)
        return p

    def decision(self, order, payment, decision="verify", author=None):
        return self.row(order, "finance_review", author or self.reviewer, payment_id=payment.pk,
                        reason="合成", decision=decision, checked_amount=payment.details["amount"],
                        basis={"currency": order.currency, "contract": order.steps.get(kind="contract").pk})

    def package(self, order, item, first=1, marks="合成唛头"):
        return self.row(order, "pack", item=item, first=first, end=first+1, boxes=2, marks=marks)

    def dispatch(self, order):
        for stage in ("已订舱", "已报关", "已出运", "已交提单副本"):
            self.row(order, "ship", stage=stage, ref="BILL", day=self.day)
        self.row(order, "release", channel="电放", copy_ref="BILL")
        self.row(order, "transit", arrived=self.day)
        self.row(order, "parcel", signed=self.day, tracking="SIGNED-SAMPLE")
        self.row(order, "floor_receipt", decision="接收")

    def detail(self, order, **options):
        response = self.client.get(self.url, dict(order=str(order.pk), **options))
        self.assertEqual(response.status_code, 200)
        return response

    def test_owner_boundary_role_loss_ambiguous_requests_and_no_mutations(self):
        mine = self.order("ONLY-MINE")
        self.payment(mine)
        other = self.order("OTHER-TENANT", owner=self.other_owner)
        self.payment(other, ref="B-ONLY-MINE")
        TradeAssignment.objects.create(order=mine, member=self.reviewer, duty="payment")
        original = list(TradeStep.objects.values_list("id", "details"))
        page = self.client.get(self.url)
        self.assertContains(page, "ONLY-MINE")
        self.assertNotContains(page, "OTHER-TENANT")
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(self.client.get(self.url, {"order": other.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.url+"?q=a&q=b").status_code, 404)
        self.assertEqual(self.client.get(self.url+"?owner=1").status_code, 404)
        self.assertEqual(self.client.get(self.url+"?status=wrong").status_code, 404)
        self.assertEqual(self.client.post(self.url, {"order": mine.pk, "close": "1"}).status_code, 405)
        self.assertEqual(self.client.get(self.url, HTTP_SEC_FETCH_SITE="same-site").status_code, 403)
        for user in (self.registrar, self.reviewer):
            limited = EmailVerifiedClient()
            limited.force_login(user)
            self.assertEqual(limited.get(self.url, {"order": mine.pk}).status_code, 403)
        plain = Client()
        plain.force_login(self.owner)
        self.assertEqual(plain.get(self.url).status_code, 403)
        self.owner.groups.add(Group.objects.create(name="服务运维员"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.owner.groups.remove(Group.objects.get(name="服务运维员"))
        self.owner.groups.clear()
        self.assertEqual(self.client.get(self.url, {"order": mine.pk}).status_code, 403)
        self.assertEqual(list(TradeStep.objects.values_list("id", "details")), original)

    def test_versions_hash_and_scoped_file_readback(self):
        order = self.order("VERSIONS")
        self.payment(order)
        old = self.package(order, "A")
        latest = self.package(order, "A", 10, "补正 <A>")
        self.package(order, "B", 20)
        files = []
        for edition in (1, 2, 3):
            f = self.row(order, "attachment", category="客户确认与来信", reference="A", edition=edition,
                         filename="same.pdf")
            files.append(f)
            if edition != 3:
                OrderAttachment.objects.create(step=f, content=b"synthetic-"+bytes([edition]))
        page = self.detail(order, source=files[0].pk)
        self.assertContains(page, "第 2 版 · 当前")
        self.assertContains(page, "第 1 版 · 历史")
        self.assertContains(page, "补正 &lt;A&gt;")
        self.assertEqual(page.context["detail"]["count"], 2)
        self.assertContains(page, "原件缺失")
        self.assertContains(page, "未关联逐包回执")
        self.assertNotContains(page, "已签收")
        for version in (old, latest):
            digest = sha256(json.dumps(version.details, sort_keys=True, ensure_ascii=False,
                                        separators=(",", ":")).encode()).hexdigest()
            self.assertContains(page, digest)
        for n, f in enumerate(files[:2], 1):
            selected = self.detail(order, source=f.pk)
            raw = b"synthetic-"+bytes([n])
            self.assertContains(selected, sha256(raw).hexdigest())
            self.assertContains(selected, f"original={f.pk}")
            response = self.client.get(reverse("enterprise-trade-operations"),
                                       dict(order=order.pk, tab="documents", kind="payment", original=f.pk))
            self.assertEqual(b"".join(response.streaming_content), raw)
        other = self.order("OTHER")
        self.payment(other)
        for obj, file in ((other, files[0]), (order, files[2])):
            self.assertEqual(self.client.get(self.url, dict(order=obj.pk, source=file.pk)).status_code, 404)

    def test_no_ledger_never_promotes_a_posting_and_no_order_as_package(self):
        order = self.order("OPEN")
        self.payment(order)
        with patch.object(erp_paid, "_order_ledger", None):
            response = self.detail(order)
            self.assertContains(response, "未接入独立核销")
            self.assertEqual(response.context["detail"]["status"], "review")
            self.assertEqual(response.context["summary"]["amounts"], [])
            self.assertEqual(response.context["summary"]["packages"], 0)
            self.assertNotContains(response, "tab=reconcile")

    def test_reference_scope_search_and_split_bounds(self):
        a, b = self.order("FIND-A"), self.order("FIND-B")
        self.payment(a, 100, "Same")
        self.payment(b, 98, "same")
        page = self.detail(a, q="FIND-A")
        self.assertContains(page, "同号来源 · FIND-B")
        self.assertContains(page, "98 CNY")
        self.assertEqual(page.context["summary"]["amounts"], [])
        self.assertEqual(page.context["summary"]["orders"], 1)
        for name, value in [("OVER-A", 50), ("OVER-B", 51)]:
            self.payment(self.order(name, amount=value), value, "SPLIT", receipt_total="100")
        self.assertContains(self.client.get(self.url, {"q": "OVER"}), "同号流水重复或分配依据冲突")

    def test_paper_discrepancy_is_not_automatic_cash(self):
        obj = self.order("P4")
        self.payment(obj, ref="R4")
        self.row(obj, "paper", batch="SYN", row=dict(reference="R4", line=2,
                 amount="97", day=self.day, currency="CNY"), **{"kind": "payment"})
        page = self.detail(obj)
        self.assertContains(page, "同号回款单与流水待核对")
        self.assertContains(page, "97 CNY")
        self.assertContains(page, "100 CNY")
        self.assertEqual(page.context["summary"]["amounts"], [])

    @skipUnless(erp_paid._order_ledger, "Requires the approved M8-01 projection")
    def test_p1_to_p4_multibox_withdrawal_and_post_release_missing_receipt(self):
        a, b = self.order("P1", amount=40), self.order("P2", amount=60)
        p1 = self.payment(a, 40, "SPLIT", receipt_total="100")
        self.payment(b, 60, "SPLIT", receipt_total="100")
        self.package(a, "A")
        self.package(b, "B")
        self.dispatch(b)
        self.row(a, "export_event", event="issue", reference="WAIT", note="待补装船资料")
        self.row(a, "ship", stage="已订舱", day=self.day, ref="SO-1")
        self.package(self.order("P3", "乙"), "NO-MONEY")
        c = self.order("P4", "丙")
        self.package(c, "DISPUTE")
        self.payment(c, 45, "DUP")
        self.payment(c, 55, "dup")
        main = self.client.get(self.url)
        self.assertNotContains(main, "P3")
        self.assertEqual(main.context["summary"], dict(customers=2, orders=3, packages=3, amounts=[("CNY","100")]))
        self.assertEqual([(k, s["orders"]) for k, _, s in main.context["groups"]],
                         [("unsent", 1), ("receipt", 1), ("review", 1)])
        page = self.client.get(self.url, {"q": "甲"})
        self.assertEqual(page.context["summary"], dict(customers=1, orders=2, packages=2, amounts=[("CNY","100")]))
        self.assertContains(self.detail(a, status="unsent"), "待补装船资料")
        shipped = self.detail(b, status="receipt")
        self.assertContains(shipped, "已登记")
        self.assertContains(shipped, "未关联逐包回执")
        self.assertContains(shipped, "本单应收已核销")
        self.assertNotContains(shipped, "SIGNED-SAMPLE")
        conflict = self.detail(c, status="review")
        self.assertContains(conflict, "45 CNY")
        self.assertContains(conflict, "55 CNY")
        self.decision(a, p1, "withdraw")
        self.assertEqual(self.client.get(self.url, {"order": a.pk, "status": "unsent"}).status_code, 404)
        self.assertEqual(self.detail(a).context["detail"]["status"], "review")
        self.assertEqual(self.client.get(self.url).context["summary"]["amounts"], [("CNY", "60")])
        self.decision(a, p1)
        self.package(a, "A2", 8)
        self.assertEqual(self.client.get(self.url, {"q": "甲"}).context["summary"],
                         dict(customers=1, orders=2, packages=3, amounts=[("CNY","100")]))

    @skipUnless(erp_paid._order_ledger, "Requires the approved M8-01 projection")
    def test_partial_refund_currency_and_self_review(self):
        usd = self.order("USD-1", currency="USD")
        self.payment(usd)
        self.payment(self.order("CNY-1"), 100)
        missing = self.order("PENDING")
        receipt = self.payment(missing, review=False)
        self.decision(missing, receipt, author=self.owner)
        self.payment(self.order("PARTIAL"), 10)
        refund = self.order("REFUNDED")
        self.payment(refund)
        self.payment(refund, 100, ref="R", direction="客户退款")
        self.payment(self.order("NO-INCOME"), 100, direction="实际支出")
        self.assertContains(self.detail(missing), "逐笔核销未完成")
        result = self.client.get(self.url)
        self.assertNotContains(result, "REFUNDED")
        self.assertNotContains(result, "NO-INCOME")
        self.assertEqual(result.context["summary"]["amounts"], [("CNY", "100"), ("USD", "100")])
        self.assertEqual(result.context["summary"]["orders"], 4)

    @skipUnless(erp_paid._order_ledger and erp_paid.bill_conflict, "Requires M7-02 and M8-01")
    def test_discrepant_bill_is_review_not_receipt_and_correction_reopens(self):
        obj = self.order("BL-CHECK")
        self.payment(obj)
        self.dispatch(obj)
        old = self.row(obj, "export_event", event="bill", reference="OTHER")
        self.assertContains(self.detail(obj, status="review"), "取得的提单号与交副本记录不一致")
        self.row(obj, "export_event", event="bill", reference="BILL", replaces=old.pk)
        self.assertContains(self.detail(obj, status="receipt"), "未关联逐包回执")

    def test_phase_change_hides_pack_and_does_not_expose_foreign_file(self):
        order = self.order("MODE")
        self.package(order, "PACK-PRIVATE")
        self.payment(order)
        f = self.row(order, "attachment", self.other_owner, category="装柜与封箱",
                     reference="PRIVATE-OTHER", filename="hidden.pdf", edition=1)
        OrderAttachment.objects.create(step=f, content=b"fixture")
        self.assertNotContains(self.detail(order), "PRIVATE-OTHER")
        self.assertEqual(self.client.get(self.url, dict(order=order.pk, source=f.pk)).status_code, 404)
        with patch.object(erp_paid, "for_owner") as phase:
            phase.return_value.allows.return_value = False
            page = self.detail(order)
            self.assertNotContains(page, "PACK-PRIVATE")
            self.assertNotContains(page, "tab=pack")
            self.assertNotIn("pack", page.context["detail"]["groups"])
            self.assertContains(page, "未读取装箱记录")
            phase.return_value.allows.return_value = True
            self.assertContains(self.detail(order), "PACK-PRIVATE")
            phase.assert_called_with(self.owner.pk)

    def test_page_search_scope_keeps_history_and_counts_on_reentry(self):
        for n in range(21):
            obj = self.order("PAGE-%02d" % n, "A&B")
            self.payment(obj)
            self.package(obj, "SKU")
        args = dict(q="A&B", page="2")
        response = self.client.get(self.url, args)
        self.assertEqual(response.context["summary"]["orders"], 21)
        self.assertContains(response, "PAGE-20")
        self.assertNotContains(response, "PAGE-19")
        self.assertContains(self.detail(obj, **args), f'page=2#row-{obj.pk}')
        self.assertEqual(self.client.get(self.url, dict(order=obj.pk, q="not-this")).status_code, 404)
        self.assertEqual(self.client.get(self.url, dict(page="0")).status_code, 404)

    def test_actual_owner_payment_entry_reopens_as_unverified_without_approval(self):
        obj = TradeOrder.objects.create(owner=self.owner, number="FORM", currency="CNY",
                                        due=timezone.localdate(), customer="甲")
        client, token = fixtures.OwnerSupplierQuoteTests.verified_client(self)
        operations = reverse("enterprise-trade-operations")
        shipping = reverse("enterprise-trade-shipping")
        for base, tab, fields in [
            (operations, "design", dict(item="A", name="模拟", request="模拟", spec="卷带",
                                        color="红", qty=20, per_box=10, sample="样")),
            (operations, "contract", dict(contract="C-1", amount=100, deposit=0,
                                          balance_date=self.day, terms="模拟")),
            (shipping, "payment", dict(ref="PAY-100", amount=100, direction="客户到账",
                                       day=self.day, note="模拟")),
        ]:
            page = client.post(f"{base}?order={obj.pk}&tab={tab}", fields |
                               {"revision": obj.revision, "csrfmiddlewaretoken": token})
            self.assertEqual(page.status_code, 302, page.context and page.context.get("warning"))
            obj.refresh_from_db()
        client.force_login(self.owner)
        page = client.get(self.url, dict(order=obj.pk))
        self.assertContains(page, "PAY-100")
        self.assertEqual(page.context["detail"]["status"], "review")
        self.assertEqual(page.context["summary"]["amounts"], [])
        self.assertEqual(obj.steps.filter(kind="payment").count(), 1)
        self.assertFalse(obj.steps.filter(kind__in=["release", "finance_review"]).exists())

    def test_missing_dispatch_date_and_inconsistent_cartons_hold_for_review(self):
        obj = self.order("CHECK")
        self.payment(obj)
        self.row(obj, "ship", stage="已出运", day="", ref="DATA-GAP")
        self.row(obj, "pack", item="A", first=2, end=4, boxes=1)
        page = self.detail(obj, status="review")
        self.assertContains(page, "出运日期、阶段或凭据待核对")
        self.assertContains(page, "装箱范围与箱数待核对")
        self.assertIsNone(page.context["detail"]["departure"])
        self.assertEqual(page.context["summary"]["amounts"], [])
