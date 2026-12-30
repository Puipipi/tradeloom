"""Save and return using only real rendered controls and synthetic workbooks."""
import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
from html.parser import HTMLParser
from urllib.parse import urljoin

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_sheet_review_context as review


class Links(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.hrefs = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.append(dict(attrs).get("href", ""))


class SheetReturnTests(EmailVerifiedTestCase):
    base = review.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    pricing_case = base.pricing_case
    select = base.select
    save = base.save

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="S", customer="fixture",
                                               currency="USD", due=review.flow.day(3))

    def choose(self, tab, cells, line):
        up = review.workbook(cells)
        digest = sha256(up.read()).hexdigest()
        up.seek(0)
        page = self.client.post(self.step_url(tab), dict(action="preview", sheet=up, csrfmiddlewaretoken=self.csrf))
        selected = self.select(tab, review.SheetForms(page).rows[line])
        self.assertContains(selected, digest[:12])
        return selected, digest

    def design(self, cells=None, sku="REVIEWED"):
        selected, digest = self.choose("design", cells or review.instruction(), 15)
        args = dict(item=sku, request="checked", name="new", spec="corrected", color="blue", qty=19, per_box=6)
        failed = self.save("design", selected, **args)
        self.assertIn("sample", failed.context["form"].errors)
        count = self.order.steps.count()
        response = self.save("design", failed, sample="ref", **args)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.order.steps.count(), count + 1)
        self.assertNotIn(digest[:12], response.url)
        self.assertNotIn(sku, response.url)
        self.order.refresh_from_db()
        return self.order.steps.last(), digest, response

    def opened(self, step, digest, line):
        client, _ = self.verified_client()
        url = self.step_url(step.kind)
        fresh = client.get(url)
        self.assertEqual(fresh.status_code, 200)
        link = f"?order={self.order.pk}&tab={step.kind}&sheet_ref={step.pk}"
        self.assertIn(link, Links(fresh).hrefs)
        page = client.get(urljoin(url, link))
        self.assertContains(page, digest)
        self.assertContains(page, f"首表第 {line} 行")
        self.assertContains(page, step.details["item"])
        self.assertNotContains(page, 'id="step-form"')
        self.assertNotContains(page, "sheet_ticket")
        self.assertIn("no-store", page["Cache-Control"])
        back = f"?order={self.order.pk}&tab={step.kind}#order-entry-{step.pk}"
        self.assertIn(back, Links(page).hrefs)
        self.assertContains(client.get(urljoin(url, back)), f'id="order-entry-{step.pk}"', count=1)
        return page

    def test_temporary_review_becomes_read_only_locator_for_saved_item(self):
        row, digest, result = self.design()
        self.assertEqual(row.details["qty"], 19)
        self.assertEqual(row.details["item"], "REVIEWED")
        self.assertEqual(self.order.revision, 1)
        self.assertFalse(self.client.session["trade_sheet_reviews"])
        self.assertNotIn("sheet_ticket", row.details)
        self.assertNotIn("source-15", str(row.details))
        self.assertNotIn("M14", str(row.details))
        self.assertIn("sheet_source", row.details)
        self.assertEqual(row.details["sheet_source"], dict(v=1, digest=digest, row=15, locations=[["M", 14]], more=False))
        saved = self.client.get(result.url)
        self.assertContains(saved, "已保存")
        self.assertContains(saved, "回看本次表格来源")
        self.assertNotContains(self.client.get(result.url), "回看本次表格来源")
        page = self.opened(row, digest, 15)
        self.assertContains(page, "M14")
        for token in ("source-13", "source-15", "ITEM-15", "same-name.xlsx", "尾箱"):
            self.assertNotContains(page, token)
        self.order.refresh_from_db()
        self.assertEqual((self.order.steps.count(), self.order.revision), (1, 1))

    def test_same_filename_new_bytes_old_locator_and_copy(self):
        first, old, _ = self.design()
        next_row, new, _ = self.design(dict(review.instruction(), C15="different", M14=3))
        self.assertNotEqual(old, new)
        self.assertNotContains(self.opened(first, old, 15), new)
        self.assertNotContains(self.opened(next_row, new, 15), "M14")
        copied = self.client.get(self.step_url("design") + f"&copy={first.pk}")
        self.assertNotIn("sheet_source", copied.context["form"].initial)
        self.assertNotIn("sheet_ticket", review.SheetForms(copied).step)
        manual = self.step("design", item="MANUAL", request="own", name="n", spec="s", color="c",
                           qty=1, per_box=1, sample="ref", sheet_source="ignored")
        self.assertNotIn("sheet_source", manual.details)
        self.assertEqual(self.client.get(self.step_url("design") + f"&sheet_ref={manual.pk}").status_code, 404)

    def test_crossed_owner_order_tab_task_and_write_never_return_source(self):
        row, digest, _ = self.design()
        peer, _ = self.verified_client(self.other_owner)
        other = TradeOrder.objects.create(owner=self.owner, number="B", customer="fixture",
                                          currency="USD", due=self.order.due)
        member = get_user_model().objects.create_user(username="member-return")
        self.order.assignments.create(member=member, duty="design")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        url = self.step_url("design") + f"&sheet_ref={row.pk}"
        task = url.replace(self.ops, reverse("enterprise-trade-tasks"))
        for client, route in ((peer, url), (staff, task), (self.client, url.replace(str(self.order.pk), str(other.pk))),
                              (self.client, url.replace("design", "cost")), (self.client, url + "&tab=design"),
                              (self.client, url + "&sheet_ref=1"), (self.client, url + "&copy=1"),
                              (self.client, url + "0"*32)):
            response = client.get(route)
            self.assertIn(response.status_code, (403, 404))
            self.assertNotIn(digest[:12].encode(), response.content)
        response = self.client.post(url, dict(csrfmiddlewaretoken=self.csrf, revision=self.order.revision,
                                             item="X", name="new", color="c", request="r", spec="s",
                                             qty=1, per_box=1, sample="ref"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.order.steps.count(), 1)

    def test_fair_cost_skipped_cells_and_confirmed_price_only(self):
        fields = self.pricing_case()
        selected, digest = self.choose("cost", dict(D3="产品描述", N3="装箱率", B4="B", D4="one", F4=3,
                                                   B5="B", D5="other", F5="=2+1", B6="A", D6="chosen",
                                                   F6=7, AB6=1.5), 6)
        fields.update(old="9", source="反推估价", reverse_unit="码", reverse_extra=10)
        self.assertEqual(self.save("cost", selected, **fields).status_code, 302)
        row = self.order.steps.get(kind="cost")
        self.assertEqual(str(row.details["old"]), "9")
        page = self.opened(row, digest, 6)
        for coord in ("F5", "AB5"):
            self.assertContains(page, coord)
        for text in ("2+1", "chosen", "反推估价", "历史价"):
            self.assertNotContains(page, text)

    def test_material_and_labor_locations_exclude_free_text(self):
        self.pricing_case()
        timed, timing = self.choose("labor", dict(B1="工时分析", B4="a", D5=4, B13="b", D14=27,
                                                  B22="c", D23=9, D31=404, G31=303, B44="贴条码"), 14)
        self.assertEqual(self.save("labor", timed, item="A", process="manual", seconds="34",
                                   pieces=2, factor=91, wage=15).status_code, 302)
        page = self.opened(self.order.steps.last(), timing, 14)
        self.assertContains(page, "第 44 行")
        self.assertNotContains(page, "贴条码")
        cells = dict(A12="序号", B12="参考图片", D12="订购量（米）", A13=1, C13="first",
                     A14=2, C14="second", D14=4783, A24="备品 M459 另计", G14="F337")
        selected, digest = self.choose("material", cells, 14)
        self.assertFalse(selected.context["form"]["unit_price"].value())
        fields = dict(item="A", name="manual", unit="米", material="M", category="标准件", usage="1.5",
                      spare=0, vendor="vendor", purchase="P", tax="含税", arrival=review.flow.day(),
                      sequence=1, checks="check", unit_price="1.25")
        self.assertEqual(self.save("material", selected, **fields).status_code, 302)
        row = self.order.steps.last()
        self.assertEqual(str(row.details["usage"]), "1.5")
        page = self.opened(row, digest, 14)
        self.assertContains(page, "第 13 行")
        # Mask opaque hashes and UUIDs before testing for an accidental numeric match.
        visible = page.content.decode().replace(digest, "").replace(digest[:12], "").replace(str(self.order.pk), "")
        self.assertNotIn("4783", visible)
        for text in ("M459", "F337", "4783 米", "1.25", "备品"):
            self.assertNotContains(page, text)

    def test_pack_marks_confirmation_preserved_and_bounded_locations(self):
        self.pricing_case()
        cells = dict(review.instruction(), B15="A", O15=43, P15=32, Q15=19)
        for n in range(16, 45):
            cells[f"B{n}"], cells[f"L{n}"] = f"I{n}", n
        selected, digest = self.choose("pack", cells, 15)
        fields = dict(item="A", first=1, length=40, width=30, height=20, net=9, gross=10, marks="")
        preview = self.save("pack", selected, action="preview_marks", **fields)
        self.assertFalse(self.order.steps.filter(kind="pack").exists())
        fields.update(marks="模拟", confirmed_marks="on")
        self.assertEqual(self.save("pack", preview, **fields).status_code, 302)
        row = self.order.steps.get(kind="pack")
        self.assertTrue(row.details["confirmed_marks"])
        page = self.opened(row, digest, 15)
        self.assertContains(page, "M14")
        self.assertContains(page, "仅列部分位置")
        self.assertNotContains(page, "M44")
        self.assertEqual(len(row.details["sheet_source"]["locations"]), 8)

    def test_evidence_export_contains_only_the_locator_and_regular_saved_fields(self):
        row, digest, _ = self.design()
        archive = self.client.post(self.step_url("documents"), dict(
            action="evidence", revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(archive.status_code, 200)
        with ZipFile(BytesIO(b"".join(archive.streaming_content))) as package:
            self.assertIsNone(package.testzip())
            raw = package.read("03-原始记录.jsonl").decode("utf-8-sig")
            body = package.read("02-操作与凭据.txt").decode("utf-8-sig")
            self.assertFalse(any(n.lower().endswith(".xlsx") for n in package.namelist()))
        self.assertEqual(json.loads(raw)["details"], row.details)
        self.assertIn(digest, raw)
        self.assertNotIn(digest, body)
        for marker in ("sheet_ticket", "same-name.xlsx", "source-15", "ITEM-14", "M14"):
            self.assertNotIn(marker, raw + body)

    def test_task_upload_never_persists_another_accounts_workbook_reference(self):
        member = get_user_model().objects.create_user(username="member-sheet")
        self.order.assignments.create(member=member, duty="design")
        staff = EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=design"
        self.assertEqual(staff.get(url).status_code, 200)
        page = staff.post(url, dict(action="preview", sheet=review.workbook(review.instruction()),
                                    csrfmiddlewaretoken=staff.cookies["csrftoken"].value))
        chosen = staff.post(url, review.SheetForms(page).rows[15])
        self.assertNotContains(chosen, "回看文件指纹")
        saved = staff.post(url, dict(review.SheetForms(chosen).step, item="A", sample="ref", qty=12,
                                     name="manual", request="text", spec="s", color="blue", per_box=3))
        self.assertEqual(saved.status_code, 302)
        row = self.order.steps.get()
        self.assertNotIn("sheet_source", row.details)
        self.assertNotContains(staff.get(url), "sheet_ref=")
        self.assertNotContains(self.client.get(self.step_url("design")), "sheet_ref=")
        self.assertEqual(self.client.get(self.step_url("design") + f"&sheet_ref={row.pk}").status_code, 404)

    def test_unsupported_version_or_malformed_coordinates_are_not_displayed(self):
        row, digest, _ = self.design()
        source = row.details.get("sheet_source")
        self.assertIsNotNone(source)
        for invalid in (dict(v=2), dict(v=True), dict(locations=[["F", 0]]),
                        dict(locations=[["ZZ", 4]]), dict(digest="bad"), dict(row=513)):
            step = self.order.steps.create(actor=self.owner, kind="design", details=dict(
                row.details, sheet_source=dict(source, **invalid)))
            response = self.client.get(self.step_url("design") + f"&sheet_ref={step.pk}")
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(digest.encode(), response.content)

    def test_combined_cell_warning_and_manual_sku_change_do_not_rewrite_origin(self):
        cells = dict(review.instruction(), L14="=1+1", C14="x"*3000, I12="中文颜色",
                     I14="蓝"*300, B15="source-choice", M15=4)
        chosen, digest = self.choose("design", cells, 15)
        self.assertContains(chosen, "回看文件指纹")
        done = self.save("design", chosen, item="SAVED-CHOICE", name="edited", request="approved",
                         spec="manual", color="blue", qty=1, per_box=1, sample="ref",
                         sheet_source="foreign", sheet_digest="foreign")
        self.assertEqual(done.status_code, 302)
        row = self.order.steps.get()
        page = self.opened(row, digest, 15)
        for ref in ("L14", "M14", "C14", "H14", "I14"):
            self.assertContains(page, ref)
        for text in ("foreign", "source-choice", "=1+1", "xxxxx"):
            self.assertNotIn(text, str(row.details))

    def later_design(self):
        previous = self.client, self.csrf
        try:
            self.client, self.csrf = self.verified_client()
            row, _, _ = self.design(dict(review.instruction(), C15="different", M14=3), sku="LATER")
            return row
        finally:
            self.client, self.csrf = previous

    def test_newer_revision_before_get_keeps_both_links_without_success(self):
        first, _, receipt = self.design()
        later = self.later_design()
        page = self.client.get(receipt.url)
        self.assertNotContains(page, "已保存 · ")
        self.assertNotContains(page, "回看本次表格来源")
        for step in (first, later):
            self.assertIn(f"?order={self.order.pk}&tab=design&sheet_ref={step.pk}", Links(page).hrefs)

    def test_newer_history_after_order_lookup_cannot_redirect_the_saved_source(self):
        from unittest.mock import patch
        from enterprise_portal import trade_views

        first, digest, receipt = self.design()
        state = trade_views.state
        later = []

        def interleave(order, *args, **kwargs):
            if order.pk == self.order.pk and not later:
                # Only control timing. The second session submits real forms and saves a new step.
                later.append(None)
                later[0] = self.later_design()
            return state(order, *args, **kwargs)

        with patch.object(trade_views, "state", side_effect=interleave):
            page = self.client.get(receipt.url)
        self.assertEqual(len(later), 1)
        self.assertEqual(self.order.revision, 2)
        self.assertContains(page, "回看本次表格来源", count=1)
        self.assertLess(page.content.index(f'id="order-entry-{later[0].pk}"'.encode()),
                        page.content.index(f'id="order-entry-{first.pk}"'.encode()))
        links = Links(page).hrefs
        target = f"?order={self.order.pk}&tab=design&sheet_ref="
        self.assertEqual(links.count(target + str(first.pk)), 2)
        self.assertEqual(links.count(target + str(later[0].pk)), 1)
        opened = self.client.get(urljoin(receipt.url, target + str(first.pk)))
        self.assertContains(opened, digest)
        self.assertNotContains(opened, later[0].details["sheet_source"]["digest"])
        self.assertNotContains(self.client.get(receipt.url), "回看本次表格来源")

    def test_receipt_cannot_be_retargeted_to_earlier_source(self):
        from urllib.parse import parse_qs, urlsplit

        first, _, _ = self.design()
        second, _, receipt = self.design(dict(review.instruction(), M14=3), sku="LATER")
        target = f"sheet_return={second.pk}"
        self.assertEqual(parse_qs(urlsplit(receipt.url).query).get("sheet_return"), [str(second.pk)])
        for url in (receipt.url.replace(target, f"sheet_return={first.pk}"),
                    receipt.url + f"&sheet_return={first.pk}"):
            self.assertNotContains(self.client.get(url), "回看本次表格来源")
        page = self.client.get(receipt.url)
        self.assertContains(page, "回看本次表格来源", count=1)
        self.assertEqual(Links(page).hrefs.count(f"?order={self.order.pk}&tab=design&sheet_ref={second.pk}"), 2)

    def test_only_generated_row_matched_tokens_become_location_hints(self):
        from enterprise_portal.trade_views import _sheet_locations

        generated = dict(context="本表未带入：第 14 行（H14/I14 颜色（中文）过长、M14 装箱率）"
                                 "；第 16 行（C16 原话）请核实 L16 说明。 · E23 无关说明",
                         scope_gaps=[(19, "M88 说明")],
                         contract_checks=["数量缺失或格式有误，未计入第 18、20 行", "其他 L21 说明"])
        self.assertEqual(list(_sheet_locations(generated, [])),
                         [["H", 14], ["I", 14], ["M", 14], ["", 19], ["", 18], ["", 20]])
        malformed = dict(context="本表未带入：第 14 行（M12 不匹配、L14 说明 J45 说明）。",
                         contract_checks=["数量缺失或格式有误，未计入第 41、 行"])
        self.assertEqual(list(_sheet_locations(malformed, ["summary", "第 8 行未带入：F8 历史价缺失，AB9 用量无效。"])),
                         [["L", 14]])
