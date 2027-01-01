"""Rendered external annual evidence, kept separate from invoices and listed prices."""
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures


class AnnualMarketTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, token = self.verified_client()
        self.url = reverse("enterprise-trade-operations") + "?report=styles"
        self.fields = dict(action="market_annual", annual_source="合成月报汇编 <第4卷> 页5",
                           annual_market="合成目标国", annual_scope="同一渠道 5 米缎带 含税不含运费",
                           annual_unit="卷", annual_confirm="on", csrfmiddlewaretoken=token)
        self.rows = ["2024\tA\t大红\t雪花\t节庆\tUSD\t成交\t6\t1",
                     "2024\tB\t大红\t雪花\t节庆\tUSD\t成交\t2\t2",
                     "2024\tC\t大绿\t条纹\t复古\tUSD\t成交\t1\t3",
                     "2024\tD\t大绿\t条纹\t复古\tUSD\t成交\t1\t4"]

    def post(self, *rows, **changes):
        return self.client.post(self.url, self.fields | {"annual_rows": "\n".join(rows)} | changes)

    def test_visible_and_separate(self):
        self.assertContains(self.client.get(self.url), 'value="market_annual"')
        page = self.post(*self.rows, "2024\tE\t金\t花\t复古\tUSD\t标价\t-\t999")
        for phrase in ("合成目标国", "合成月报汇编 &lt;第4卷&gt; 页5", "同一渠道 5 米缎带",
                       "2024 年 · USD", "大红", "雪花", "节庆", "8/10 卷（80.00%）",
                       "1.75 至 3.25 USD/卷", "标价 1 行", "广交会"):
            self.assertContains(page, phrase)
        self.assertNotIn("market_regions", page.context)
        self.assertNotIn("trend_page", page.context)
        self.assertFalse(TradeStep.objects.exists())
        self.assertNotContains(self.client.get(self.url), "合成目标国")
        group, = page.context["annual_groups"]
        self.assertEqual((group["n"], group["total"], group["middle"]), (4, 10, Decimal("2.5")))
        self.assertEqual((group["low"], group["high"]), (Decimal("1.75"), Decimal("3.25")))

    def test_distributions_and_previous_year_by_currency(self):
        prior = [r.replace("2024", "2023").rsplit("\t", 2)[0]+"\t1\t7" for r in self.rows]
        euro = [r.replace("USD", "EUR").replace("2024", "2022") for r in self.rows]
        page = self.post(*prior, *self.rows, *euro, "2024\tX\t蓝\t星\t夏\tEUR\t成交\t50\t70")
        groups = {(r["year"], r["currency"]): r for r in page.context["annual_groups"]}
        self.assertEqual(len(groups), 4)
        self.assertContains(page, "上年 2/4 卷（50.00%）")
        self.assertContains(page, "上升 30.00 个百分点")
        self.assertContains(page, "下降 30.00 个百分点")
        self.assertContains(page, "并列领先")
        self.assertIsNone(groups[2024, "EUR"]["low"])
        self.assertEqual(groups[2024, "EUR"]["total"], 50)
        self.assertNotContains(page, "上年 8/10 卷")

    def test_same_trait_band_and_decimal_precision(self):
        rows = [r.replace("大绿","大红").rsplit("\t",1)[0]+f"\t0.00000{i}"
                for i,r in enumerate(self.rows,1)]
        page = self.post(*rows)
        self.assertContains(page, "0.00000175 至 0.00000325 USD/卷", count=2)
        self.assertContains(page, "仅一种取值")
        self.assertContains(page, "不足 4 行")
        self.assertNotContains(page, "0 至 0 USD")

    def test_label_or_price_missing_and_zero_are_different(self):
        page = self.post(*self.rows, "2024\tE\t未知\t雪花\t节庆\tUSD\t成交\t1\t-",
                         "2024\tF\t蓝\t条纹\t复古\tUSD\t成交\t0\t-")
        group, = page.context["annual_groups"]
        self.assertEqual(group["total"], 11)
        self.assertIsNone(group["low"])
        self.assertContains(page, "成交单价缺失 1 行")
        self.assertContains(page, "颜色未披露")
        self.assertContains(page, "雪花")
        self.assertContains(page, "9/11 卷（81.82%）")
        self.assertNotContains(page, "1.75 至 3.25 USD/卷")
        for evidence, warning in (("成交\t-\t-", "销量不全"), ("成交\t0\t-", "没有正销量"),
                                  ("标价\t-\t9", "仅有标价")):
            result = self.post("2024\tE\t蓝\t星\t夏\tEUR\t"+evidence)
            self.assertContains(result, warning)
            self.assertNotContains(result, "并列领先")
            self.assertNotContains(result, "EUR/卷")

    def test_unmatched_sets_and_partial_quantity_do_not_create_trends(self):
        old = [r.replace("2024","2023").replace("大绿","粉") for r in self.rows]
        page = self.post(*old,*self.rows)
        self.assertContains(page, "颜色取值不同")
        self.assertContains(page, "占比持平")
        page = self.post(*old,*self.rows,"2024\tE\t蓝\t星\t夏\tUSD\t成交\t-\t-")
        self.assertContains(page,"销量不全")
        self.assertNotContains(page,"占比持平")
        self.assertIsNone(page.context["annual_groups"][0]["low"])

    def test_invalid_batches_no_partial_results(self):
        row = self.rows[0]
        for bad in [row.replace("2024",str(timezone.localdate().year)),row.replace("USD","ZZZ"),
                    row.replace("成交","标价"),row.replace("成交","报价"),row+"e2",row+"\tX",
                    row[:-1]+"0",row[:-1]+"0.0000001",row[:-1]+"NaN",row.replace("6\t1","-\t1"),
                    row+"\n"+row.replace("A","ａ")]:
            with self.subTest(bad=bad):
                page = self.post(bad)
                self.assertTrue(page.context["annual_form"].errors)
                self.assertNotIn("annual_groups", page.context)
        for changes in (dict(annual_confirm=""),dict(annual_confirm="yes"),dict(annual_market="-"),
                        dict(annual_source="未知"),dict(annual_scope=""),dict(annual_unit="箱")):
            self.assertTrue(self.post(row,**changes).context["annual_form"].errors)

    def test_annual_limits_zero_and_missing_price_do_not_pool(self):
        zero = "2024\tE\t蓝\t星\t夏\tUSD\t成交\t0\t-"
        full = self.post(*self.rows, zero)
        self.assertContains(full, "1.75 至 3.25 USD/卷")
        self.assertContains(full, "0/10 卷（0.00%）")
        rows = [row.replace("大绿","大红") for row in self.rows]
        page = self.post(*rows, "2024\tE\t大红\t星\t夏\tUSD\t成交\t8\t-")
        self.assertNotContains(page, "1.75 至 3.25")
        self.assertContains(page, "成交单价缺失 1 行")
        self.assertContains(page, "18/18 卷（100.00%）")
        many = [self.rows[0].replace("\tA\t", f"\t{i}\t") for i in range(101)]
        self.assertContains(self.post(*many), "每批最多 100 行")
        self.assertEqual(self.post(*many[:100]).context["annual_groups"][0]["n"], 100)

    def test_denied_extra_keys_mixed_forms_and_roles(self):
        for change in (dict(samples=self.rows[1]),dict(annual_rows=self.rows),dict(csrfmiddlewaretoken=""),
                       dict(action=["market_sample","market_annual"]),dict(annual_confirm=["on","on"])):
            self.assertEqual(self.post(*self.rows,**change).status_code,403)
        user = EmailVerifiedClient()
        user.force_login(self.registrar)
        data=self.fields | {"annual_rows":self.rows[0]}
        self.assertEqual(user.post(self.url,data).status_code,403)
        self.assertEqual(self.client.post(reverse("enterprise-trade-shipping")+"?report=styles",data).status_code,403)
