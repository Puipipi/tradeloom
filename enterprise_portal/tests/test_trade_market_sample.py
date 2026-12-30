"""Synthetic supplied market evidence only, with no provider or upload."""
from django.urls import reverse

from enterprise_portal.models import TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures
from . import test_trade_handoff as flow


class MarketSampleTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, token = self.verified_client()
        self.url = reverse("enterprise-trade-operations") + "?report=styles"
        self.data = dict(action="market_sample", source="合成样本集 2 · 表 3", coverage="模拟渠道 5米卷",
                         start="2025-03-01", end="2025-03-31", comparable="on", csrfmiddlewaretoken=token)
        self.a = "甲地\tR1\t缎带\t节庆\t涤纶\t红\t标准\t卷\t8"
        self.b = "甲地\tR2\t缎带\t简约\t棉\t白\t精品\t卷\t2"

    def post(self, *rows, **changes):
        return self.client.post(self.url, self.data | {"samples": "\n".join(rows)} | changes)

    def test_independent_regions_attribute_count_and_sales_leaders(self):
        page = self.post(self.a, self.b, self.a.replace("甲地", "乙地"), self.b.replace("甲地", "乙地")[:-1]+"8")
        self.assertContains(page, "合成样本集 2 · 表 3")
        self.assertContains(page, "2025-03-01 至 2025-03-31")
        self.assertContains(page, "模拟渠道 5米卷")
        self.assertContains(page, "并列：R1、R2")
        first, second = page.context["market_regions"]
        self.assertEqual((first["leaders"], second["leaders"]), (["R1"], ["R1", "R2"]))
        self.assertEqual(dict(first["dimensions"])["品类"], [("缎带", 2, 10)])
        for name in ("节庆", "涤纶", "红", "标准"):
            self.assertContains(page, name + " · 1 款 · 售出 8 卷")
        self.assertNotIn("style_page", page.context)
        self.assertFalse(TradeStep.objects.exists())
        self.assertNotContains(self.client.get(self.url), "合成样本集")

    def test_no_sales_ranking_for_missing_zero_or_single_product(self):
        for rows in ((self.a,), (self.a, self.b[:-1]+"-"), (self.a[:-1]+"0", self.b[:-1]+"0")):
            self.assertFalse(self.post(*rows).context["market_regions"][0]["leaders"])
        page = self.post(self.a[:-1]+"-", self.b[:-1]+"-", comparable="", source="<synthetic>")
        self.assertContains(page, "销量不全，仅比较样品款数")
        self.assertContains(page, "&lt;synthetic&gt;")
        self.assertNotContains(page, "售出 0 卷")

    def test_unknown_volume_is_not_zero_and_only_blocks_its_own_region(self):
        result = self.post(self.a, self.b[:-1]+"0", self.a.replace("甲地", "乙地"),
                           self.b.replace("甲地", "乙地")[:-1]+"-")
        full, partial = result.context["market_regions"]
        self.assertEqual((full["leaders"], full["known"]), (["R1"], 2))
        self.assertEqual((partial["leaders"], partial["known"]), ([], 1))
        self.assertEqual(dict(partial["dimensions"])["品类"], [("缎带", 2, None)])
        self.assertContains(result, "白 · 1 款 · 售出 0 卷", count=1)

    def test_invalid_batches_never_produce_partial_results(self):
        many = "\n".join(self.a.replace("R1", str(i)) for i in range(101))
        for fields in (dict(source=" "), dict(end="2025-02-01"), dict(end="2099-01-01"),
                       dict(comparable=""), dict(samples=many), dict(samples="x"*16001),
                       dict(samples=self.a[:-1]+"1.25"), dict(samples=self.a[:-1]+"-7"),
                       dict(samples=self.a+"\n"+self.b.replace("卷", "件")),
                       dict(samples=self.a+"\n"+self.a.replace("R1", "ｒ１")), dict(samples="甲地\t金额")):
            with self.subTest(case=list(fields)):
                result = self.post(self.a, **fields)
                self.assertTrue(result.context["market_form"].errors)
                self.assertNotIn("market_regions", result.context)

    def test_restrict_route_roles_and_ambiguous_submissions(self):
        for fields in (dict(samples=[self.a, self.b]), dict(action=["market_sample"]*2),
                       dict(comparable=["off", "on"]), dict(csrfmiddlewaretoken="")):
            self.assertEqual(self.post(self.a, **fields).status_code, 403)
        fields = self.data | {"samples": self.a}
        self.assertEqual(self.client.post(reverse("enterprise-trade-shipping")+"?report=styles", fields).status_code, 403)
        reader = EmailVerifiedClient()
        reader.force_login(self.registrar)
        self.assertEqual(reader.post(self.url, fields).status_code, 403)
        self.assertEqual(reader.get(self.url).status_code, 403)


    def test_country_comparison_uses_category_totals_and_local_denominators(self):
        # In A the best single SKU is R3, while R1 + R2 lead as a category.
        page = self.post(self.a, self.b, "甲地\tR3\t织带\t简约\t棉\t白\t精品\t卷\t9",
                         "乙地\tR1\t缎带\t节庆\t涤纶\t红\t标准\t卷\t1",
                         "乙地\tR3\t织带\t简约\t棉\t白\t精品\t卷\t3")
        self.assertContains(page, "甲地 · 缎带 · 10/19 卷（52.63%）")
        self.assertContains(page, "乙地 · 织带 · 3/4 卷（75.00%）")
        self.assertContains(page, "乙地 · 缎带 · 1/4 卷（25.00%）")
        self.assertContains(page, "相差 27.63 个百分点")
        for name in ("简约", "棉", "白", "精品"):
            self.assertContains(page, f"甲地 · {name} · 11/19 卷（57.89%）")
        self.assertContains(page, "相差 17.11 个百分点")
        self.assertEqual(page.context["market_regions"][0]["leaders"], ["R3"])
        self.assertFalse(TradeStep.objects.exists())
        self.assertNotContains(self.client.get(self.url), "甲地 · 缎带")

    def test_incomplete_traits_do_not_win_or_erase_other_dimensions(self):
        page = self.post(self.a.replace("红", "未知"), self.b,
                         self.a.replace("甲地", "乙地"), self.b.replace("甲地", "乙地"))
        self.assertContains(page, "甲地 · 颜色：未披露 1 款，涉及 8/10 卷")
        self.assertNotContains(page, "甲地 · 白 · 2/10")
        self.assertContains(page, "甲地 · 风格")
        self.assertContains(page, "甲地 · 节庆 · 8/10 卷（80.00%）")
        self.assertContains(page, "甲地 · 品类：仅一种取值")
        self.assertContains(page, "各地占比相同")
        self.assertNotContains(page, "颜色 · 同口径对照")

    def test_scope_not_just_shared_units_or_labels(self):
        page = self.post(self.a, self.b, self.a.replace("甲地", "乙地"),
                         self.b.replace("甲地", "乙地").replace("白", "蓝"),
                         self.a.replace("甲地", "丙地"), self.b.replace("甲地", "丙地")[:-1]+"-",
                         self.a.replace("甲地", "丁地")[:-1]+"0", self.b.replace("甲地", "丁地")[:-1]+"0")
        self.assertNotContains(page, "颜色 · 同口径对照")
        self.assertContains(page, "风格 · 同口径对照")
        self.assertContains(page, "丙地 · 销量不全")
        self.assertContains(page, "丁地 · 没有正销量")
        self.assertContains(page, "丙地 · 总量未知")
        self.assertContains(page, "丁地 · 实销 0 卷")
        self.assertNotContains(page, "丙地 · 节庆 ·")
        self.assertNotContains(page, "丁地 · 节庆 ·")
        self.assertContains(page, "取值不一致")

    def test_exact_ties_escaping_and_zero_sales_bucket(self):
        rows = [self.a, self.b[:-1]+"8"]
        page = self.post(*rows, self.a.replace("甲地", "<B>"), self.b.replace("甲地", "<B>")[:-1]+"0")
        self.assertContains(page, "甲地 · 颜色：并列")
        self.assertContains(page, "甲地 · 白 · 8/16 卷（50.00%）")
        self.assertContains(page, "甲地 · 红 · 8/16 卷（50.00%）")
        self.assertContains(page, "&lt;B&gt; · 白 · 0/8 卷（0.00%）")
        self.assertNotContains(page, "<B>")
        self.assertContains(page, "相差 50.00 个百分点")

    def test_three_regions_equal_high_shares_despite_different_volumes(self):
        page = self.post(self.a, self.b,
                         self.a.replace("甲地", "乙地")[:-1]+"4", self.b.replace("甲地", "乙地")[:-1]+"1",
                         self.a.replace("甲地", "丙地")[:-1]+"1", self.b.replace("甲地", "丙地")[:-1]+"3")
        self.assertContains(page, "甲地 · 红 · 8/10 卷（80.00%） · 并列最高")
        self.assertContains(page, "乙地 · 红 · 4/5 卷（80.00%） · 并列最高")
        self.assertContains(page, "相差 55.00 个百分点")
        self.assertNotContains(page, "丙地 · 红 · 1/4 卷（25.00%） · 并列最高")

    def test_no_cross_group_or_extrapolation_from_single_product(self):
        page = self.post(self.a, self.b.replace("甲地", "乙地"))
        self.assertContains(page, "暂无可对照的地区组")
        self.assertContains(page, "甲地 · 品类：仅一种取值")
        self.assertNotContains(page, "同口径对照")
        self.assertContains(page, "不代表行业销量或消费者偏好")

    def test_rounding_never_creates_ties_or_false_unanimity(self):
        page = self.post(self.a[:-1]+"999999999", self.b[:-1]+"999999998",
                         self.a.replace("甲地", "乙地")[:-1]+"999999998",
                         self.b.replace("甲地", "乙地")[:-1]+"999999999")
        self.assertNotContains(page, "甲地 · 颜色：并列")
        self.assertContains(page, "相差不足 0.01 个百分点")
        self.assertNotContains(page, "各地占比相同")


class MarketGroupingTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def test_region_filter_and_invoice_cohorts_agree_across_market_case(self):
        from decimal import Decimal
        from enterprise_portal.models import TradeOrder
        from enterprise_portal.trade_attributes import THEMES

        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        today = flow.day()
        last_year = today.replace(year=today.year - 1, month=1, day=1)

        def invoice(index, market, qty, price, *, issued=today, currency="USD", theme=THEMES[0]):
            self.order = TradeOrder.objects.create(owner=self.owner, number=str(index), customer="Test",
                                                   market=market, currency=currency, due=flow.day(10))
            design = self.step("design", item="S", name="Test", request="Test", spec="Test", color="Blue",
                               qty=qty, per_box=5, sample="Ref", theme=theme)
            self.step("contract", contract=str(index), amount=qty*price, deposit=0, balance_date=flow.day(4), terms="Test")
            self.step("pack", action="booking_info", shipper="Sender", consignee="Buyer", load_port="A",
                      unload_port="B", equipment="Test", terms="FOB A", payment_terms="Test", source="Test")
            self.step("pack", action="invoice_info", invoice_no=str(index), issued=issued, buyer="Buyer",
                      seller="Seller", sale_terms="Test", sale_source="Test", extra=0, deduction=0,
                      **{f"sale_{design.pk}": price})

        invoice(1, "North", 6, 2, issued=last_year)
        for i in range(1, 5):
            invoice(i + 1, "north" if i % 2 else "NORTH", i, i)
        invoice(6, "north", 10, 5, theme=THEMES[1])
        invoice(7, "North", 4, 8, currency="EUR")
        invoice(8, "North-East", 7, 21)
        page = self.client.get(self.ops, {"report": "styles", "sold": "on", "trend": "theme", "region": "nOrTh"})
        self.assertEqual(page.context["style_page"].paginator.count, 7)
        self.assertCountEqual([(c, n, price) for _, c, n, price in page.context["averages"]],
                              [("USD", 26, Decimal(92)/26), ("EUR", 4, 8)])
        rows = [r for r in page.context["trend_page"] if r["year"] == today.year and r["currency"] == "USD"
                and r["group"] == THEMES[0]]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["qty"], row["share"], row["previous"], row["n"]), (10, 50, 6, 4))
        self.assertEqual((row["low"], row["middle"], row["high"]), (Decimal("1.75"), Decimal("2.5"), Decimal("3.25")))
        self.assertRegex(page.content.decode(), r"<td>1\.750* 至 3\.250*</td>")
        self.assertEqual({r["order"].market for r in page.context["style_page"]}, {"North", "north", "NORTH"})

    def test_case_does_not_merge_other_markets_missing_labels_or_dimensions(self):
        from decimal import Decimal
        from types import SimpleNamespace
        from enterprise_portal.trade_style_report import annual

        def line(market, motif):
            return dict(order=SimpleNamespace(market=market, currency="USD"), sale=Decimal(1),
                        design=dict(motif=motif, qty=1), issued="2025-02-01")

        rows = annual([line(" North ", "X"), line("NORTH", "X"), line("north", "x"),
                       line("", "X"), line("North-East", "X")], "motif")
        self.assertCountEqual([(r["market"], r["group"], r["qty"]) for r in rows],
                              [("North", "X", 2), ("North", "x", 1), ("", "X", 1), ("North-East", "X", 1)])
        self.assertTrue(all("low" not in r for r in rows))
