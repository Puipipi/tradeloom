"""M5-08. Keep contracted spares, credited receipts and agreed amounts separate."""
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal import purchase_draft
from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_cash import supplier_schedule
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_payables import obligations
from enterprise_portal.trade_readiness import receipt_conflicts
from . import test_sheet_review_context as review
from .test_trade_handoff import day


class SpareReceiptTests(EmailVerifiedTestCase):
    base = review.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    select = base.select
    save = base.save

    def setUp(self):
        super().setUp()
        self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 3, 6)))
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.start("Agreed")

    def start(self, number):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="Example",
                                               currency="CNY", due=day(10))
        self.step("design", item="0007", name="Ribbon", request="Fixture", spec="Specification",
                  color="Amber", qty=100, per_box=10, sample="Sample")

    def line(self, code="M", spare=3):
        return dict(item="0007", material=code, category="标准件", vendor="Mill", name="Ribbon",
                    purchase="P", tax="含税", arrival=day(-3), sequence=1 if code == "M" else 2,
                    checks="Check", unit="码" if code == "M" else "米", unit_price=2, usage=1,
                    spare=spare, spare_pricing="free" if spare else "")

    def terms(self, line, amount):
        self.step("review", decision="核对通过", sample="Sample", note="Internal review")
        return self.step("payable", purchase_group=line.pk, total_cny=amount, advance=0, credit_days=5,
                         terms_proof="Original terms")

    def receipt(self, code, lot, qty, offset, **changes):
        fields = dict(material=code, movement="到货验收", day=day(offset), amount=qty, bad=0, location="Shelf",
                      note="Physical count", lot=lot, lot_units=20, draw_pct=10, drawn=2,
                      failed=0, allowed_bad=0, inspection_rule="Sample")
        return dict(fields, **changes)

    def post(self, tab, **values):
        return self.client.post(self.step_url(tab), dict(values, csrfmiddlewaretoken=self.csrf,
                                                          revision=self.order.revision))

    def snapshot(self):
        self.order.refresh_from_db()
        return self.order.revision, list(self.order.steps.values_list("pk", "kind", "details"))

    def test_duplicate_spare_fields_do_not_choose_a_price(self):
        before = self.snapshot()
        for key, choices in (("spare_pricing", ["free","paid"]), ("spare_pricing", ["paid","free"]),
                             ("spare", [0,3]), ("spare", [3,0]), ("usage", ["2","1"])):
            response = self.post("material", **dict(self.line(), **{key:choices}))
            stored = list(self.order.steps.filter(kind="material").values_list("details", flat=True))
            if not hasattr(self, "observed"):
                self.observed = dict(status=response.status_code, stored=len(stored),
                                     chosen=stored[0]["spare_pricing"] if stored else None,
                                     reference=stored[0]["reference_total"] if stored else None)
            self.assertEqual(response.status_code, 200, "spare terms selected")
            self.assertContains(response, "重复")
            form = response.context["form"]
            self.assertIn(key, form.errors)
            self.assertFalse(form[key].value())
            self.assertEqual(form["checks"].value(), "Check")
            self.assertEqual(self.snapshot(), before)
        confirmed = self.step("material", **self.line())
        self.assertEqual(Decimal(confirmed.details["reference_total"]), 200)

    def test_duplicate_stock_fields_cannot_credit_the_wrong_line(self):
        self.step("material", **self.line())
        self.terms(self.step("material", **self.line("N")), 400)
        before = self.snapshot()
        lot = self.receipt("M", "Same", 103, -2)
        for key, choices in (("material", ["M","N"]), ("lot", ["Old","Same"]),
                             ("amount", ["100","103"]), ("failed", ["1","0"]), ("bad", ["3","0"])):
            page = self.post("stock", **dict(lot, **{key:choices}))
            stock = state(self.order)["materials"]
            if not hasattr(self, "observed"):
                self.observed = dict(status=page.status_code, credited=[int(stock[k].received) for k in ("M","N")])
            self.assertEqual(page.status_code, 200, "stock choice selected")
            self.assertIn(key, page.context["form"].errors)
            self.assertFalse(page.context["form"][key].value())
            self.assertEqual(page.context["form"]["note"].value(), lot["note"])
            self.assertEqual(self.snapshot(), before)
        self.step("stock", **lot)
        stock = state(self.order)["materials"]
        self.assertEqual((stock["M"].received, stock["N"].received), (103,0))

    def test_backdated_copy_cannot_complete_free_spares_or_start_the_balance(self):
        terms = self.terms(self.step("material", **self.line()), 200)
        original = self.step("stock", **self.receipt("M","Mix",100,-2))
        self.step("stock", "不能重复验收", **self.receipt("M","mix",103,-3))
        # Historical fixture only. An append with an earlier date cannot replace the credited row.
        repeated = dict(original.details, lot="MIX", amount="103", day=str(day(-3)), note="Historical repeat")
        duplicate = self.order.steps.create(actor=self.owner, kind="stock", details=repeated)
        before = self.snapshot()
        snapshot = state(self.order)
        conflict, = receipt_conflicts(snapshot)
        self.assertEqual(conflict["receipts"], [(original.pk,100), (duplicate.pk,103)])
        material = snapshot["materials"]["M"]
        self.assertEqual((material.received, material.required, material.billable, material.shortage), (100,103,100,3))
        bill = snapshot["obligations"]["Mill","P"]
        schedule, = supplier_schedule(self.owner)
        self.assertEqual((bill["total"], bill["paid"], bill["open"], schedule[1]), (200,0,200,200))
        page = self.client.get(self.step_url("payable"))
        self.assertContains(self.client.get(self.step_url("stock")), "免费备品还差 3 码")
        self.assertEqual(self.snapshot(), before)
        full, due = bill["full"], bill["due"]
        self.observed = dict(received=100, shortage=3, agreed=200, paid=0,
                             full=full and str(full), due=due and str(due),
                             forecast_day=schedule[0] and str(schedule[0]), completion="全部合格收齐 2028-" in page.content.decode())
        self.assertEqual((full,due,schedule[0]), (None,None,None), "duplicate completed purchase")
        self.assertContains(page, "尾款未起算")
        self.assertNotContains(page, "全部合格收齐 2028-")
        self.step("stock", **self.receipt("M","Extra",3,0))
        completed = state(self.order)["obligations"]["Mill","P"]
        self.assertEqual((completed["full"], completed["due"], completed["balance_open"]), (day(), day(5), 200))
        self.assertEqual(next(supplier_schedule(self.owner))[0], day(5))
        self.assertEqual(self.order.steps.get(pk=terms.pk).details, terms.details)
        self.assertEqual(self.order.steps.get(pk=duplicate.pk).details, repeated)

    def drafted(self, minimum):
        lines = purchase_draft.current_lines(self.order, "Mill", "P")
        purchase_draft.check(lines, minimum)
        terms = dict(edition="R1", dated=day(-5), buyer="Owner", supplier="Mill", payment="Manual",
                     quality="Check", secret="Internal", breach="Check", free_min=minimum)
        raw = purchase_draft.workbook("P", self.order.revision, lines, terms, {})
        book = load_workbook(BytesIO(raw), read_only=True)
        try:
            page = list(book.worksheets[0].values)
            self.assertIn("未签署", page[1][0])
            rows = [(r[3], *[Decimal(str(value)) for value in r[4:9]]) for r in page[5:5+len(lines)]]
            self.assertEqual(any("免费备品" in str(row[0]) for row in page), bool(minimum))
        finally:
            book.close()
        return rows

    def test_contract_clause_is_reviewed_manually_and_does_not_carry_to_another_order(self):
        trace = []
        for agreed in (True, False):
            if not agreed:
                self.start("Ordinary")
            cells = dict(A12="序号", B12="参考图片", D12="订购量（码）", A13=1,
                         C13="Ribbon", D13=100, E13=2, F13=200, A24="每款免费备品 3%" if agreed else "对样")
            upload = review.workbook(cells)
            digest = sha256(upload.read()).hexdigest()
            upload.seek(0)
            url = self.step_url("material")
            page = self.client.post(url, dict(action="preview", sheet=upload, csrfmiddlewaretoken=self.csrf))
            fields = review.SheetForms(page).rows[13]
            selected = self.select("material", fields)
            self.assertContains(selected, "合同采购量 100 码")
            self.assertEqual("每款免费备品 3%" in selected.content.decode(), agreed)
            self.assertFalse(selected.context["form"]["spare_pricing"].value())
            self.assertNotEqual(str(selected.context["form"]["spare"].value()), "3")
            self.assertFalse(self.order.steps.filter(kind="material").exists())
            values = self.line(spare=3 if agreed else 0)
            if agreed:
                missing = self.save("material", selected, **dict(values, spare_pricing=""))
                self.assertContains(missing, "选择备品计费")
                self.assertFalse(self.order.steps.filter(kind="material").exists())
                selected = missing
            self.assertEqual(self.save("material", selected, **values).status_code, 302)
            self.assertNotEqual(self.save("material", selected, **values).status_code, 302)
            self.order.refresh_from_db()
            line = self.order.steps.get(kind="material")
            old = line.details
            source = old["sheet_source"]
            self.assertEqual((source["row"], source["digest"]), (13, digest))
            current = state(self.order)["materials"]["M"]
            required = 103 if agreed else 100
            self.assertEqual((current.required, current.billable, Decimal(old["reference_total"])), (required,100,200))
            self.assertEqual(old["spare_pricing"], "free" if agreed else "")
            self.assertEqual(self.drafted(3 if agreed else None), [("码",100,required,100,2,200)])
            if not agreed:
                with self.assertRaisesRegex(ValidationError, "未达到约定"):
                    self.drafted(3)
            self.terms(line, 200)
            self.step("stock", **self.receipt("M","Shared",100,-1))
            snapshot = state(self.order)
            mat = snapshot["materials"]["M"]
            self.assertEqual((mat.received, mat.shortage), (100, required-100))
            bill = snapshot["obligations"]["Mill","P"]
            self.assertEqual((bill["paid"],bill["total"],bill["full"]), (0,200,None if agreed else day(-1)))
            self.assertContains(self.client.get(url + f"&sheet_ref={line.pk}"), digest)
            self.assertEqual(self.order.steps.get(pk=line.pk).details, old)
            self.assertFalse(self.order.steps.filter(kind__in=["payment","settle","claim"]).exists())
            trace.append([required, int(mat.billable), int(mat.shortage), int(bill["total"])])
        self.observed = dict(required_billable_missing_total=trace, source_row=13, auto_payments=0)

    def test_two_materials_keep_hold_return_recheck_and_top_up_separate(self):
        original = self.step("material", **self.line(spare=0))
        n = self.step("material", **self.line("N"))
        terms = self.terms(n, 400)
        self.assertEqual({k:Decimal(v) for k,v in terms.details["lines"].items()}, {"M":100,"N":103})
        corrected = self.step("material", **self.line())
        self.assertFalse(state(self.order)["approved"])
        hold = self.receipt("M","Same",103,-5,failed=1)
        self.step("stock","请先核对通过", **hold)
        self.step("review", decision="核对通过", sample="Sample", note="Correction reviewed")
        pending = self.step("stock", **hold)
        self.assertEqual({k:Decimal(v) for k,v in pending.details["accepted_lines"].items()}, {"M":103,"N":103})
        self.step("stock", **self.receipt("N","Same",103,-5))
        self.step("stock","保持原实点", **dict(hold, amount=100, failed=0))
        self.step("stock","不能重复验收", **self.receipt("N","SAME",103,-4))
        trace = []
        def check(received, missing, held=False):
            snap = state(self.order)
            m,n = snap["materials"]["M"], snap["materials"]["N"]
            self.assertEqual((m.required,m.billable,n.required,n.billable), (103,100,103,100))
            self.assertEqual((m.received,m.available,m.shortage,n.received,n.shortage), (received,received,missing,103,0))
            bill = snap["obligations"]["Mill","P"]
            self.assertTrue(bill["changed"])
            self.assertEqual((bill["total"],bill["paid"],bill["open"],bill["full"]), (400,0,400,None if missing else day()))
            if missing:
                self.assertEqual(m.replenish["held"], held)
                self.assertEqual((Decimal(m.replenish["paid"]),Decimal(m.replenish["free"])),
                                 (max(100-received,0),min(missing,3)))
            trace.append([str(received), str(missing), held])
        check(0,103,True)
        page = self.client.get(self.step_url("stock"))
        self.assertContains(page, "先等复检")
        self.assertNotContains(page, "建议补发")
        passed = self.step("stock", **dict(hold, day=day(-4), lot="same", failed=0, bad=3))
        self.assertEqual(passed.details["inspection"], "复检通过")
        check(100,3)
        self.assertContains(self.client.get(self.step_url("stock")), "计费部分还差 0 码，免费备品还差 3 码")
        held = self.step("stock", **self.receipt("M","Return",3,-3,failed=1))
        check(100,3,True)
        back = dict(material="M", movement="整批退回", lot="return", day=day(-2), amount=3,
                    bad=0, location="Shelf", note="Fixture return")
        self.step("stock","只能退回本物料", **dict(back, material="N"))
        self.step("stock", **back)
        self.step("stock","只能退回本物料", **back)
        self.step("stock","不能重复验收", **self.receipt("M","RETURN",3,-1))
        check(100,3)
        self.step("stock", **self.receipt("M","Partial","2.999999",-1))
        check(Decimal("102.999999"),Decimal("0.000001"))
        self.assertContains(self.client.get(self.step_url("stock")), "免费备品还差 0.000001 码")
        self.step("stock", **self.receipt("M","Balance","0.000001",0))
        check(103,0)
        self.assertNotContains(self.client.get(self.step_url("material")), "建议补发")
        self.assertContains(self.client.get(self.step_url("payable")), "付款金额仍按原约定")
        self.step("material","已收料或排产", **self.line(spare=0))
        for entry in (original, n, terms, corrected, pending, passed, held):
            self.assertEqual(self.order.steps.get(pk=entry.pk).details, entry.details)
        self.assertFalse(self.order.steps.filter(kind__in=["claim","payment","settle"]).exists())
        self.observed = dict(credited_missing_held=trace, second_metres=103, amount=400, paid=0)

    def test_distinct_lots_still_use_calendar_order_and_untagged_partials_accumulate(self):
        term = dict(vendor="Mill", purchase="P", purchase_group="1", total_cny="200", advance="0",
                    credit_days="5", lines={"M":"103"})
        row = dict(material="M", movement="到货验收", day=str(day()), amount="10", bad="0",
                   accepted_vendor="Mill", accepted_purchase="P", inspection="验收通过", lot="Late")
        old = dict(material="M", movement="到货验收", day=str(day(-3)), amount="50", bad="0")
        rows = [row,old,old,dict(row,lot="Extra",day=str(day(-1)),amount="3")]
        result = obligations([term],rows,{})["Mill","P"]
        self.assertEqual((result["full"],result["due"]), (day(-1),day(4)))

    def test_later_copy_cannot_replace_the_first_approved_quantities(self):
        terms = self.terms(self.step("material", **self.line(spare=0)), 200)
        self.step("material", **self.line())
        self.step("review", decision="核对通过", sample="Sample", note="Corrected basis")
        receipt = self.step("stock", **self.receipt("M","Once",100,-3))
        self.assertEqual(Decimal(receipt.details["accepted_lines"]["M"]), 103)
        stale = dict(receipt.details, lot="once", accepted_lines=terms.details["lines"], day=str(day(-1)))
        self.order.steps.create(actor=self.owner, kind="stock", details=stale)
        before = self.snapshot()
        snapshot = state(self.order)
        bill = snapshot["obligations"]["Mill","P"]
        self.assertEqual(snapshot["materials"]["M"].shortage, 3)
        self.assertEqual(self.snapshot(), before)
        self.observed = dict(original=100, approved=103, amount=int(bill["total"]),
                             changed=bill["changed"], full=bill["full"] and str(bill["full"]))
        self.assertEqual((bill["changed"], bill["full"], bill["due"]), (True,None,None),
                         "approved quantities replaced")
        self.assertContains(self.client.get(self.step_url("payable")), "付款金额仍按原约定")

    def test_legacy_and_linked_copies_keep_the_original_receipt_day(self):
        term = dict(vendor="Mill", purchase="P", purchase_group="1", total_cny="200", advance="0",
                    credit_days="5", lines={"M":"103"})
        row = dict(material="M", movement="到货验收", day=str(day(-1)), amount="103", bad="0",
                   inspection="验收通过", lot="One")
        linked = dict(row, accepted_vendor="Mill", accepted_purchase="P")
        for first, copy in ((row,linked),(linked,row)):
            repeated = dict(copy, lot="one", day=str(day(-4)))
            bill = obligations([term],[first,repeated],{})["Mill","P"]
            self.assertEqual((bill["full"], bill["due"]), (day(-1),day(4)), "receipt date replaced")
            undated = dict(first, day="")
            self.assertIsNone(obligations([term],[undated,repeated],{})["Mill","P"]["due"])
