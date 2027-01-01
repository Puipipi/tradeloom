from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku, OwnerSkuCostEntry


class LedgerTransferTests(EmailVerifiedTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="transfer", email="transfer@example.test")
        self.other = User.objects.create_user(username="other", email="other@example.test")
        group = Group.objects.create(name="企业老板")
        group.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
                              codename__in=("view_business_data", "view_all_enterpriseentry")))
        self.owner.groups.add(group)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-workbench-products")
        self.client.get(self.url)

    def send(self, action, text, *, upload=False):
        data = {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
                "owner_sku_action": action, "sku_import_key": uuid4().hex}
        if upload:
            data["sku_csv"] = SimpleUploadedFile("items.csv", text.encode())
        else:
            data["csv_text"] = text
        return self.client.post(self.url, data)

    def test_export_batches_late_escape_and_catalog_history(self):
        import csv
        from io import StringIO
        from unittest.mock import patch

        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.utils import timezone

        def item(code, name="@目标", *, owner=None, active=True, series="春季", sub="蓝"):
            return OwnerSku(owner=owner or self.owner, sku=code, name=name, active=active,
                            series=series, sub_category=sub)

        # Two full export batches and a tail. Hidden special values must not enable the marker.
        names = ['目标, "缎带"\r\n第二行', "'=目标"] + ["目标"] * 49
        items = [item(f"T{i:03d}", name) for i, name in enumerate(names)]
        OwnerSku.objects.bulk_create(list(reversed(items)) + [
            item("T000", owner=self.other), item("Z1", active=False), item("Z2", series="冬季"),
            item("Z3", sub="红"), item("Z4", name="@隐藏"),
        ])
        with patch("django.utils.timezone.now", return_value=timezone.now()):
            for price in (4, 7, 3, 2, 6, 1, 5):
                OwnerSkuCostEntry.objects.create(sku=items[0], pk=f"{price:032x}", request_key=uuid4().hex,
                                                 payload_digest="a" * 64, price=price, price_currency="JPY")

        filters = {"owner_sku_q": "春季", "owner_sku_active": "active"}
        page = self.client.get(self.url, filters)
        self.assertEqual(page.status_code, 200)
        rows = page.context["owner_sku_rows"]
        self.assertEqual([row["sku"] for row in rows], items[:25])
        self.assertEqual([entry.price for entry in rows[0]["cost_history"]], [7, 6, 5, 4, 3])

        columns = ["SKU", "商品名称", "系列", "子系列", "规格", "材质", "在售", "售价", "币种",
                   "采购价CNY", "头程CNY", "预估月销", "佣金%", "HS编码", "退税基数CNY", "退税估算率"]
        expected = [[f"T{i:03d}", name, "春季", "蓝", "", "", "是"] + [""] * 9 for i, name in enumerate(names)]
        expected[0][7:9] = ["7.000000", "JPY"]

        def csv_bytes(records, *, marked=False):
            stream = StringIO(newline="")
            header = columns + (["织贸文本转义_v1"] if marked else [])
            csv.writer(stream).writerows([header, *records])
            return stream.getvalue().encode("utf-8-sig")

        params = dict(filters, ledger_export="csv", ledger_q="目标", ledger_series="蓝", owner_sku_page="2")
        plain = self.client.get(self.url, params)
        self.assertEqual(plain.status_code, 200)
        self.assertEqual(plain.content, csv_bytes(expected))

        # The last matching SKU triggers backfilling an empty marker on every earlier record.
        OwnerSku.objects.filter(pk=items[-1].pk).update(name="@目标")
        OwnerSkuCostEntry.objects.create(sku=items[-1], request_key=uuid4().hex,
                                         payload_digest="b" * 64, hs_code="+5806")
        # No complete market estimates. Filtering every row out must leave a plain header.
        empty = self.client.get(self.url, dict(params, ledger_state="ok", period_market="JP", period_month="2026-11"))
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.content, csv_bytes([]))

        for record in expected:
            record.append("")
        expected[-1][1] = "'@目标"
        expected[-1][13] = "'+5806"
        expected[-1][-1] = "name|hs_code"
        with CaptureQueriesContext(connection) as queries:
            marked = self.client.get(self.url, params)
        self.assertEqual(marked.status_code, 200)
        self.assertEqual(marked.content, csv_bytes(expected, marked=True))

        # Count only these two tables, independently of session, policy and permission checks.
        def reads(model):
            source = "FROM " + connection.ops.quote_name(model._meta.db_table)
            return sum(source in query["sql"] for query in queries)

        self.assertEqual((reads(OwnerSku), reads(OwnerSkuCostEntry)), (1, 3))

    def test_return_filters_precede_all_six_writes_and_replay_receipts(self):
        from urllib.parse import urlencode
        from workbench.models import OwnerSkuImport, OwnerSkuMutation, OwnerSkuPeriod, OwnerSkuPeriodEstimate

        sku = OwnerSku.objects.create(owner=self.owner, sku="BASE", name="原名")
        cost = OwnerSkuCostEntry.objects.create(sku=sku, request_key=uuid4().hex, payload_digest="b" * 64,
                                                price=10, price_currency="USD", cost_cny=4, freight_cny=1, commission=0)
        tables = (OwnerSku, OwnerSkuCostEntry, OwnerSkuImport, OwnerSkuMutation, OwnerSkuPeriod, OwnerSkuPeriodEstimate)

        def snapshot():
            return [list(model.objects.order_by("pk").values()) for model in tables]

        common = dict(period_market="US", period_month="2026-03")
        cases = [
            ("save", dict(request_key=uuid4().hex, sku="MAN", active="yes", cost_cny="3")),
            ("import", dict(sku_import_key=uuid4().hex)),
            ("ledger_catalog", dict(sku_import_key=uuid4().hex, csv_text="SKU,名称\nBASE,新名")),
            ("period_expenses_save", dict(common, ad_spend_cny="10", returns_cny="0", shop_fee_cny="1", other_cny="")),
            ("period_estimate_save", dict(common, period_sku_id=sku.pk, period_cost_entry_id=cost.pk,
                                          period_units="3", period_duty_rate="10%", period_fx_rate="7")),
            ("ledger_costs", dict(sku_import_key=uuid4().hex, csv_text="SKU,采购价CNY\nBASE,8")),
        ]
        for action, payload in cases:
            def post(**filters):
                data = dict(payload, csrfmiddlewaretoken=self.client.cookies["csrftoken"].value,
                            owner_sku_action=action, owner_sku_q="", owner_sku_active="all", owner_sku_page="1")
                data.update(filters)
                if action == "import":
                    data["sku_csv"] = SimpleUploadedFile("a.csv", b"SKU,cost_cny\nNEW,9")
                if action in {"save", "period_expenses_save", "period_estimate_save"}:
                    return self.client.post(self.url, urlencode(data, doseq=True),
                                            content_type="application/x-www-form-urlencoded")
                return self.client.post(self.url, data)

            with self.subTest(action=action):
                before = snapshot()
                for bad in ({"owner_sku_active": ""}, {"owner_sku_page": "0"}, {"owner_sku_q": "x" * 121}):
                    self.assertEqual(post(**bad).status_code, 400)
                    self.assertEqual(snapshot(), before)
                strict = action not in {"save", "import"}
                self.assertEqual(post(owner_sku_page=["1", "2"]).status_code, 403 if strict else 400)
                self.assertEqual(snapshot(), before)
                self.assertEqual(post().status_code, 200)
                saved = snapshot()
                self.assertNotEqual(saved, before)
                repeat = post()
                if action.startswith("period_"):
                    self.assertEqual(repeat.status_code, 200)
                    self.assertEqual([len(rows) for rows in snapshot()], [len(rows) for rows in saved])
                else:
                    self.assertContains(repeat, "本次未重复写入")
                    self.assertEqual(snapshot(), saved)

    def test_catalog_and_costs_are_separate_and_export_scoped(self):
        OwnerSku.objects.create(owner=self.other, sku="AB-OTHER")
        self.assertEqual(self.send("ledger_catalog", "SKU,名称,采购价CNY\nAB-1,=1+1,34\nCD-2,Ribbon,33").status_code, 200)
        self.assertFalse(OwnerSkuCostEntry.objects.exists())
        self.assertEqual(self.send("ledger_costs", "SKU,名称,采购价CNY\nAB-1,Changed,0", upload=True).status_code, 200)
        self.assertEqual(OwnerSkuCostEntry.objects.get().cost_cny, 0)
        self.assertEqual(self.send("ledger_costs", "SKU,采购价CNY\nAB-1,1\nAB-OTHER,2").status_code, 400)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 1)
        response = self.client.get(self.url, {"ledger_export": "csv", "owner_sku_q": "AB-"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        body = response.content.decode("utf-8-sig")
        self.assertIn("AB-1,'=1+1", body)
        self.assertNotIn("CD-2", body)
        self.assertNotIn("AB-OTHER", body)
        selected = self.client.get(self.url, {"ledger_export": "csv", "ledger_q": "ribbon",
                                              "ledger_state": "pend", "period_market": "JP", "period_month": "2026-12"})
        self.assertIn("CD-2", selected.content.decode())
        self.assertNotIn("AB-1", selected.content.decode())
        self.assertEqual(self.send("ledger_costs", "SKU,售价JPY\nCD-2,123").status_code, 200)
        self.assertEqual(OwnerSkuCostEntry.objects.get(sku__sku="CD-2").price_currency, "JPY")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url, {"ledger_export": "csv"}).status_code, 403)
        self.assertEqual(self.send("ledger_catalog", "SKU\nNEW").status_code, 403)

    def test_rebate_cost_import_roundtrip_preserves_zero_and_rejects_partial_pairs(self):
        import csv
        from decimal import Decimal

        columns = "SKU,采购价CNY,退税基数CNY,退税估算率\n"
        original = columns + "A,21,10,1%\nB,30,0,0"
        self.assertEqual(self.send("ledger_catalog", original).status_code, 200)
        self.assertFalse(OwnerSkuCostEntry.objects.exists())
        self.assertEqual(self.send("ledger_costs", original, upload=True).status_code, 200)
        for end in ("B,10,11,", "B,10,,0", "B,10,8,101%", "B,10,7,x"):
            bad = self.send("ledger_costs", columns + "A,12,3,3%\n" + end)
            self.assertContains(bad, "CSV 第 3 行", status_code=400)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 2)
        self.assertEqual(self.send("ledger_costs", columns + "A,22,,").status_code, 200)
        text = self.client.get(self.url, {"ledger_export":"csv"}).content.decode("utf-8-sig")
        values = {r["SKU"]: r for r in csv.DictReader(text.splitlines())}
        self.assertEqual(Decimal(values["A"]["退税基数CNY"]), 10)
        self.assertEqual(Decimal(values["A"]["退税估算率"]), Decimal("0.01"))
        self.assertEqual(Decimal(values["B"]["退税估算率"]), 0)
        self.assertEqual(self.send("ledger_costs", text).status_code, 200)
        entry = OwnerSkuCostEntry.objects.filter(sku__sku="A").latest("created_at")
        self.assertEqual((entry.cost_cny, entry.export_rebate_basis_cny, entry.export_rebate_rate),
                         (22, 10, Decimal("0.01")))

    def test_original_csv_lines_survive_skips_and_no_partial_writes(self):
        from workbench.models import OwnerSkuImport

        known = OwnerSku.objects.create(owner=self.owner, sku="KEEP", name="原名")
        OwnerSku.objects.create(owner=self.owner, sku="EMPTY")
        head = 'SKU,名称,采购价CNY\n,"跨行\n品名",3\n\nKEEP,新名,10\n'
        for action, tail, expected in (
            ("ledger_catalog", "keep,重复,20", "重复"),
            ("ledger_costs", "NEW,不存在,4", "不在当前清单"),
            ("ledger_costs", "NEW,金额写错,X", "有效数字"),
            ("ledger_costs", "EMPTY,空, ", "没有可登记"),
        ):
            for upload in (False, True):
                with self.subTest(action=action, tail=tail, upload=upload):
                    response = self.send(action, head + tail, upload=upload)
                    self.assertContains(response, "CSV 第 6 行", status_code=400)
                    self.assertContains(response, expected, status_code=400)
        known.refresh_from_db()
        self.assertEqual(known.name, "原名")
        self.assertFalse(OwnerSkuImport.objects.exists())
        self.assertFalse(OwnerSkuCostEntry.objects.exists())

    def test_pasted_catalog_and_costs_with_empty_browser_file_field(self):
        def post(action, text, file_field):
            return self.client.post(self.url, {
                "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
                "owner_sku_action": action, "sku_import_key": uuid4().hex,
                "csv_text": text, "sku_csv": file_field,
            })

        catalog = "SKU,商品名称\nQA-17,缎带"
        costs = "SKU,采购价CNY\nQA-17,3.6"
        self.assertEqual(post("ledger_catalog", catalog, "").status_code, 200)
        self.assertEqual(post("ledger_costs", costs, "").status_code, 200)
        self.assertEqual(OwnerSkuCostEntry.objects.get().sku.sku, "QA-17")
        self.assertEqual(post("ledger_costs", "", "").status_code, 400)
        for extra in ("not-a-file", ["", ""], ["", SimpleUploadedFile("x.csv", costs.encode())]):
            self.assertEqual(post("ledger_costs", costs, extra).status_code, 403)
        self.assertEqual(post("ledger_costs", costs, SimpleUploadedFile("x.csv", costs.encode())).status_code, 400)
        self.assertEqual(OwnerSkuCostEntry.objects.count(), 1)
