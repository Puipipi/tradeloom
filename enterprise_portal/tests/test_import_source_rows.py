"""Physical source lines, explicit workbook remap and owner-only CSV replay."""
import csv
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from enterprise_portal.models import (
    WorkbookCandidateLink, WorkbookFieldMapping, WorkbookImport, WorkbookProductionCandidate,
)
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuImport, Product, ProductRevision, Task, TaskFile

from . import test_owner_supplier_quotes as suppliers
from . import test_owner_sku_transfer as ledger, test_product_import as products, test_source_fields as fields


class ProductRowTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(products.EnterpriseProductImportTests.setUpTestData.__func__)
    token_for = products.EnterpriseProductImportTests.token_for
    submit = products.EnterpriseProductImportTests.submit
    assert_empty = products.EnterpriseProductImportTests.assert_empty

    def setUp(self):
        super().setUp()
        self.media = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(MEDIA_ROOT=self.media))
        self.products_url = reverse("enterprise-workbench-products")
        self.client.force_login(self.owner)

    def test_product_error_reopens_both_disclosures(self):
        page = self.client.get(self.products_url)
        self.assertEqual(page.status_code, 200)

        def expanded(response, selector):
            tags = re.findall(r"<details\b[^>]*" + re.escape(selector) + r"[^>]*>", response.content.decode())
            self.assertEqual(len(tags), 1)
            return bool(re.search(r"\sopen(?:\s|=|>)", tags[0]))

        outer = 'id="sku-body"'
        inner = 'data-testid="import-products-link"'
        self.assertFalse(expanded(page, outer))
        self.assertFalse(expanded(page, inner))
        token = page.context["product_import_token"]
        states = []
        for text, reason in [
            ("sku,name\n0007,Ribbon\n", "缺少表头"),
            (products.HEADERS + "\nA,B,C,D,E,F,\n\nA,X,C,D,E,F,\n", "SKU 与前面的商品重复"),
        ]:
            rejected = self.submit(token, csv_file=products.csv_upload(text.encode()))
            self.assertContains(rejected, reason, status_code=400)
            self.assertContains(rejected, 'role="alert" data-testid="product-import-error"', count=1, status_code=400)
            self.assertContains(rejected, 'id="products-csv" name="products_csv"', status_code=400)
            states.append([expanded(rejected, outer), expanded(rejected, inner)])
            self.assert_empty()
            token = rejected.context["product_import_token"]
        self.assertFalse(expanded(self.client.get(self.products_url), outer))
        self.observed = dict(disclosures=states)
        self.assertEqual(states, [[True, True], [True, True]], "closed import parent")

    def test_product_csv_shape_and_existing_duplicate_policy(self):
        from workbench.services import CSV_FIELDS, UploadValidationError, WorkbenchService

        service = WorkbenchService()
        data = (products.HEADERS + '\r\n\r\nA,"Blue\r\nBand",C,D,E,F,\r\n\r\na,Second,C,D,E,F,').encode("utf-8-sig")
        plain = service.parse_csv(data)
        self.assertEqual(plain, service.parse_csv(data, strict=True, max_rows=2))
        self.assertEqual([list(row) for row in plain], [list(CSV_FIELDS)] * 2)
        self.assertEqual([row["sku"] for row in plain], ["A", "a"])
        self.assertEqual(plain[0]["name"], "Blue\r\nBand")
        with self.assertRaisesRegex(UploadValidationError, "最多允许 1 行商品"):
            service.parse_csv(data, strict=True, max_rows=1)
        with self.assertRaisesRegex(UploadValidationError, "重复列"):
            service.parse_csv((products.HEADERS + ",sku\n").encode(), strict=True)
        response = self.submit(self.token_for(self.client), csv_file=products.csv_upload(data))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(Product.objects.order_by("position").values_list("sku", flat=True)), ["A", "a"])
        self.assertEqual(Task.objects.get().status, "awaiting_confirmation")

    def test_single_and_multiline_source_numbers(self):
        token = self.token_for(self.client)
        prefix = products.HEADERS + "\n0007,First,Band,Cotton,M,Blue,\n"
        lines = []
        for separator, name in (("", "Again"), ("\n", "Again"), ("\n", '"A\nB"')):
            text = prefix + separator + "0007," + name + ",Band,Cotton,L,Red,"
            response = self.submit(token, csv_file=products.csv_upload(text.encode()))
            self.assertContains(response, "SKU 与前面的商品重复", status_code=400)
            lines.append(re.findall(r"CSV 第 (\d+) 行", response.content.decode()))
            self.assert_empty()
            token = response.context["product_import_token"]
        self.observed = dict(lines=lines)
        self.assertEqual(lines, [["3"], ["4"], ["5"]], "wrong duplicate line")

    def test_original_lines_and_retry(self):
        token = self.token_for(self.client)
        prefix = products.HEADERS + '\r\n0007,"Ribbon\r\nBlue",Band,Cotton,M,Blue,\r\n\r\n\r\n'
        issues = [
            ("0007,Duplicate,Band,Cotton,L,Red,", "SKU 与前面的商品重复"),
            (",,,,,,", "没有商品资料"),
            ("X" * 121 + ",Long,Band,Cotton,L,Red,", "货号过长"),
            ("7,Short", "列数与表头不一致"),
        ]
        lines = []
        for tail, reason in issues:
            response = self.submit(token, csv_file=products.csv_upload((prefix + tail).encode()))
            self.assertContains(response, 'data-testid="product-import-error"', status_code=400)
            self.assertContains(response, reason, status_code=400)
            lines.append(re.findall(r"CSV 第 (\d+) 行", response.content.decode()))
            self.assert_empty()
            token = response.context["product_import_token"]

        corrected = (prefix + "7,Other,Band,Cotton,L,Red,").encode()
        for _ in range(2):
            response = self.submit(token, csv_file=products.csv_upload(corrected))
            task = Task.objects.get()
            self.assertRedirects(response, reverse("enterprise-batch-detail", args=[task.pk]))
        self.assertEqual(task.status, "awaiting_confirmation")
        skus = list(Product.objects.order_by("position").values_list("sku", flat=True))
        self.assertEqual(skus, ["0007", "7"])
        self.assertTrue(all(item.missing_fields == ["图片"] for item in Product.objects.all()))
        self.assertEqual((ProductRevision.objects.count(), TaskFile.objects.count()), (2, 1))
        self.assertEqual((self.media / TaskFile.objects.get(kind="source_csv").stored_name).read_bytes(), corrected)
        self.assertEqual(list(Product.objects.order_by("position").values_list("position", flat=True)), [0, 1])
        blocked = self.client.get(reverse("enterprise-batch-csv", args=[task.pk]))
        self.assertContains(blocked, "请先确认全部产品资料", status_code=409)
        self.observed = dict(lines=lines, rejected=len(issues), skus=skus, pending=task.status, export=blocked.status_code)
        self.assertEqual(lines, [["6"]] * len(issues), "wrong CSV source lines")


class LedgerRowTests(EmailVerifiedTestCase):
    setUp = ledger.LedgerTransferTests.setUp

    def send(self, key, text, *, catalog=False):
        data = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value, "sku_import_key": key,
                "owner_sku_action": "ledger_catalog" if catalog else "ledger_costs"}
        if catalog:
            data["csv_text"] = text
        else:
            data["sku_csv"] = SimpleUploadedFile("cost.csv", text.encode("utf-8-sig"))
        return self.client.post(self.url, data)

    def test_header_correction_partial_retry_and_export(self):
        OwnerSku.objects.create(owner=self.other, sku="0007", name="Private")
        key = uuid4().hex
        rejected = self.send(key, "SKU,货号,名称\n0007,7,Ribbon", catalog=True)
        self.assertContains(rejected, "同一个字段不能出现多个表头", status_code=400)
        self.assertFalse(OwnerSkuImport.objects.exists())
        self.assertFalse(OwnerSku.objects.filter(owner=self.owner).exists())
        catalog = "SKU,名称\n0007,Ribbon\n\n,Skipped\n7,Band\n"
        added = self.send(key, catalog, catalog=True)
        self.assertContains(added, "新增 2 个商品")
        self.assertContains(added, "跳过 1 行")
        self.assertContains(self.send(key, catalog, catalog=True), "未重复写入")

        first, second = uuid4().hex, uuid4().hex
        header = "SKU,采购价CNY\n"
        initial = header + "0007,0\n"
        for bad, reason in (("7,bad", "必须是有效数字"), ("Unknown,4.25", "不在当前清单"),
                            ("7,", "没有可登记"), ("0007,1", "与前面行重复")):
            error = self.send(first, initial + "\n" + bad)
            self.assertContains(error, "CSV 第 4 行", status_code=400)
            self.assertContains(error, reason, status_code=400)
            self.assertFalse(OwnerSkuCostEntry.objects.exists())
            self.assertEqual(OwnerSkuImport.objects.count(), 1)
        self.assertContains(self.send(first, initial), "登记 1 条成本")
        self.assertContains(self.send(first, initial), "未重复写入")
        corrected = header + "\n\n7,4.25\n"
        self.assertContains(self.send(first, corrected), "不能替换", status_code=400)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 1)
        self.assertContains(self.send(second, corrected), "登记 1 条成本")
        self.assertContains(self.send(second, corrected), "未重复写入")
        result = self.client.get(self.url, {"ledger_export": "csv"})
        self.assertEqual(result.status_code, 200)
        rows = csv.DictReader(StringIO(result.content.decode("utf-8-sig")))
        actual = [(r["SKU"], r["商品名称"], r["采购价CNY"]) for r in rows]
        self.assertEqual(actual, [("0007", "Ribbon", "0.000000"), ("7", "Band", "4.250000")])
        receipts = list(OwnerSkuImport.objects.filter(owner=self.owner).order_by("-added")
                        .values_list("added", "updated", "skipped", "cost_entries"))
        self.assertEqual(receipts, [(2, 0, 1, 0), (0, 0, 0, 1), (0, 0, 0, 1)])
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 2)
        self.observed = dict(receipts=receipts, csv=actual, rejected_line=4)


class WorkbookRowTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fields.EnterpriseSourceFieldTests.setUpTestData.__func__)
    upload = fields.EnterpriseSourceFieldTests.upload
    mapping_form = fields.EnterpriseSourceFieldTests.mapping_form

    def test_corrected_mapping_preserves_blank_rows_and_rejection(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(self.settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=fields.initialize_test_store(root)))
        self.client.force_login(self.owner)
        self.source_list = reverse("enterprise-workbench-sources")
        book = Workbook()
        book.active["C2"] = "Other sheet"
        sheet = book.create_sheet("Lines")
        sheet.append(["Supplier", None, "Reference", "Quantity"])
        sheet.append(["Old-A", None, "0007", 0])
        sheet["A5"], sheet["C5"], sheet["D5"] = "Old-B", "7", 4.25
        stream = BytesIO()
        book.save(stream)
        book.close()
        self.content = stream.getvalue()
        path = self.upload(name="Rows.xlsx")
        record = WorkbookImport.objects.get()
        preview = self.client.get(path + "?sheet=2")
        self.assertEqual(preview.status_code, 200)
        self.assertRegex(preview.content.decode(), r'<th[^>]*>2</th><td>Old-A</td><td></td><td>0007</td><td>0</td>')
        self.assertRegex(preview.content.decode(), r'<th[^>]*>5</th><td>Old-B</td><td></td><td>7</td><td>4\.25</td>')
        grid = dict(preview.context["rows"])
        self.assertEqual(grid[1][:4], ["Supplier", "", "Reference", "Quantity"])
        self.assertEqual([grid[n][2:4] for n in range(2, 6)], [["0007", "0"], ["", ""], ["", ""], ["7", "4.25"]])
        uri = path + "?tab=fields"

        def save(previous, cells):
            return self.client.post(uri, self.mapping_form(previous, source_order_reference=cells))

        def stage(previous, column, expected):
            cells = [column + "2", column + "5"]
            response = save(previous, " ".join("2:" + cell for cell in cells))
            self.assertEqual(response.status_code, 302)
            for _ in range(2):
                posted = self.client.post(response.url, {"action": "candidate", "revision": str(previous + 1)})
                self.assertEqual(posted.status_code, 302)
            page = self.client.get(response.url)
            candidate = page.context["candidate"]
            self.assertEqual(candidate.mapping.revision, previous + 1)
            self.assertEqual(candidate.mapping.workbook_id, record.pk)
            points = candidate.provenance["source_order_reference"]
            self.assertEqual([(p["sheet_index"], p["coordinate"]) for p in points], [(2, cell) for cell in cells])
            self.assertEqual({p["source_sha256"] for p in points}, {sha256(self.content).hexdigest()})
            values = candidate.typed_payload["fields"]["source_order_reference"]
            self.assertEqual([v["value"] for v in values], expected)
            return response.url, candidate

        old, first = stage(0, "A", ["Old-A", "Old-B"])
        invalid = save(1, "2:C2 2:C3")
        self.assertContains(invalid, "找不到选定的工作表或单元格", status_code=422)
        self.assertEqual(WorkbookFieldMapping.objects.get().revision, 1)
        current, second = stage(1, "C", ["0007", "7"])
        links = path + "?tab=links"
        decision = dict(left=first.mapping_id, right=second.mapping_id, request_id=uuid4(),
                        decision="rejected", reason="Distinct identifiers")
        self.assertEqual(self.client.post(links, decision).status_code, 302)
        replay = dict(decision, left=second.mapping_id, right=first.mapping_id)
        self.assertEqual(self.client.post(links, replay).status_code, 302)
        self.assertEqual(self.client.post(links, dict(decision, decision="confirmed")).status_code, 409)
        self.assertURLEqual(save(1, "2:C2 2:C5").url, current)
        self.assertContains(save(1, "2:A2 2:A5"), "字段映射已更新", status_code=409)
        self.assertEqual(self.upload(name="Replay.xlsx"), path)
        for url, saved in ((old, first), (current, second)):
            reopened = self.client.get(url).context["candidate"]
            self.assertEqual((reopened.pk, reopened.provenance, reopened.typed_payload),
                             (saved.pk, saved.provenance, saved.typed_payload))
        self.assertContains(self.client.get(links), "本组最新判断 · 否决此关联", count=1)

        original = self.client.get(reverse("enterprise-workbook-download", args=[record.pk]))
        self.assertEqual(b"".join(original.streaming_content), self.content)
        export = self.client.get(path + "?sheet=2&export=xlsx")
        self.assertEqual(export.status_code, 200)
        review = load_workbook(BytesIO(export.content), read_only=True)
        self.addCleanup(review.close)
        rows = list(review["区域核对"].iter_rows(min_row=3, max_row=8, max_col=5, values_only=True))
        self.assertEqual(rows[0], ("行 / 列", "A", "B", "C", "D"))
        self.assertEqual(rows[1][3:], ("Reference", "Quantity"))
        actual = [(r[0], r[3], r[4]) for r in rows[2:]]
        self.assertEqual(actual, [(2, "0007", 0), (3, None, None), (4, None, None), (5, "7", 4.25)])
        self.assertEqual(WorkbookImport.objects.count(), 1)
        self.assertEqual((WorkbookFieldMapping.objects.count(), WorkbookProductionCandidate.objects.count()), (2, 2))
        self.assertEqual(WorkbookCandidateLink.objects.get().decision, "rejected")
        self.assertFalse(OwnerSku.objects.exists() or Product.objects.exists())
        self.observed = dict(sheet=2, xlsx=actual, mapping_versions=2, rejected_links=1, invalid=invalid.status_code)


class ProductAndLedgerRowTests(EmailVerifiedTestCase):
    """The separate catalog and product forms share a route but have distinct validation."""
    setUpTestData = classmethod(suppliers.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = suppliers.OwnerSupplierQuoteTests.verified_client

    def query(self, kind, **args):
        return self.client.get(reverse("enterprise-assistant-records"), dict(kind=kind, **args),
                               HTTP_X_TRADELOOM_REVISION=ui_policy_snapshot(self.owner)["ui_revision"])

    def test_sku_identity_and_batch_diagnostic(self):
        self.client, self.csrf = self.verified_client()
        url = reverse("enterprise-workbench-products")
        key = uuid4().hex
        def submit(content,mode="ledger_catalog",token=key):
            return self.client.post(url, dict(csrfmiddlewaretoken=self.csrf, owner_sku_action=mode,
                                              sku_import_key=token,csv_text=content))
        text = "SKU,名称\n0007,Ribbon\n\n7,Band\n"
        self.assertContains(submit(text),"新增 2 个商品")
        self.assertContains(submit(text),"未重复写入")
        self.assertEqual(OwnerSku.objects.count(),2)
        for bad,reason in (("7,","没有可登记"),("Missing,11","不在当前清单")):
            error = submit("SKU,采购价CNY\n0007,0\n\n" + bad, "ledger_costs", uuid4().hex)
            self.assertContains(error,"CSV 第 4 行",status_code=400)
            self.assertContains(error,reason,status_code=400)
        self.assertFalse(OwnerSkuCostEntry.objects.exists())
        self.assertEqual(OwnerSkuImport.objects.count(),1)
        self.assertContains(submit("SKU,采购价CNY\n0007,0\n","ledger_costs",uuid4().hex),"登记 1 条成本")
        self.assertEqual(OwnerSkuCostEntry.objects.get().cost_cny,0)
        OwnerSku.objects.create(owner=self.other_owner, sku="0007",name="Separate")
        for code, expected in [("0007","Ribbon"),("7","Band")]:
            self.assertEqual(self.query("sku",key=code).json()["item"]["name"],expected)
        self.assertIsNone(self.query("sku",key="007").json()["item"])
        token = self.client.get(url).context["product_import_token"]
        source = "sku,name,category,material,size,color,image_filename\n0007,Ribbon,A,B,C,D,\n\n0007,Other,A,B,C,D,\n"
        self.assertEqual(source.splitlines()[3].split(",")[0],"0007")
        result = self.client.post(url, dict(csrfmiddlewaretoken=self.csrf,import_token=token,title="Fixture",
                                            products_csv=SimpleUploadedFile("case.csv",source.encode())))
        self.assertContains(result, "SKU 与前面的商品重复", status_code=400)
        self.assertFalse(Task.objects.exists())
        self.assertFalse(Product.objects.exists() or TaskFile.objects.exists() or ProductRevision.objects.exists())
        self.assertEqual(OwnerSkuImport.objects.count(), 2)
        self.assertEqual(OwnerSkuCostEntry.objects.get().cost_cny, 0)
        lines = re.findall(r"CSV 第 (\d+) 行", result.context["product_import_error"])
        self.assertEqual(len(lines), 1)
        self.observed = dict(catalog=["0007","7"], cost=0, ledger_error_line=4, product_duplicate_actual=4,
                             product_duplicate_reported=int(lines[0]), product_rejected=result.status_code)
        self.assertEqual(lines, ["4"], "wrong product duplicate line")
