"""Synthetic instruction, source mapping, SKU upload and pasted item selection."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from enterprise_portal.models import TradeOrder, WorkbookImport, WorkbookPlanSourceCandidate
from enterprise_portal.owner_sku_catalog import import_owner_skus, OwnerSkuCatalogError
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_sheets import preview
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.models import OwnerSku, OwnerSkuImport, OwnerSkuCostEntry
from . import test_owner_sku_catalog as catalog
from . import test_sheet_review_context as sheets
from . import test_workbook_source_lineage as lineage
from .test_workbooks import initialize_test_store


def instruction(corrected=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "Input"
    sheet["B12"], sheet["D12"], sheet["M12"] = "产品编号", "Customer Part" if corrected else "产品编号", "装箱率"
    for n, code in ((13, "0007"), (14, "0008"), (16, "0009"), (17, "0010"), (18, "0011")):
        for col, value in dict(A=n-12, B=code, C="Review", E="Ribbon", H="Blue", L=12, M=6).items():
            sheet[f"{col}{n}"] = value
    sheet["D17"] = "0900"
    sheet["M18"] = 0
    if not corrected:
        sheet.merge_cells("B13:B14")
    else:
        sheet["L16"] = 24
    sheet["A19"], sheet["L19"] = "合计", 65
    other = book.create_sheet("Archive")
    other["B13"], other["D17"] = "0999", "0002"
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def file(raw):
    return SimpleUploadedFile("Input.xlsx", raw)


class SpreadsheetInputTests(EmailVerifiedTestCase):
    base = sheets.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    select = base.select
    save = base.save
    post = lineage.WorkbookSourceLineageTests.post
    upload = lineage.WorkbookSourceLineageTests.upload

    def setUp(self):
        super().setUp()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="Sheet", customer="Test",
                                               currency="CNY", due=sheets.flow.day(8))

    def test_instruction_omissions_edit_retry_and_independent_second_preview(self):
        first, second = instruction(), instruction(True)
        url = self.step_url("design")
        page = self.client.post(url, dict(action="preview", sheet=file(first), csrfmiddlewaretoken=self.csrf))
        rows = sheets.SheetForms(page).rows
        self.assertEqual((rows[13]["item"], rows[16]["item"]), ("0007", "0009"))
        self.assertNotIn(15, rows)
        self.assertContains(page, "M18")
        chosen = self.select("design", rows[16])
        corrected = dict(item="0009", name="Manual", spec="Keep", qty=19, per_box=5,
                         color="Amber", request="Checked")
        invalid = self.save("design", chosen, **corrected)
        self.assertIn("sample", invalid.context["form"].errors)
        self.assertEqual(invalid.context["form"]["spec"].value(), "Keep")
        self.assertFalse(self.order.steps.exists())
        ok = self.save("design", invalid, sample="Synthetic", **corrected)
        self.assertEqual(ok.status_code, 302)
        saved = self.order.steps.get()
        source = saved.details["sheet_source"]
        self.assertEqual((source["row"], source["digest"]), (16, sha256(first).hexdigest()))
        self.assertEqual((saved.details["qty"], saved.details["per_box"]), (19, 5))
        self.assertEqual((saved.details["spec"], saved.details["color"]), ("Keep", "Amber"))
        stale = self.save("design", invalid, sample="Synthetic", **corrected)
        self.assertNotEqual(stale.status_code, 302)
        page2 = self.client.post(url, dict(action="preview", sheet=file(second), csrfmiddlewaretoken=self.csrf))
        replaced = sheets.SheetForms(page2).rows
        self.assertEqual(list(replaced), [13, 14, 16, 17])
        self.assertEqual((replaced[14]["item"], replaced[16]["qty"]), ("0008", "24"))
        self.assertEqual(replaced[17]["customer_part"], "0900")
        self.select("design", replaced[16])
        self.assertEqual(self.order.steps.get().details, saved.details)
        origin = self.client.get(url + f"&sheet_ref={saved.pk}")
        self.assertContains(origin, sha256(first).hexdigest())
        self.assertNotContains(origin, sha256(second).hexdigest())
        self.assertContains(origin, "M18")
        flags = ["B14" in invalid.content.decode(), "D14" in invalid.content.decode(),
                 "B17" in invalid.content.decode(), "D17" in invalid.content.decode()]
        self.observed = dict(first_rows=list(rows), corrected_rows=list(replaced), warning=flags,
                             locations=source["locations"], saved=saved.details["qty"], writes=self.order.steps.count())
        self.assertEqual(flags, [True]*4, "instruction warning absent")
        self.assertEqual(list(rows), [13, 16])
        self.assertEqual(source["locations"], [["B",14], ["D",14], ["B",17], ["D",17], ["M",18]])
        for token in ("B14", "D14", "B17", "D17"):
            self.assertContains(origin, token)

    def test_merged_detail_and_conflict_never_inherit_a_code_or_remove_neighbor_exceptions(self):
        for tab in ("design", "pack"):
            records = preview(file(instruction()), tab)
            self.assertEqual(records[0]["values"]["item"], "0007")
            self.assertIn("M18", records[0]["context"])
            self.assertNotIn("第 15 行", records[0]["context"])
            self.assertNotIn("第 19 行", records[0]["context"])
            self.assertEqual([r["number"] for r in records], [13, 16], "conflicting item offered")
            self.assertIn("第 14 行", records[0]["context"])
            self.assertIn("第 17 行", records[0]["context"])

    def test_numeric_padding_and_repeated_header_never_change_identifier_roles(self):
        book = load_workbook(BytesIO(instruction(True)))
        sheet = book.active
        sheet["B13"], sheet["B13"].number_format = 7, "0000"
        sheet["D16"], sheet["D16"].number_format = 9, "0000"
        sheet["B14"], sheet["B14"].number_format = 1234, "0000"
        sheet["D12"], sheet["D17"] = "产品编号", "0010"
        raw = BytesIO()
        book.save(raw)
        book.close()
        for tab in ("design", "pack"):
            records = preview(file(raw.getvalue()), tab)
            evidence = {str(r["number"]): [r["values"].get(k) for k in ("item", "customer_part")]
                        for r in records}
            if tab == "design":
                self.observed = dict(offered=evidence)
            self.assertEqual(list(evidence), ["14"], "padded code offered")
            self.assertEqual(evidence["14"][0], "1234")
            for address in ("B13", "D16", "D17", "M18"):
                self.assertIn(address, records[0]["context"])
            self.assertIn("B13 编号含补零格式", records[0]["context"])
            self.assertIn("D16 编号含补零格式", records[0]["context"])

    def test_two_mapping_versions_and_corrected_bytes_keep_their_own_source_cells(self):
        self.path = reverse("enterprise-workbench-sources")
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with self.settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root)):
                first, second = instruction(), instruction(True)
                url, initial = self.upload(self.client, first, "Input.xlsx")
                _, reused = self.upload(self.client, first, "Renamed.xlsx", reuse=True)
                self.assertEqual(initial.pk, reused.pk)
                def map_cells(path, rev, addresses):
                    fields = {"field_" + name: "" for name in FIELD_SCHEMAS["product_identity"]}
                    fields["field_style_number"] = addresses
                    return self.post(self.client, path + "?tab=fields&type=product_identity",
                                     action="save", revision=str(rev), **fields)
                def candidate(path, rev, addresses, codes):
                    response = map_cells(path, rev, addresses)
                    self.assertEqual(response.status_code, 302)
                    for _ in range(2):
                        created = self.post(self.client, response.url, action="candidate", revision=str(rev+1))
                        self.assertEqual(created.status_code, 302)
                    page = self.client.get(response.url)
                    current = page.context["candidate"]
                    points = current.provenance["style_number"]
                    self.assertEqual([(v["sheet_index"],v["coordinate"]) for v in points],
                                     [(1,s.split(":")[1]) for s in addresses.split()])
                    self.assertEqual([v["value"] for v in current.typed_payload["fields"]["style_number"]], codes)
                    return response.url, current
                original, c1 = candidate(url, 0, "1:B13 1:D17", ["0007", "0900"])
                _, c2 = candidate(url, 1, "1:B13 1:B17", ["0007", "0010"])
                self.assertEqual(map_cells(url, 1, "2:B13").status_code, 409)
                replacement, other = self.upload(self.client, second, "Input.xlsx")
                _, c3 = candidate(replacement, 0, "1:B14 1:B16", ["0008", "0009"])
                self.assertNotEqual(other.pk, initial.pk)
                self.assertEqual(self.client.get(original).context["candidate"].pk, c1.pk)
                for record, raw, staged in ((initial,first,c1),(initial,first,c2),(other,second,c3)):
                    self.assertEqual(staged.mapping.workbook_id, record.pk)
                    self.assertEqual(staged.provenance["style_number"][0]["source_sha256"], sha256(raw).hexdigest())
                    route = reverse("enterprise-workbook-download", args=[record.pk])
                    self.assertEqual(b"".join(self.client.get(route).streaming_content), raw)
                    peer, _ = self.verified_client(self.other_owner)
                    self.assertEqual(peer.get(route).status_code, 404)
                self.assertEqual((WorkbookImport.objects.count(), WorkbookPlanSourceCandidate.objects.count()), (2,3))
                self.observed = dict(imports=2, versions=[c.mapping.revision for c in (c1,c2,c3)], peer=404)

    def test_sku_csv_replay_bad_lines_and_corrected_cost_keep_manual_fields(self):
        route = reverse("enterprise-workbench-products")
        def load(text, key):
            return self.client.post(route, dict(csrfmiddlewaretoken=self.csrf, owner_sku_action="import",
                sku_import_key=key, sku_csv=SimpleUploadedFile("test.csv", text.encode("utf-8-sig"))))
        key = uuid4().hex
        first = "SKU,商品名称,采购价CNY\n0007,Ribbon,0\n\n0009,Other,3\n"
        for _ in range(2):
            self.assertEqual(load(first, key).status_code, 200)
        self.assertEqual((OwnerSku.objects.count(), OwnerSkuCostEntry.objects.count()), (2,2))
        sku = OwnerSku.objects.get(owner=self.owner, sku="0007")
        self.assertEqual(sku.cost_entries.get().cost_cny, 0)
        edit = catalog.OwnerSkuCatalogRouteTests.post_form(self.client, route, self.csrf, dict(owner_sku_action="save",
            request_key=uuid4().hex, owner_sku_id=sku.pk, sku="0007", name="Manual", active="yes", size="Keep"))
        self.assertEqual(edit.status_code, 200)
        revised = "SKU,采购价CNY\n0007,4.25\n\n0009,0\n"
        for text, token in (("SKU,SKU,采购价CNY\n0007,0009,7\n", "表头"),
                            (revised.replace("0009,0", "0009,bad"), "第 4 行")):
            self.assertContains(load(text, uuid4().hex), token, status_code=400)
        for invalid in ("Unknown,2", "0009,"):
            content = f"SKU,采购价CNY\n0007,8\n\n{invalid}\n".encode()
            with self.assertRaisesRegex(OwnerSkuCatalogError, "第 4 行"):
                import_owner_skus(self.owner, content, uuid4().hex, mode="ledger_costs")
            self.assertEqual((OwnerSkuImport.objects.count(), OwnerSkuCostEntry.objects.count()), (1, 2))
        self.assertEqual(load(revised, key).status_code, 400)
        key2 = uuid4().hex
        for _ in range(2):
            self.assertEqual(load(revised, key2).status_code, 200)
        sku.refresh_from_db()
        self.assertEqual((sku.name, sku.size), ("Manual", "Keep"))
        self.assertEqual((OwnerSku.objects.count(), OwnerSkuImport.objects.count()), (2, 2))
        self.assertEqual(sorted(sku.cost_entries.values_list("cost_cny", flat=True)), [0, 4.25])
        self.observed = dict(rows=2, receipts=2, initial=0, corrected="4.25", manual=sku.name)

    def test_material_form_exposes_both_real_choices_without_posting_a_material(self):
        for code, name in (("0007", "Ribbon"), ("0007 · Ribbon", "Alternate"), ("0009", "Manual")):
            self.step("design", item=code, name=name, request="Input", spec="Spec", color="Blue",
                      qty=12, per_box=6, sample="Sample")
        page = self.client.get(self.step_url("material"))
        self.assertContains(page, 'value="0007 · Ribbon"')
        self.assertContains(page, 'value="0007"')
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        self.material_html = page.content
