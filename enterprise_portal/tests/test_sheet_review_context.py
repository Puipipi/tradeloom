"""Worksheet notes are read-only, scoped to the selected source and temporary."""
from html.parser import HTMLParser
from io import BytesIO
import json
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class SheetForms(HTMLParser):
    """Submit the actual rendered selection and retry fields, not internal parser data."""

    def __init__(self, response):
        super().__init__()
        self.rows = {}
        self.step = None
        self.fields = None
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "form":
            self.fields = {}
            if d.get("id") == "step-form":
                self.step = self.fields
        elif self.fields is not None and tag == "input" and d.get("type") == "hidden":
            self.fields[d["name"]] = d.get("value", "")
        elif tag == "button" and d.get("value") == "prefill":
            self.rows[int(self.fields["sheet_row"])] = dict(self.fields, action="prefill")

    def handle_endtag(self, tag):
        if tag == "form":
            self.fields = None


def workbook(cells):
    book = Workbook()
    for cell, value in cells.items():
        book.active[cell] = value
    buf = BytesIO()
    book.save(buf)
    book.close()
    return SimpleUploadedFile("same-name.xlsx", buf.getvalue())


def instruction():
    cells = {"B12": "产品编号", "M12": "装箱率"}
    for n in (13, 14, 15):
        cells.update({f"B{n}": f"ITEM-{n}", f"C{n}": f"source-{n}\nline",
                      f"E{n}": "sample", f"H{n}": "blue", f"L{n}": 17, f"M{n}": 6})
    cells.pop("M14")
    return cells


class SheetReviewTests(EmailVerifiedTestCase):
    base = flow.TradeHandoffTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    pricing_case = base.pricing_case

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Review", customer="OnlyOwner", currency="USD", due=flow.day(8))

    def preview(self, tab, cells):
        page = self.client.post(self.step_url(tab), dict(action="preview", csrfmiddlewaretoken=self.csrf, sheet=workbook(cells)))
        self.assertEqual(page.status_code, 200)
        return SheetForms(page).rows

    def select(self, tab, fields):
        page = self.client.post(self.step_url(tab), fields)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="sheet-review-row"')
        self.assertContains(page, 'name="sheet_ticket"', count=1)
        return page

    def save(self, tab, selected, **values):
        return self.client.post(self.step_url(tab), {**SheetForms(selected).step, **values})

    def rejected(self, url, data):
        page = self.client.post(url, data)
        self.assertContains(page, "请重新预览表格", status_code=400)
        self.assertNotContains(page, "source-15", status_code=400)
        self.assertNotContains(page, "M14", status_code=400)

    def test_sheet_results_have_one_destination_and_only_an_explicit_save_writes(self):
        url = self.step_url("design")
        self.assertNotContains(self.client.get(url), "data-sheet-result")
        def show(cells):
            return self.client.post(url, dict(action="preview", csrfmiddlewaretoken=self.csrf, sheet=workbook(cells)))
        bad = show({"A1": "wrong"})
        self.assertContains(bad, 'role="alert" data-sheet-result', count=1)
        cells = instruction()
        for n in range(16, 38):
            cells.update({f"B{n}": f"ITEM-{n}", f"E{n}": "丝带", f"L{n}": 17, f"M{n}": 6})
        shown = show(cells)
        self.assertContains(shown, "data-sheet-result", count=1)
        self.assertContains(shown, 'href="#sheet-rows"', count=1)
        self.assertContains(shown, 'data-sheet-find hidden', count=1)
        self.assertContains(shown, "M14")
        rows = SheetForms(shown).rows
        self.assertEqual(len(rows), 24)
        chosen = self.select("design", rows[37])
        self.assertContains(chosen, "data-sheet-result", count=1)
        self.assertContains(chosen, 'href="#step-form"', count=1)
        self.assertContains(chosen, "M14")
        self.assertNotContains(chosen, "data-sheet-find")
        invalid = self.save("design", chosen, item="OTHER", name="丝带", qty=19, per_box=6)
        self.assertContains(invalid, "data-sheet-result", count=1)
        self.assertContains(invalid, 'data-sheet-errors', count=1)
        self.assertContains(invalid, 'href="#id_sample"', count=1)
        self.assertContains(invalid, 'href="#step-form"', count=1)
        self.assertFalse(self.order.steps.exists())

    def test_design_later_row_failed_save_correction_and_reopen(self):
        rows = self.preview("design", instruction())
        self.assertEqual(list(rows), [13, 15])
        rows[15]["request"] = rows[15]["request"].replace("\n", "\r\n")
        chosen = self.select("design", rows[15])
        edited = dict(item="ITEM-15", name="manual", request="original-checked", spec="corrected",
                      color="blue", qty=19, per_box=6)
        invalid = self.save("design", chosen, **edited)
        self.assertIn("sample", invalid.context["form"].errors)
        self.assertEqual(invalid.context["form"]["spec"].value(), "corrected")
        self.assertFalse(self.order.steps.exists())
        for page in (chosen, invalid):
            for text in ("首表第 15 行", "本次仅保存一款", "M14", "尾箱 5 件", 'href="#sheet-review-issues"'):
                self.assertContains(page, text)
            self.assertNotContains(page, "source-13")
        self.assertEqual(self.save("design", invalid, sample="ref", **edited).status_code, 302)
        step = self.order.steps.get()
        self.assertEqual(step.details["qty"], 19)
        self.assertEqual(step.details["request"], "original-checked")
        self.assertNotIn("sheet_ticket", step.details)
        self.assertNotIn("M14", str(step.details))
        self.assertNotContains(self.client.get(self.step_url("design")), "M14")
        self.rejected(self.step_url("design"), rows[15])

    def test_purchase_quantity_and_terms_survive_missing_price(self):
        self.pricing_case()
        cells = dict(A12="序号", B12="参考图片", D12="订购量（米）", A13=1, C13="first", D13=9,
                     A14=2, C14="second", D14=4783, F22=0, A24="备品另计 <em>review</em>")
        chosen = self.select("material", self.preview("material", cells)[14])
        self.assertFalse(chosen.context["form"]["unit_price"].value())
        self.assertNotEqual(chosen.context["form"]["usage"].value(), "4783")
        args = dict(item="A", name="manual", unit="米", material="M", category="标准件", usage="1.5",
                    spare=0, vendor="vendor", purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="check")
        invalid = self.save("material", chosen, **args)
        self.assertIn("unit_price", invalid.context["form"].errors)
        self.assertEqual(invalid.context["form"]["usage"].value(), "1.5")
        for page in (chosen, invalid):
            self.assertContains(page, "合同采购量 4783 米")
            self.assertContains(page, "备品另计 &lt;em&gt;review&lt;/em&gt;")
            self.assertContains(page, "计费方式")
        self.assertEqual(self.save("material", invalid, unit_price="1.25", **args).status_code, 302)
        self.assertEqual(str(self.order.steps.get(kind="material").details["usage"]), "1.5")
        self.assertNotContains(self.client.get(self.step_url("material")), "合同采购量 4783 米")

    def test_labor_unmeasured_scope_survives_edit(self):
        self.pricing_case()
        cells = dict(B1="工时分析", B4="a", D5=4, B13="b", D14=27, B22="c", D23=9,
                     D31=404, G31=303, B44="贴条码")
        rows = self.preview("labor", cells)
        self.assertEqual(list(rows), [5, 14, 23])
        chosen = self.select("labor", rows[14])
        args = dict(item="A", process="b-edit", seconds="34", pieces=2, factor=91)
        invalid = self.save("labor", chosen, **args)
        self.assertIn("wage", invalid.context["form"].errors)
        self.assertEqual(invalid.context["form"]["seconds"].value(), "34")
        for page in (chosen, invalid):
            self.assertContains(page, "第 44 行 · 贴条码")
            self.assertContains(page, "未测工时")
            self.assertContains(page, "每件秒数")
        self.assertEqual(self.save("labor", invalid, wage="15", **args).status_code, 302)
        self.assertNotContains(self.client.get(self.step_url("labor")), "未测工时")

    def test_fair_code_warning_and_edit_survive_business_validation(self):
        costs = self.pricing_case()
        cells = dict(D3="产品描述", N3="装箱率", B4="B", D4="one", N4=2, F4=1,
                     B5="B", D5="other", N5=3, F5="=2+1", B6="A", D6="chosen", F6=7, AB6=1.5)
        selected = self.select("cost", self.preview("cost", cells)[6])
        args = dict(costs, old="9", source="反推估价", reverse_unit="码")
        failed = self.save("cost", selected, **args)
        self.assertContains(failed, "无实报反推时请填写采购单位和预计整批补价")
        self.assertEqual(failed.context["form"]["old"].value(), "9")
        for page in (selected, failed):
            self.assertContains(page, "重号")
            self.assertContains(page, "缺装箱率")
        self.assertEqual(self.save("cost", failed, reverse_extra=10, **args).status_code, 302)
        self.assertNotContains(self.client.get(self.step_url("cost")), "sheet-review-row")

    def test_packing_marks_preview_keeps_row_without_posting_step(self):
        self.pricing_case()
        rows = self.preview("pack", dict(instruction(), B15="A", O15=43, P15=32, Q15=19))
        selected = self.select("pack", rows[15])
        self.assertEqual(selected.context["form"]["width"].value(), "32")
        preview = self.save("pack", selected, action="preview_marks", item="A", first=1,
                            length=40, width=30, height=20, net=14, gross=16, marks="")
        self.assertContains(preview, "首表第 15 行")
        self.assertContains(preview, "M14")
        self.assertEqual(preview.context["form"]["width"].value(), "30")
        self.assertFalse(self.order.steps.filter(kind="pack").exists())

    def test_current_file_row_revision_and_scope_only(self):
        url = self.step_url("design")
        rows = self.preview("design", instruction())
        self.rejected(url, dict(rows[15], sheet_row="13"))
        self.rejected(url, dict(rows[15], sheet_ticket=rows[13]["sheet_ticket"]))
        self.rejected(url, dict(rows[15], qty="18"))
        self.rejected(url, dict(rows[15], sheet_row=["15", "15"]))
        self.rejected(url, dict(rows[15], sheet_ticket=""))
        self.rejected(url, dict(rows[15], sheet_ticket="broken"))
        self.rejected(url, dict(rows[15], sheet_ticket=[rows[15]["sheet_ticket"]]*2))
        self.rejected(url, dict(rows[15], action="preview_marks"))
        peer, csrf = self.verified_client(self.other_owner)
        self.assertNotContains(peer.post(url, dict(rows[15], csrfmiddlewaretoken=csrf)), "source-15", status_code=404)
        self.rejected(self.step_url("material"), rows[15])
        other = TradeOrder.objects.create(owner=self.owner, number="second", customer="other", currency="USD", due=flow.day(1))
        self.rejected(url.replace(str(self.order.pk), str(other.pk)), rows[15])
        chosen = self.select("design", rows[15])
        self.select("design", rows[13])
        self.rejected(url, SheetForms(chosen).step)
        current = self.preview("design", dict(instruction(), C15="changed"))
        self.rejected(url, rows[15])
        chosen = self.select("design", current[15])
        self.assertEqual(chosen.context["form"]["request"].value(), "changed")
        self.order.revision += 1
        self.order.save(update_fields=["revision"])
        self.rejected(url, current[15])
        self.rejected(url, SheetForms(chosen).step)
        self.assertFalse(self.order.steps.exists())

    def test_expiry_failed_replacement_and_manual_form(self):
        url = self.step_url("design")
        row = self.preview("design", instruction())[15]
        with patch("django.core.signing.time.time", return_value=time.time()+1900):
            self.rejected(url, row)
        self.client.post(url, dict(action="preview", sheet=workbook({"A1": 1}), csrfmiddlewaretoken=self.csrf))
        self.rejected(url, row)
        manual = self.client.post(url, dict(action="prefill", item="manual", csrfmiddlewaretoken=self.csrf))
        self.assertEqual(manual.context["form"]["item"].value(), "manual")
        self.assertNotContains(manual, "sheet-review-row")
        self.step("design", item="A", name="synthetic", request="text", spec="spec", color="blue", qty=7, per_box=3, sample="ref")

    def test_first_row_single_notice_and_bounded_active_reviews(self):
        first = self.order
        rows = self.preview("design", instruction())
        selected = self.select("design", rows[13])
        self.assertContains(selected, "第 14 行（M14 ", count=1)
        self.assertContains(selected, "尾箱 5 件")
        self.assertNotContains(selected, "source-15")
        for i in range(3):
            self.order = TradeOrder.objects.create(owner=self.owner, number=f"other-{i}", customer="other",
                                                   currency="USD", due=flow.day(1))
            self.preview("design", instruction())
        self.assertEqual(len(self.client.session["trade_sheet_reviews"]), 3)
        self.order = first
        self.rejected(self.step_url("design"), rows[13])

    def test_assigned_member_and_owner_reviews_do_not_cross(self):
        owner_row = self.preview("design", instruction())[15]
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertNotContains(registrar.post(self.step_url("design"), owner_row), "source-15", status_code=403)
        member = get_user_model().objects.create_user(username="review-member")
        self.order.assignments.create(member=member, duty="design")
        url = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=design"
        self.assertNotContains(registrar.post(url, owner_row), "source-15", status_code=403)
        staff = EmailVerifiedClient()
        staff.force_login(member)
        own = staff.post(url, dict(action="preview", sheet=workbook(dict(instruction(), C15="member-source"))))
        staff_row = SheetForms(own).rows[15]
        self.assertNotContains(staff.post(url, owner_row), "source-15", status_code=400)
        selected = staff.post(url, staff_row)
        self.assertContains(selected, "M14")
        self.assertNotContains(selected, "OnlyOwner")
        self.rejected(self.step_url("design"), dict(staff_row, csrfmiddlewaretoken=self.csrf))
        self.step("assign", member=member.username, duty="design", method="撤回")
        denied = staff.post(url, SheetForms(selected).step)
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn(b"member-source", denied.content)
        self.assertEqual(self.client.post(url, owner_row).status_code, 403)

    def test_assigned_member_can_correct_without_losing_review(self):
        member = get_user_model().objects.create_user(username="review-design")
        self.order.assignments.create(member=member, duty="design")
        staff = EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=design"
        self.assertEqual(staff.get(url).status_code, 200)
        self.assertEqual(staff.post(url, dict(action="preview", sheet=workbook(instruction()))).status_code, 403)
        page = staff.post(url, dict(action="preview", sheet=workbook(instruction()),
                                    csrfmiddlewaretoken=staff.cookies["csrftoken"].value))
        row = SheetForms(page).rows[15]
        self.assertEqual(staff.post(self.step_url("design"), row).status_code, 403)
        selected = staff.post(url, row)
        edits = dict(item="ITEM-15", name="edited", request="changed", spec="approved",
                     color="blue", qty=23, per_box=6)
        invalid = staff.post(url, {**SheetForms(selected).step, **edits})
        self.assertIn("sample", invalid.context["form"].errors)
        self.assertContains(invalid, "M14")
        self.assertNotContains(invalid, "OnlyOwner")
        self.assertEqual(invalid.context["form"]["qty"].value(), "23")
        self.assertFalse(self.order.steps.exists())
        saved = staff.post(url, {**SheetForms(invalid).step, **edits, "sample": "ref"})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.order.steps.get().details["qty"], 23)
        self.assertNotContains(staff.get(url), "sheet-review-row")
        self.assertNotContains(self.client.get(self.step_url("design")), "sheet-review-row")

    def test_bounded_summary_no_workbook_or_original_row_table_in_session(self):
        cells = dict(instruction(), A1="unused-sentinel", C13="not-in-session")
        for n in range(16, 83):
            cells[f"B{n}"] = f"ID-{n}"
            cells[f"L{n}"] = n
        row = self.preview("design", cells)[15]
        self.assertLessEqual(len(row["sheet_ticket"]), 6144)
        page = self.select("design", row)
        self.assertContains(page, "仅列部分")
        self.assertNotContains(page, "unused-sentinel")
        state = json.dumps(self.client.session["trade_sheet_reviews"], ensure_ascii=False)
        self.assertLess(len(state), 1200)
        self.assertNotIn("unused-sentinel", state)
        self.assertNotIn("not-in-session", state)
