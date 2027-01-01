"""Real owner form POSTs against migrated data. No external systems or real users."""
from datetime import timedelta
from decimal import Decimal
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    BusinessQuoteDraft, OwnerCustomerCommunication, OwnerCustomerProfile,
    TradeContact, TradeOrder, TradeStep,
)
from enterprise_portal.trade_logic import state
from workbench.models import Customer
from . import test_owner_supplier_quotes as fixtures
from enterprise_portal.testing import EmailVerifiedTestCase


def day(delta=0):
    return timezone.localdate() + timedelta(days=delta)


class TradeHandoffTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(fixtures.OwnerSupplierQuoteTests.post)
    create_sourcing = fixtures.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = fixtures.OwnerSupplierQuoteTests.reply_fields
    add_reply = fixtures.OwnerSupplierQuoteTests.add_reply
    quote_fields = fixtures.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")

    def quote(self, **changes):
        reply = self.add_reply(self.client, self.csrf, self.sourcing, **changes)
        return reply, self.post(self.client, self.url, self.quote_fields(self.csrf, self.sourcing, reply))

    def step_url(self, tab):
        base = self.shipping if tab in ("quality", "pack", "ship", "payment", "payable", "release") else self.ops
        return f"{base}?order={self.order.pk}&tab={tab}"

    def step(self, tab, reject="", *, expect_success="", **data):
        previous = self.order.revision
        response = self.client.post(self.step_url(tab), dict(data, revision=previous, csrfmiddlewaretoken=self.csrf))
        self.order.refresh_from_db()
        if reject:
            self.assertContains(response, reject)
            self.assertEqual(self.order.revision, previous)
        else:
            self.assertEqual(response.status_code, 302, response.context and
                             (response.context.get("warning"), response.context.get("form").errors))
            self.assertEqual(self.order.revision, previous + 1)
            if expect_success:
                self.assertContains(self.client.get(response.url), expect_success, count=1)
                self.assertNotContains(self.client.get(response.url), expect_success)
                rejected = self.client.post(response.url, dict(data, revision=previous, csrfmiddlewaretoken=self.csrf))
                self.assertNotContains(rejected, expect_success)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, previous + 1)
            return self.order.steps.last()

    def test_unavailable_order_and_step_offer_fixed_return_links_without_leaking_data(self):
        self.pricing_case()
        peer, _ = self.verified_client(self.other_owner)
        original = self.order.revision
        for base in (self.ops, self.shipping):
            for response, code in [
                (self.client.get(base + "?order=bad&next=https://other.test/"), 404),
                (peer.get(base + "?order=" + str(self.order.pk)), 404),
                (self.client.post(base + "?order=" + str(self.order.pk) + "&tab=gone",
                                  {"csrfmiddlewaretoken": self.csrf, "action": "save"}), 403),
            ]:
                self.assertContains(response, f'href="{base}"', status_code=code)
                self.assertContains(response, '返回工作总览', status_code=code)
                self.assertNotContains(response, 'other.test', status_code=code)
                self.assertNotContains(response, str(self.order.pk), status_code=code)
                self.assertNotContains(response, '<form', status_code=code)
            self.assertEqual(self.client.get(base).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, original)

    def test_trial_keeps_manual_evidence_and_invalidates_after_revision(self):
        self.pricing_case()
        data=dict(action="trial",item="A",route="拷边 → 打卷",unit="米",input_qty="23",leftover=1,
                  net="2",allowance=10,tested=10,passed=10,downstream="通过",evidence="小样测得")
        self.step("design","可回用余料必须",**dict(data,leftover=23))
        self.step("design","件数不能超过",**dict(data,passed=11))
        self.step("design","没有合格件",**dict(data,passed=0))
        self.step("design","净用量大于",**dict(data,net=3))
        self.assertNotContains(self.client.get(self.step_url("design") + "&saved=1"), "已保存 · ")
        ok=self.step("design",**data)
        self.assertFalse(ok.details["excess"])
        self.assertEqual(ok.details["per_good"],"2.200000")
        self.assertIn("无合格品",self.step("design",**dict(data,passed=0,downstream="需整改")).details["result"])
        failed=self.step("design",**dict(data,passed=9))
        self.assertTrue(failed.details["excess"])
        self.assertIn("另耗超过",failed.details["result"])
        self.step("design", expect_success="已保存 · ", item="A", name="新版", request="修改",
                  spec="换布", color="红", qty=100, per_box=50, sample="B")
        page=self.client.get(self.step_url("design"))
        self.assertContains(page,"款式已改版，请重新试做")
        self.assertContains(page,"全部试做记录 · 3 次")
        self.assertContains(page,"待确认封样")
        self.assertFalse(self.order.steps.filter(kind__in=("stock","cost","proof")).exists())

    def test_read_terms_without_recording_assumptions(self):
        self.pricing_case()
        before = self.order.revision
        data = dict(csrfmiddlewaretoken=self.csrf, action="read_terms", revision=before,
                    description="Organza wire edge ribbon 3M WHITE/25MM", part_code="A\\WHT",
                    packing="one piece per carton")
        def preview(**changes):
            return self.client.post(self.step_url("design"),dict(data,**changes))
        page = preview()
        self.assertContains(page,"每箱 1 件")
        self.assertContains(page,"可译为白色")
        form = page.context["form"].initial
        self.assertIn("雪纱布拷边+加铁线边",form["spec"])
        self.assertIn("one piece",form["request"])
        for name in ("per_box","color","sample","qty"):
            self.assertNotIn(name,form)
        self.assertContains(preview(part_code="A/RED"),"颜色与描述不一致")
        self.assertContains(preview(revision=before-1),"本单已更新")
        page = preview(description="Not satin",packing="not one piece per carton")
        self.assertNotIn("spec",page.context["form"].initial)
        self.assertNotContains(page,"每箱 1 件")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision,before)

    def test_retail_backsolve_keeps_share_mode_and_compares_duty_bases(self):
        self.pricing_case()
        lead = dict(channel="展会", segment="零售商", source="模拟", stage="等回复", next_date=day(1),
                    action="复核", retail=120, source_price="模拟标价 · " + str(day()))
        row = self.step("lead", **lead, low=25, high=40)
        self.assertEqual(row.details["result"], "采购价假设区间 30 至 48 USD")
        fees = dict(lead, price_tax=20, retail_min=20, retail_max=30, channel_fee=10,
                    overseas=5, domestic=5, import_duty=10, duty_base="goods")
        row = self.step("lead", **fees)
        self.assertEqual(row.details["result"], "采购价假设区间 45.454545 至 54.545455 USD")
        row = self.step("lead", **dict(fees, duty_base="landed"))
        self.assertEqual(row.details["result"], "采购价假设区间 45 至 54.090909 USD")
        self.assertContains(self.client.get(self.step_url("lead")), "每件未税零售价 100 USD")
        self.step("lead", "请留空采购占比", **fees, low=0, high=10)
        self.step("lead", "采购预算不足", **dict(fees, domestic=999))
        self.step("lead", "请补齐毛利", **dict(fees, overseas=""))
        self.step("lead", "下限不能大于", **dict(fees, retail_min=31))
        self.assertFalse(self.order.steps.filter(kind="offer").exists())

    def test_acquisition_uses_first_source_and_wins_without_double_counting_repeat_customers(self):
        for i, name in enumerate(("ACME", "Ａcme", "乙", "老买家")):
            self.order = TradeOrder.objects.create(owner=self.owner, number=f"渠道{i}", customer=name,
                                                   currency="USD", due=day(15))
            lead = dict(segment="批发商", source="模拟", stage="已寄样", next_date=day(2), action="跟进")
            self.step("lead", channel="老客户" if i == 3 else "展会", **lead)
            self.step("lead", channel="转介绍", **lead)
            if i != 2:
                self.step("contract", contract=f"C{i}", amount=1000, deposit=0, balance_date=day(10), terms="模拟")
        url = self.ops + "?report=channels"
        self.assertContains(self.client.get(url), "成单 2 条（66.67%），新客 1 家")
        fields = dict(start=day(), end=day(), channel="展会", spend=1500, contribution=1200, csrfmiddlewaretoken=self.csrf)
        page = self.client.post(url, fields)
        self.assertContains(page, "每家新客花费 1500.00 元")
        self.assertContains(page, "净回报 -20.00 元")
        self.assertContains(self.client.post(url, dict(fields, channel="老客户")), "没有新客")
        self.assertContains(self.client.post(url, dict(fields, spend=0)), "无法计算回报率")
        self.assertContains(self.client.post(url, dict(fields, start=day(1))), "起始日不能晚于")

    def test_parcel_report_counts_distinct_dispatches_keeps_source_and_needs_explicit_win(self):
        from django.contrib.auth import get_user_model
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.pricing_case()
        self.step("lead", channel="展会", segment="批发商", source="模拟", stage="已寄样", next_date=day(1), action="跟进")
        sample = self.step("sample", item="A", sample_id="样甲", edition="新制",
                           plate=0, film=0, proof_fee=10, payer="自担")
        fields = dict(action="parcel", swatches=[sample.pk], carrier="模拟", tracking="P1",
                      sent=day(-4), postage=80, wait_days=3, signed=day(-3), outcome="待回访")
        row = self.step("sample", **fields)
        self.step("sample", **dict(fields, tracking="P2"))
        self.step("contract", contract="C", amount=1000, deposit=0, balance_date=day(10), terms="模拟")
        url = self.ops + "?report=samples"
        self.assertContains(self.client.get(url), "转单 0 次（0.00%）")
        self.step("lead", channel="老客户", segment="批发商", source="模拟", stage="已成交", next_date=day(1), action="跟进")
        self.step("sample", **dict(fields, editing=row.pk, outcome="已转单", feedback="确认样甲带来本单"))
        other = get_user_model().objects.create_user(username="parcel-other")
        foreign = TradeOrder.objects.create(owner=other, customer="其他人客户", number="XX", currency="USD", due=day())
        TradeStep.objects.create(order=foreign, kind="parcel", actor=other, details=row.details)
        with CaptureQueriesContext(connection) as queries:
            page = self.client.get(url)
        self.assertEqual(sum("enterprise_portal_tradestep" in q["sql"] for q in queries), 1)
        self.assertContains(page, "渠道 · 展会")
        self.assertNotContains(page, "其他人客户")
        self.assertContains(page, "转单 1 次（50.00%），待回访 1 次，快递费 160 元", count=3)
        self.assertEqual(self.client.get(self.shipping + "?report=samples").status_code, 403)

    def test_sample_tracking_only_reminds_after_receipt_and_honors_contact_stop(self):
        self.pricing_case()
        sample = self.step("sample", item="A", sample_id="印1", edition="新制",
                           plate=0, film=0, proof_fee=10, payer="自担")
        fields = dict(action="parcel", swatches=[sample.pk], carrier="模拟", tracking="P99",
                      sent=day(-4), postage=80, wait_days=3, outcome="待回访")
        url = self.step_url("sample")
        invalid = self.client.post(url, dict(fields, swatches=[""], revision=self.order.revision,
                                             csrfmiddlewaretoken=self.csrf))
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("swatches", invalid.context["parcel_form"].errors)
        self.assertFalse(self.order.steps.filter(kind="parcel").exists())
        self.step("design", item="B", name="丝带", request="模拟", spec="卷带", color="白", qty=200, per_box=50, sample="样")
        second = self.step("sample", item="B", sample_id="印2", edition="改版",
                           plate=5, film=0, proof_fee=1, payer="自担")
        fields["swatches"].append(second.pk)
        self.step("sample", "签收日须在", **fields, signed=day(-5))
        row = self.step("sample", **fields)
        self.assertEqual(row.details["contents"], "A · 印1、B · 印2")
        self.assertNotContains(self.client.get(self.ops), "寄样回访到期")
        self.step("sample", "该包裹已存在", **fields)
        self.assertContains(self.client.get(url + f"&parcel={row.pk}"), "更新原运单")
        row = self.step("sample", **fields, editing=row.pk, signed=day(-3))
        self.assertContains(self.client.get(self.ops), "寄样回访到期 · P99")
        self.assertContains(self.client.get(url), "1 次交付")
        self.step("lead", channel="展会", segment="批发商", source="模拟", stage="拒绝联系")
        self.assertNotContains(self.client.get(self.ops), "寄样回访到期")
        self.assertContains(self.client.get(url), "已暂停回访提醒")
        done = dict(fields, editing=row.pk, signed=day(-3), feedback="模拟", outcome="已转单")
        self.step("sample", "先登记本单合同", **done)
        self.step("sample", **dict(done, outcome="已回访"))
        self.assertNotIn("follow_up", state(self.order)["parcels"][0].details)
        self.assertEqual(self.client.post(self.step_url("payment"),
                                         dict(fields, csrfmiddlewaretoken=self.csrf)).status_code, 403)

    def test_sample_revisions_recheck_credit_when_quantity_changes_without_altering_payments(self):
        self.pricing_case()
        fee = dict(item="A", sample_id="印1", edition="新制", plate=100, film=25, proof_fee=15,
                   payer="客户", minimum=100)
        self.step("sample", **dict(fee, minimum=101))
        self.assertContains(self.client.get(self.step_url("cost")), "试算可再抵 0 元")
        self.step("sample", **fee)
        self.assertContains(self.client.get(self.step_url("contract")), "试算可再抵 140 元")
        self.step("sample", "尚未签约", **fee, deducted=50)
        self.step("contract", contract="C", amount=1000, deposit=0, balance_date=day(10), terms="模拟")
        self.step("sample", "请注明实际抵扣", **fee, deducted=50)
        self.step("sample", "不能超过", **fee, deducted=150, evidence="模拟")
        self.step("sample", "请注明沿用", **dict(fee, edition="沿用旧版"))
        self.step("sample", "自担费用", **dict(fee, payer="自担"))
        self.step("sample", **fee, deducted=50, evidence="模拟")
        self.step("sample", "调低已抵", **fee)
        self.step("sample", "调低已抵", **fee, deducted=0, evidence="模拟")
        self.step("sample", item="A", sample_id="印2", edition="沿用旧版", previous="印1",
                  plate=0, film=0, proof_fee=10, payer="自担")
        page = self.client.get(self.step_url("payment"))
        self.assertContains(page, "试算可再抵 90 元")
        self.assertContains(page, "自担 10 元，客户承担 140 元")
        self.assertEqual(state(self.order)["balance"], 1000)
        self.step("design", item="A", name="丝带", request="改量", spec="卷带", color="红", qty=99, per_box=50, sample="样")
        self.assertContains(self.client.get(self.step_url("sample")), "改量后未达门槛")
        self.step("sample", **fee, deducted=0, evidence="更正记录")
        self.assertNotContains(self.client.get(self.step_url("sample")), "改量后未达门槛")

    def test_compare_payment_channels_never_posts_receipts(self):
        self.pricing_case()
        self.owner.sku_market_rates.create(market="US", rate="6.98", source="模拟牌价", observed=day())
        url = self.step_url("payment")
        self.assertContains(self.client.get(url), "模拟牌价")
        fields = dict(action="compare_net", principal=10000, target=69600, rate_a=7, pct_a=0,
                      fixed_a=400, rate_b="6.98", pct_b="0.5", fixed_b=0, csrfmiddlewaretoken=self.csrf)
        response = self.client.post(url, fields)
        self.assertContains(response, "甲多到账 149.00 元")
        self.assertContains(response, "到手 69451.00 元（低于目标）")
        self.assertContains(response, "达标汇率至少 6.994975")
        self.assertContains(self.client.post(url, dict(fields, fixed_a=80000)), "扣费超过收款金额")
        self.assertEqual(self.client.post(self.step_url("design"), fields).status_code, 403)
        self.order.currency = "CNY"
        self.order.save(update_fields=["currency"])
        self.assertContains(self.client.post(url, fields), "人民币收款汇率请填 1")
        self.assertFalse(self.order.steps.filter(kind="payment").exists())

    def test_freight_quotes_compare_current_equal_scope_and_split_per_load_charges(self):
        self.pricing_case()
        values = dict(action="freight", forwarder="甲", quote_ref="A", quote_until=day(2),
                      origin_port="港甲", destination_port="港乙", scope="门到港", box_type="40HQ", units=2,
                      sea_currency="USD", sea_rate=7, sea_cost=300, fuel_cost=50, truck_cost=850,
                      weigh_cost=27, loading_cost=400, customs_cost=500, insurance_cost=100, other_cost=0,
                      sail_date=day(1), eta_date=day(10), route_note="模拟绕行")
        self.step("ship", "不能早于开船", **dict(values, eta_date=day()))
        self.step("ship", "汇率请填 1", **dict(values, sea_currency="CNY"))
        self.step("ship", **dict(values, sea_cost=200))
        cheapest = self.step("ship", **values)
        self.assertEqual(Decimal(cheapest.details["total_cny"]), 8054)
        self.step("ship", **dict(values, forwarder="乙", sea_cost=310))
        self.step("ship", **dict(values, forwarder="丙", sea_cost=200, quote_until=day(-1)))
        self.step("ship", **dict(values, forwarder="丁", units=1))
        page = self.client.get(self.step_url("ship"))
        table = page.context["freight_table"]
        self.assertEqual(len(table), 2)
        self.assertEqual([o.get("gap") for o in table[0]["offers"]], [0, 140, None])
        self.assertContains(page, "已过期")
        self.assertContains(page, "历次报价（5）")
        self.assertEqual(self.client.get(self.step_url("ship") + f"&freight={cheapest.pk}").context[
            "freight_form"].initial["quote_ref"], "A")
        self.assertEqual(state(self.order)["outflow"], 0)

    def test_export_index_covers_all_step_types_and_names_reviewed_rows(self):
        from io import BytesIO
        from zipfile import ZipFile
        from enterprise_portal.trade_evidence import TOPICS, TITLES
        from enterprise_portal.trade_forms import SECTIONS
        keys = [key for _, names in TOPICS for key in names.split()]
        self.assertEqual(len(keys),len(set(keys)))
        self.assertFalse((set(SECTIONS) | set(TITLES)) - set(keys))
        self.pricing_case()
        for kind,data in (("idle",dict(end="11:30",minutes=10)),("idle_cancel",dict(original="17",explanation="重填")),
                          ("cash_review",dict(payments=[10,22],balance="1.05")),
                          ("precheck",dict(designs=[7,8],missing=["包装责任"])),("future_kind",{})):
            self.order.steps.create(actor=self.owner, kind=kind, details=data)
        bundle = self.client.post(self.step_url("documents"), dict(action="evidence", revision=self.order.revision,
                                                                   csrfmiddlewaretoken=self.csrf))
        with ZipFile(BytesIO(b"".join(bundle.streaming_content))) as z:
            summary = z.read("01-先看这里.txt").decode("utf-8-sig")
            self.assertIn(f"操作履历共 {self.order.steps.count()} 条", summary)
            self.assertIn("其他记录　1 条记录", summary)
            text = z.read("02-操作与凭据.txt").decode()
            for expected in ("已核流水记录号　10、22", "核对时款式记录号　7、8", "还缺依据　包装责任",
                             "实际复工　11:30", "撤回的停工记录号　17", "复核时合同额减实收　1.05"):
                self.assertIn(expected, text)
            self.assertNotIn("末箱号　11:30", text)

    def test_payment_paper_compares_posted_receipts_and_rechecks_prior_evidence(self):
        self.pricing_case()
        self.step("contract",contract="C",amount=100,deposit=0,balance_date=day(4),terms="模拟")
        receipt = self.step("payment", direction="客户到账", day=day(), amount=40, ref="R1", note="模拟")
        self.step("payment", direction="客户退款", day=day(), amount=5, ref="F1", note="模拟")
        url = self.step_url("documents") + "&kind=payment"
        def send(**data):
            response = self.client.post(url, dict(data, revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
            self.order.refresh_from_db()
            return response
        data = "\n".join(["银行流水号\t回款金额\t币种\t回款日期",f"r1\t40.00\tusd\t{day()}",
                          "R1\t39\tUSD", "F1\t5\tUSD", "R2\t25\tUSD", "R1\t40\tGBP",
                          f"R1\t40\tUSD\t{day(-1)}", "R1\t40\tUSD", "F1\tabc\tUSD"])
        self.assertEqual(send(action="read", batch="到账核对1", pasted=data).status_code, 302)
        page = self.client.get(url)
        rows = {p["line"]:p for p in page.context["pending"]}
        self.assertEqual(rows[2]["payment_id"], receipt.pk)
        for n, reason in [(3,"金额"),(4,"客户退款"),(6,"币种"),(7,"日期"),(9,"须为正数")]:
            self.assertIn(reason," ".join(rows[n]["issues"]))
            self.assertContains(send(action="confirm",source=rows[n]["pk"]), "有未解决的问题")
        self.assertEqual(send(action="confirm",source=rows[2]["pk"]).status_code,302)
        self.assertContains(self.client.get(url), "同一单据号已核对")
        self.assertEqual(send(action="confirm",source=rows[5]["pk"]).status_code,302)
        self.assertEqual(state(self.order)["paid"],35)
        self.step("payment",direction="客户到账",day=day(),amount=26,ref="R2",note="模拟")
        self.assertContains(self.client.get(url),"当前流水 · 与已登记流水不符")
        self.assertEqual(state(self.order)["paid"],61)

    def test_document_actions_are_owner_only_even_with_order_assignment(self):
        from django.contrib.auth import get_user_model
        self.pricing_case()
        worker = get_user_model().objects.create_user(username="design-doc-check")
        self.step("assign", member=worker.username, duty="design", method="分配")
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=design"
        self.assertNotContains(staff.get(tasks + "&customs=1&invoice=1"), "订舱资料")
        previous = self.order.revision
        for action in ("invoice_book", "packing_book", "barcode_zip", "booking_info", "invoice_info", "customs_info", "claim"):
            self.assertEqual(staff.post(tasks, {"revision": previous, "action": action}).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, previous)

    def test_customs_information_batch_edit_and_style_revision(self):
        self.pricing_case()
        design = dict(item="B", name="花带", request="模拟", spec="卷带", color="蓝", qty=50, per_box=50, sample="样")
        self.step("design", **design)
        info = dict(action="customs_info", styles=["A", "B"], goods_code="0012345678", goods_name="模拟品名",
                    specification="模拟规格", origin="甲", source_place="乙", final_market="丙", evidence="说明")
        self.step("pack", "连续数字", **dict(info, goods_code="1+1"))
        self.step("pack", expect_success="已保存所选款式的报关资料", **info)
        self.step("pack", **dict(info, styles=["B"], final_market="丁"))
        path = self.step_url("pack") + "&customs=1&style=A"
        page = self.client.get(path)
        self.assertContains(page, "0 款待核对")
        self.assertEqual(page.context["customs_info_form"]["styles"].value(), ["A"])
        self.assertEqual([d["final_market"] for _, d in page.context["customs_table"]], ["丙", "丁"])
        self.step("design", **dict(design, color="黄"))
        self.assertContains(self.client.get(path), "1 款待核对")

    def test_annual_prices_separate_markets_and_do_not_weight_large_orders_twice(self):
        from types import SimpleNamespace
        from ..trade_style_report import annual
        def line(price, qty=1, year=2025, market="甲", currency="USD", theme="秋季"):
            return dict(issued=f"{year}-03-01", sale=Decimal(price) if price else None,
                        order=SimpleNamespace(currency=currency,market=market), design=dict(qty=qty,theme=theme))
        lines=[line(1,7),line(2),line(3),line(4),line(1,10,theme="日常"),line(9,6,year=2024),
               line(150,currency="CNY"),line(68,market="乙"),line(None,300)]
        results=annual(lines,"theme")
        self.assertEqual(len(results),5)
        record, = [r for r in results if r["n"]==4]
        self.assertEqual((record["middle"],record["low"],record["high"]), (Decimal("2.5"),Decimal("1.75"),Decimal("3.25")))
        self.assertEqual((record["qty"],record["share"],record["previous"]), (10,50,6))
        self.assertTrue(all("low" not in r for r in results if r["n"] < 4))

    def test_weighted_invoice_prices_separate_markets_with_the_same_currency(self):
        def invoice(number, market, currency, qty, price):
            self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                                   market=market, currency=currency, due=day(10))
            design = self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红",
                               qty=qty, per_box=5, sample="样")
            self.step("contract", contract=number, amount=price*qty, deposit=1,
                      deposit_date=day(), balance_date=day(4), terms="模拟")
            self.step("pack", action="booking_info", shipper="发货", consignee="收货", load_port="A",
                      unload_port="B", equipment="拼箱", terms="FOB A", payment_terms="到付 B", source="模拟")
            self.step("pack", action="invoice_info", invoice_no=number, issued=day(), buyer="买家",
                      seller="卖家", sale_terms="模拟", sale_source="内部", extra=0, deduction=0,
                      **{f"sale_{design.pk}": price})

        invoice("A1", "甲", "USD", 10, 2)
        invoice("A2", "甲", "USD", 30, 6)
        invoice("B1", "乙", "USD", 10, 30)
        invoice("A3", "甲", "EUR", 10, 7)
        invoice("C1", "", "EUR", 10, 3)
        url = self.ops + "?report=styles&sold=on&trend=all"
        page = self.client.get(url)
        self.assertCountEqual([(g["market"], g["currency"], g["qty"], g["middle"]) for g in page.context["trend_page"]],
                              [("甲", "USD", 40, 4), ("乙", "USD", 10, 30), ("甲", "EUR", 10, 7), ("", "EUR", 10, 3)])
        self.assertCountEqual(page.context["averages"], [("甲", "USD", 40, Decimal("5")), ("乙", "USD", 10, 30),
                                                         ("甲", "EUR", 10, 7), ("", "EUR", 10, 3)])
        self.assertContains(page, "包含筛选结果中的所有开票年份")
        self.assertContains(page, "<strong>甲 / USD</strong> · 已核对 40 件 · 按件数加权均价 5 USD/件")
        self.assertContains(page, "<strong>市场未填 / EUR</strong> · 已核对 10 件 · 按件数加权均价 3 EUR/件")
        self.assertNotContains(page, "按件数加权均价 10 USD/件")
        self.assertEqual(self.client.get(url + "&region=乙").context["averages"], [("乙", "USD", 10, 30)])

    def test_style_report_combines_dimensions_and_separates_estimates_from_sales(self):
        from django.http import QueryDict
        from django.contrib.auth import get_user_model
        from ..trade_style_report import comparison
        cost = self.pricing_case()
        design = dict(item="A", name="节日款", request="样", spec="带", color="红", qty=100, per_box=50,
                      sample="样", fabric="仿麻", theme="秋季", finishes=["丝印","拷边"], width_mm=63,
                      roll_unit="码", roll_size=10, customer_part="CP-001")
        self.step("design", **design)
        offer = self.step("offer", item="A", vendor="甲", position="固定", reference="模拟", unit="码",
                          price=2, tax="含税含运", moq=100, need=200, extra=0, lead=2, quality="稳定", priority="价格")
        self.step("cost", **cost, offer=offer.pk, source="供应商实报")
        self.order = TradeOrder.objects.create(owner=self.owner, number="第二单", customer="模拟", due=day(4), currency="CNY")
        self.step("design", **dict(design, item="B", finishes=["拷边"]))
        url = self.ops+"?report=styles"
        self.assertContains(self.client.get(self.ops), "同类款式与价格")
        with self.assertNumQueries(1):
            all_rows = comparison(self.owner, QueryDict(""))["style_page"]
            self.assertEqual(len(all_rows), 2)
            self.assertEqual({r["order"].number for r in all_rows}, {"Pricing","第二单"})
        page = self.client.get(url+"&fabric=仿麻&finishes=拷边&finishes=丝印&theme=秋季&width_mm=63&roll_size=9.144&roll_unit=米&keyword=cp-001")
        self.assertContains(page, "丝印、拷边")
        self.assertNotContains(page, "第二单")
        line, = page.context["style_page"]
        self.assertGreater(line["suggested"],0)
        self.assertIsNone(line["sale"])
        self.assertEqual(page.context["averages"], [])
        self.assertContains(self.client.get(url+"&roll_size=5"), "同时选择米或码")
        self.assertContains(self.client.get(url+"&sold=on"), "匹配 0 行")
        self.assertEqual(self.client.get(self.shipping+"?report=styles").status_code, 403)
        other = get_user_model().objects.create_user(username="other-styles")
        self.assertFalse(comparison(other,QueryDict(""))["style_page"].object_list)

    def test_invoice_checks_separate_sale_prices_and_invalidates_changes(self):
        from django.core.exceptions import ValidationError
        from ..trade_dispatch import invoice_data
        self.pricing_case()
        design = dict(item="B", name="花带", request="模拟", spec="卷带", color="蓝", qty=50, per_box=50, sample="样")
        self.step("design", **design)
        self.step("contract", contract="C", amount=206, deposit=10, deposit_date=day(), balance_date=day(4), terms="模拟")
        info = dict(action="booking_info", shipper="发货", consignee="收货", load_port="A", unload_port="B",
                    equipment="拼箱", terms="FOB A", payment_terms="到付 B", source="确认邮件")
        a, b = self.order.steps.filter(kind="design")
        prices = dict(action="invoice_info", invoice_no="001", issued=day(), buyer="买家", seller="卖家",
                      sale_terms="模拟", sale_source="内部", extra=10, deduction=4, breakdown="运费和折扣",
                      **{f"sale_{a.pk}":1, f"sale_{b.pk}":2})
        self.step("pack", "填写收发货人", **prices)
        self.step("pack", **info)
        self.step("pack", "请说明另列费用", **dict(prices, breakdown=""))
        self.step("pack", "与合同总额", **dict(prices, extra="9.999999"))
        self.step("pack", expect_success="已核对成交总额", **prices)
        self.assertEqual(invoice_data(state(self.order))["invoice_no"], "001")
        styles = self.ops+"?report=styles&sold=on"
        self.assertEqual(self.client.get(styles).context["averages"], [("", "USD", 150, Decimal(200)/150)])
        price_page = self.client.get(styles+"&trend=all")
        self.assertContains(price_page, "样本少于 4 行")
        self.assertEqual(price_page.context["trend_page"][0]["middle"], Decimal("1.5"))
        self.assertContains(self.client.get(styles+"&trend=color&color=蓝"), "50 / 100.0%")
        page = self.client.get(self.step_url("pack") + "&invoice=1")
        self.assertContains(page, "核对并保存成交价")
        self.assertEqual(page.context["invoice_info_form"][f"sale_{b.pk}"].value(), "2")
        self.step("pack", **dict(info, consignee="已更正"))
        self.assertContains(self.client.get(styles), "匹配 0 行")
        with self.assertRaisesMessage(ValidationError, "最新订舱资料"):
            invoice_data(state(self.order))
        self.step("pack", **prices)
        self.step("design", **dict(design, color="绿"))
        with self.assertRaisesMessage(ValidationError, "款式已变"):
            invoice_data(state(self.order))

    def test_company_profile_prefills_only_new_shipping_fields(self):
        from enterprise_portal.models import CompanyProfile
        self.pricing_case()
        profile = CompanyProfile.objects.create(owner=self.order.owner, name_cn="模拟", name_en="Loom Inc",
            client_refs="仅内部采购代号", address_en="10 Sample Street")
        url = self.step_url("pack")+"&invoice=1"
        page = self.client.get(url)
        self.assertEqual(page.context["invoice_info_form"].initial["seller"],"Loom Inc · 10 Sample Street")
        self.assertEqual(page.context["booking_info_form"].initial["shipper"],"Loom Inc · 10 Sample Street")
        self.assertNotContains(page,"仅内部采购代号")
        self.step("pack",action="booking_info",shipper="已保存的地址",consignee="收件方",load_port="A",
                  unload_port="B",equipment="拼箱",terms="FOB A",payment_terms="到付",source="模拟")
        profile.address_en="New Street"
        profile.save()
        page=self.client.get(url)
        self.assertEqual(page.context["booking_info_form"].initial["shipper"],"已保存的地址")
        self.assertEqual(page.context["invoice_info_form"].initial["seller"],"Loom Inc · New Street")
        profile.address_en="x"*240
        profile.name_en="a"*160
        profile.save()
        self.assertFalse(self.client.get(url).context["invoice_info_form"].initial.get("seller"))

    def test_booking_receipt_requires_same_session_order_revision_and_unmodified_url(self):
        self.pricing_case()
        info = dict(action="booking_info", shipper="甲地址", consignee="乙地址", load_port="A", unload_port="B",
                    equipment="拼箱", terms="FOB A", payment_terms="到付 B", source="确认邮件")
        message = "订舱资料已更新"
        path = self.step_url("pack")
        self.assertNotContains(self.client.get(path + "&booking_info_saved=1"), message)

        def submit():
            response = self.client.post(path, dict(info, revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
            self.assertEqual(response.status_code, 302)
            self.order.refresh_from_db()
            return response.url.split("#")[0]

        url = submit()
        parallel, _ = self.verified_client()
        self.assertNotContains(parallel.get(url), message)
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(url), message, status_code=404)
        other = TradeOrder.objects.create(owner=self.owner, number="第二单", customer="模拟",
                                          due=day(4), currency="CNY", revision=self.order.revision)
        self.assertNotContains(self.client.get(url.replace(str(self.order.pk), str(other.pk))), message)
        self.assertNotContains(self.client.get(url + "&booking_info_saved=1"), message)
        bad = self.client.post(url, dict(info, unload_port="A", revision=self.order.revision,
                                         csrfmiddlewaretoken=self.csrf))
        self.assertContains(bad, "两个港口相同")
        self.assertNotContains(bad, message)
        self.assertNotContains(self.client.get(url), message)
        url = submit()
        self.step("design", item="B", name="花带", request="模拟", spec="卷带", color="蓝",
                  qty=50, per_box=50, sample="样")
        self.assertNotContains(self.client.get(url), message)

    def test_booking_info_reuses_explicit_parties_and_never_marks_booked(self):
        from openpyxl import Workbook
        from ..trade_dispatch import booking_sheet
        self.pricing_case()
        info = dict(action="booking_info", shipper="甲地址", consignee="=1+2", load_port="A", unload_port="B",
                    equipment="拼箱", terms="FOB A", payment_terms="到付 B", source="确认邮件")
        self.step("pack", "两个港口相同", **dict(info, unload_port="a"))
        self.step("pack", expect_success="订舱资料已更新", **info)
        self.step("pack", **dict(info, load_port="C"))
        page = self.client.get(self.step_url("pack"))
        self.assertEqual(page.context["booking_info_form"].initial["load_port"], "C")
        snapshot = state(self.order)
        self.assertEqual(snapshot["shipment"], "未订舱")
        snapshot["contract"] = {"contract": "模拟"}
        book = Workbook()
        booking_sheet(book, self.order, snapshot, dict(boxes=4, units=100, total_gross=52, volume=0.096))
        sheet = book["订舱托书核对稿"]
        self.assertEqual((sheet["B4"].value, sheet["B4"].data_type), ("=1+2", "s"))
        self.assertEqual([sheet[f"B{i}"].value for i in (5, 6, 7, 13, 18, 19)], ["待核对", "C", "B", "待核对", 4, 100])
        self.assertEqual(self.client.post(self.step_url("ship"), dict(info, csrfmiddlewaretoken=self.csrf)).status_code, 403)

    def test_transport_cutoffs_keep_booking_and_dismiss_only_completed_events(self):
        self.pricing_case()
        now = timezone.localtime()
        def at(hours):
            return (now + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")
        plan = dict(action="transport", voyage="模拟船 01", departure=day(3), arrival_port=day(10),
                    docs_due=at(-1), gate_due=at(47), weight_due=at(49), transport_evidence="模拟订舱")
        self.step("ship", stage="已订舱", day=day(-3), ref="SO1", note="模拟")
        self.step("ship", "顺序核对日期", **dict(plan, arrival_port=day(2)))
        self.step("ship", "须在登记的订舱日", **plan, gate_in=at(2))
        self.step("ship", "请补齐拖车", **plan, gate_in=at(-1))
        self.step("ship", "磅单号", **plan, weighed=at(-2))
        self.step("ship", **plan)
        page = self.client.get(self.step_url("ship"))
        self.assertContains(page, "交单已到期")
        self.assertContains(page, "进仓48 小时内到期")
        self.assertNotContains(page, "过磅48 小时内到期")
        self.assertContains(page, 'value="' + plan["gate_due"] + '"')
        self.assertEqual(page.context["form"].initial["stage"], "已报关")
        self.step("ship", **plan, docs_sent=at(-2), weight_ticket="T01", weight_kg="200.5", weighed=at(-1))
        page = self.client.get(self.step_url("ship"))
        self.assertNotContains(page, "交单已到期")
        self.assertContains(page, "进仓48 小时内到期")
        self.assertContains(page, "200.5 kg · T01")
        self.assertEqual(len(page.context["groups"]["transport"]), 2)
        self.assertEqual(page.context["transport"]["booking"], "SO1")
        transit = dict(action="transit", expected=day(14), route="绕行", tracking_source="模拟通知", insurance="待确认")
        self.step("ship", "先登记出运", **transit, arrived=day())
        self.step("ship", "保费留空", **transit, premium=100)
        self.step("ship", "填写保险机构", **dict(transit, insurance="已取得保单"))
        self.step("ship", **transit)
        self.assertContains(self.client.get(self.shipping), "船期变动 · 绕行")
        policy = dict(transit, expected=day(13), insurance="已取得保单", insurer="模拟", policy_ref="TEST", premium=90)
        latest = self.step("ship", **policy)
        self.assertEqual(latest.details["delay"], 3)
        page = self.client.get(self.step_url("ship"))
        self.assertContains(page, "推迟 3 天")
        self.assertContains(page, "保费 90 元")
        self.assertEqual(page.context["transport_form"].initial["arrival_port"], day(13).isoformat())
        self.step("ship", **dict(plan, arrival_port=day(12)))
        changed = self.client.get(self.step_url("ship")).context["transit_form"].initial
        self.assertEqual((changed["delay"], changed["policy_ref"]), (2, "TEST"))
        self.assertEqual(state(self.order)["outflow"], 0)

    def test_trace_box_only_matches_latest_pack_and_admitted_lots(self):
        self.prepare_reports()
        pack = dict(item="A", first=21, length=40, width=30, height=20, net=9, gross=10,
                    marks="模拟", confirmed_marks="on")
        self.step("pack", **pack)
        self.step("pack", **dict(pack, first=31))
        self.step("stock", material="M", movement="到货验收", day=day(), amount=50, bad=0, location="仓", note="模拟",
                  lot="A-1", lot_units=21, draw_pct=10, drawn=3, failed=1, allowed_bad=0, inspection_rule="对样")
        url = self.step_url("pack") + "&box="
        for invalid in ("0", "-3", "21", "33", "5.0", "4"*500):
            self.assertTrue(self.client.get(url+invalid).context["trace_warning"])
        page = self.client.get(url + "032")
        trace = page.context["trace"]
        self.assertEqual((trace["item"],trace["box"], trace["mark"]["each"]), ("A",32,50))
        self.assertEqual(len(trace["incoming"]), 1)
        self.assertContains(page, "不能仅凭同款")
        ref = trace["incoming"][0]["ref"]
        selected = self.client.get(self.step_url("stock") + "&claim=" + ref)
        self.assertEqual(selected.context["claim_form"]["receipt"].value(), ref)
        self.assertEqual(self.order.steps.filter(kind="claim").count(), 0)

    def test_box_lot_evidence_revocation_repacking_and_no_inventory_change(self):
        self.prepare_reports()
        pack = dict(item="A", first=21, length=40, width=30, height=20, net=9, gross=10,
                    marks="模拟", confirmed_marks="on")
        self.step("pack", **pack)
        url = self.step_url("pack") + "&box=22"
        ref = self.client.get(url).context["trace"]["incoming"][0]["ref"]
        args = dict(action="lot_link", receipt=ref, box=21, through=22, evidence="领料单 L / 装箱单 Z")
        self.step("pack", "请输入一个正整数箱号", **dict(args, box="21.0"))
        self.step("pack", "同款已合格", **dict(args, receipt="99999999"))
        self.step("pack", "不能小于", **dict(args, through=23))
        row = self.step("pack", expect_success="本次用料关联已更新", **args)
        self.assertContains(self.client.get(url), "撤回 21–22 箱的关联")
        self.step("pack", "已关联其中", **dict(args, box=22))
        undo = dict(action="lot_link", box=22, cancel=row.pk, evidence="原装箱单有误")
        self.step("pack", **undo)
        self.step("pack", "已撤回", **undo)
        self.assertEqual(self.client.get(url).context["trace"]["links"], [])
        self.step("pack", **args)
        self.step("pack", **pack)
        trace = self.client.get(url).context["trace"]
        self.assertEqual(len(trace["link_history"]), 3)
        self.assertFalse(trace["links"])
        self.assertEqual(state(self.order)["materials"]["M"].issued, 100)

    def test_customer_complaint_checks_quantity_and_follow_up_without_moving_money(self):
        self.prepare_reports()
        self.step("pack", item="A", first=91, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        args = dict(action="complaint", case_no="CC1", box=92, reported=day(), affected=2, contact="甲",
                    issue="短码", status="待核实", follow_up=day(), replacement=0, credit=0)
        self.step("pack", "请先登记出运", **args)
        TradeStep.objects.create(order=self.order, kind="ship", actor=self.owner, details={"stage":"已出运", "day":str(day())})
        self.step("pack", "实际出运日", **dict(args,reported=day(-1)))
        self.step("pack", "超过本箱实装量", **dict(args,affected=51))
        self.step("pack", "超过受影响件数", **dict(args,replacement=3))
        first = self.step("pack", expect_success="客诉已保存", **args)
        self.step("pack", "从原客诉点更新", **dict(args,case_no="cc1"))
        edit = self.client.get(self.step_url("pack")+f"&case={first.pk}")
        self.assertContains(edit, "第 92 箱待跟进")
        self.assertEqual(edit.context["complaint_form"]["prior"].value(),str(first.pk))
        args.update(status="已结案", prior=first.pk, replacement=1, credit=2)
        self.step("pack", "客户认可", **args)
        self.step("pack", "从原客诉点更新", **dict(args, box=91, outcome="模拟"))
        self.step("pack", **args, outcome="补货凭据")
        self.assertNotContains(self.client.get(self.step_url("pack")), "第 92 箱待跟进")
        s=state(self.order)
        self.assertEqual((len(s["complaints"]),len(s["groups"]["complaint"])),(1,2))
        self.assertEqual((s["paid"],s["outflow"],len(s["claims"])),(0,0,0))

    def test_supplier_claim_tracks_receipt_not_a_payment_and_keeps_versions(self):
        self.pricing_case()
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="甲厂", name="带",
                  purchase="P", tax="含税", arrival=day(-3), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        lot = dict(material="M", movement="到货验收", day=day(-1), amount=100, bad=0, location="仓", note="模拟",
                   lot="A-1", lot_units=21, draw_pct=10, drawn=3, failed=1, allowed_bad=0, inspection_rule="对样")
        receipt = self.step("stock", **lot)
        page = self.step_url("stock")
        self.assertContains(self.client.get(page), "保存处理记录")
        args = dict(action="claim", receipt=receipt.pk, issue="爆铁丝边", remedy="调换", contact="甲", deadline=day(),
                    status="待整改", expected=200, repaid=0, offset=0)
        self.step("stock", "不能早于这次收货", **dict(args, deadline=day(-2)))
        started = self.step("stock", expect_success="已保存处理记录", **args)
        self.assertEqual(started.details["late_days"], 2)
        self.assertContains(self.client.get(page), "待整改已到期")
        self.step("stock", "请从原记录点更新", **args)
        args.update(prior=started.pk, repaid=50, offset=150, status="已结案", result_note="已复验")
        self.step("stock", "到账或抵扣凭据", **args)
        args.update(payment_proof="凭据123")
        self.step("stock", "不能超过本次要求", **dict(args, offset=151))
        self.step("stock", "该批仍待复检", **args)
        repeat = self.step("stock", **dict(lot, failed=0, day=day()))
        editing = self.client.get(page + f"&claim={receipt.pk}")
        self.assertEqual(editing.context["claim_form"]["prior"].value(), str(started.pk))
        self.assertNotIn(str(repeat.pk), dict(editing.context["claim_form"].fields["receipt"].choices))
        self.step("stock", "差额处理依据", **dict(args, offset=10))
        finished = self.step("stock", **args)
        self.assertEqual(float(finished.details["outstanding"]), 0)
        self.step("stock", "重开请填写原因", **dict(args, prior=finished.pk))
        status = state(self.order)
        self.assertEqual((status["outflow"], status["paid"], status["materials"]["M"].available), (0, 0, 100))
        self.assertEqual((len(status["claims"]), len(status["groups"]["claim"])), (1, 2))
        self.assertNotContains(self.client.get(page), "待整改已到期")

    def test_supplier_matching_changes_with_priority_never_approves_or_guesses(self):
        self.pricing_case()
        fields = dict(item="A", position="备选", reference="模拟", unit="码", tax="含税含运", moq=100,
                      need=200, extra=0, lead=2, quality="稳定", priority="设计", sample_status="passed",
                      delivery_status="possible")
        self.step("offer", "设计评分依据", vendor="甲厂", price=2, design_stars=2, **fields)
        self.step("offer", "配合度评分依据", vendor="甲厂", price=2, response_stars=2, **fields)
        def offer(name, price, stars, **kw):
            return self.step("offer", vendor=name, price=price, design_stars=stars,
                             response_stars=6-stars, reliability="模拟试单", novelty="模拟送样", **dict(fields, **kw))
        first = offer("甲厂", 2, 2)
        offer("乙厂", 4, 5)
        offer("丙厂", 1, 5)
        offer("丙厂", 1, 5, sample_status="failed")
        offer("丁厂", 1, 5, tax="含税不含运")
        offer("戊厂", 1, 5, need=300)
        url = self.step_url("offer")+"&performance=1"
        params = dict(action="compare_suppliers", basis=first.pk, price_weight=1, quality_weight=0,
                      delivery_weight=0, design_weight=0, response_weight=0, csrfmiddlewaretoken=self.csrf,
                      revision=self.order.revision)
        def trial(**fields):
            return self.client.post(url, dict(params, **fields))
        self.assertContains(trial(price_weight=0), "至少选一项")
        self.assertContains(trial(revision=0), "本单报价有更新")
        by_price = trial()
        self.assertContains(by_price, "同厂同一需求已有更新")
        self.assertContains(by_price, "样品未通过")
        self.assertContains(by_price, "请核实税费")
        self.assertContains(by_price, "单位或需求量不同")
        self.assertEqual([(r["vendor"],r["points"]) for r in by_price.context["ranked"]["results"]],
                         [("甲厂",100), ("乙厂",50)])
        self.assertContains(trial(design_weight=9), "1. 乙厂")
        self.assertContains(trial(response_weight=9), "1. 甲厂")
        self.assertContains(trial(design_weight=9, ceiling=600), "超过整批到厂上限")
        missing = trial(quality_weight=9)
        self.assertFalse(missing.context["ranked"]["results"])
        self.assertContains(missing, "缺少依据：初验品质")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, params["revision"])

    def test_supplier_history_only_counts_prior_confirmed_lines_and_first_inspections(self):
        from django.contrib.auth import get_user_model
        from enterprise_portal.trade_scorecard import performance
        self.pricing_case()
        fields = dict(item="A", category="标准件", spare=0, vendor="甲厂", name="带", purchase="P",
                      tax="含税", checks="对样", unit="码", unit_price=2, usage=1)
        for i, code in enumerate("ABCDE", 1):
            self.step("material", material=code, arrival=day(2 if code == "C" else -1), sequence=i, **fields)
        self.step("material", material="A", arrival=day(-1), sequence=1,
                  **dict(fields, spare=3, spare_pricing="free"))
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        receipt = dict(movement="到货验收", day=day(-1), amount=100, bad=0, location="仓", note="模拟")
        self.step("stock", material="A", **receipt)
        self.step("stock", material="A", **dict(receipt, day=day(), amount=3))
        self.step("stock", material="B", **dict(receipt, amount=102, bad=2))
        lot = dict(receipt, material="D", lot="Lot", lot_units=20, draw_pct=10, drawn=2,
                   failed=1, allowed_bad=0, inspection_rule="对样")
        self.step("stock", **lot)
        self.step("stock", **dict(lot, day=day(), lot="lot", failed=0))
        self.assertIsNone(performance(self.order, ["甲厂"])["甲厂"].delivery)
        other = get_user_model().objects.create_user(username="qa-other-vendor")
        self.order = TradeOrder.objects.create(owner=other, number="Other", customer="外", due=day(3), currency="CNY")
        self.assertIsNone(performance(self.order, ["甲厂"])["甲厂"].quality)
        self.order = TradeOrder.objects.create(owner=self.owner, number="Compare", customer="模拟", due=day(3), currency="CNY")
        self.step("design", item="B", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        for vendor in ("甲厂","乙厂"):
            self.step("offer", item="B", vendor=vendor, position="备选", reference="模拟", unit="码", price=2,
                      tax="含税含运", moq=100, need=200, extra=0, lead=2, quality="稳定", priority="价格")
        with self.assertNumQueries(1):
            stats = performance(self.order, ["甲厂", "乙厂"])
        a = stats["甲厂"]
        self.assertEqual((a.on_time, a.due, a.pending, a.clean, a.inspected), (1, 4, 1, 2, 4))
        self.assertIsNone(stats["乙厂"].quality)
        page = self.step_url("offer")
        self.assertContains(self.client.get(page), "查看各厂历史交期")
        result = self.client.get(page+"&performance=1")
        self.assertContains(result, "1 / 4 · 25.0%")
        self.assertContains(result, "2 / 4 · 50.0%")
        self.assertContains(result, "暂无可比交期")

    def test_held_lot_not_in_stock_or_supplier_clock_until_reinspection(self):
        self.pricing_case()
        line = self.step("material", item="A", material="M", category="标准件", spare=0, vendor="甲厂", name="带",
                         purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.step("payable", purchase_group=line.pk, total_cny=200, advance=0, credit_days=5, terms_proof="模拟")
        plain = dict(material="M", movement="到货验收", day=day(-1), amount=100, bad=0, location="仓", note="模拟")
        lot = dict(plain, lot="X12", lot_units=21, draw_pct=10, drawn=3, failed=1, allowed_bad=0, inspection_rule="对样")
        self.step("stock", "至少抽 3 个", **dict(lot, drawn=2))
        self.step("stock", "不能超过实抽数", **dict(lot, failed=4))
        self.step("stock", **lot)
        before = state(self.order)
        self.assertEqual(before["materials"]["M"].available, 0)
        self.assertIsNone(before["obligations"]["甲厂","P"]["due"])
        page = self.client.get(self.step_url("stock"))
        self.assertContains(page, "整批待复检 · 暂不计入库存")
        self.assertContains(page, "先等复检")
        self.assertNotContains(page, "建议补发")
        self.step("stock", "超过可用数量", **dict(plain, movement="生产领料"))
        self.step("stock", "已按批抽检", **plain)
        self.step("stock", "保持原实点", **dict(lot, allowed_bad=1))
        approved = self.step("stock", **dict(lot, lot="x12", failed=0, day=day()))
        self.assertEqual(approved.details["inspection"], "复检通过")
        self.step("stock", "不能重复验收", **lot)
        after = state(self.order)
        self.assertEqual(after["materials"]["M"].available, 100)
        self.assertEqual(after["obligations"]["甲厂","P"]["due"], day(5))
        self.assertNotContains(self.client.get(self.step_url("stock")), "整批待复检 · 暂不计入库存")
        returned = dict(plain, day=day(), movement="整批退回", lot="X12", note="退货交接单")
        self.step("stock", "只能退回", **returned)
        self.step("stock", **dict(lot, lot="X13"))
        returned["lot"] = "X13"
        self.step("stock", "退回数量须等于", **dict(returned, amount=80))
        self.step("stock", "退回日期不能早于", **dict(returned, day=day(-2)))
        self.step("stock", **returned)
        self.step("stock", "只能退回", **returned)
        self.step("stock", "不能重复验收", **dict(lot, lot="X13", failed=0))
        final = state(self.order)
        self.assertEqual(final["materials"]["M"].available, 100)
        self.assertEqual(final["materials"]["M"].issued, 0)
        self.assertEqual(final["inspection_lots"]["M","x13"]["inspection"], "已退回")
        self.assertEqual(final["obligations"]["甲厂","P"]["due"], day(5))

    def test_receiving_uses_revised_materials_without_repricing_signed_terms(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="改量", customer="模拟", currency="CNY", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        group = dict(item="A", material="M", category="标准件", spare=0, vendor="甲厂", name="带",
                     purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", unit_price=2)
        review = dict(decision="核对通过", sample="样", note="核对通过")
        line = self.step("material", usage=1, **group)
        self.step("review", **review)
        self.step("payable", purchase_group=line.pk, total_cny=200, advance=0, credit_days=1, terms_proof="模拟")
        self.step("material", usage=2, **group)
        self.step("review", **review)
        receipt = dict(material="M", movement="到货验收", day=day(), amount=100, bad=0, location="仓", note="模拟")
        self.step("stock", **receipt)
        page = self.client.get(self.step_url("payable"))
        self.assertContains(page, "尾款未起算")
        self.assertContains(page, "付款金额仍按原约定")
        second = self.step("stock", **receipt)
        self.assertNotIn("accepted_lines", second.details)
        page = self.client.get(self.step_url("payable"))
        self.assertContains(page, f"尾款到期 {day(1)}")
        self.assertContains(page, "约定 200 元")

    def test_opening_order_does_not_query_for_each_history_actor(self):
        from django.test.utils import CaptureQueriesContext
        from django.db import connection
        self.pricing_case()
        url = self.step_url("labor")
        self.client.get(url)

        def query_counts():
            with CaptureQueriesContext(connection) as captured:
                response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            return len(captured), sum('FROM "enterprise_portal_tradestep"' in r["sql"] for r in captured)

        small = query_counts()
        sample = self.order.steps.get(kind="labor")
        for _ in range(19):
            TradeStep.objects.create(order=self.order, actor=self.owner, kind="labor", details=sample.details)
        many = query_counts()
        self.assertEqual(many, small)
        self.assertEqual(many[1], 1)

    def test_explicit_sdn_lookup_validates_structure_and_never_writes_a_decision(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.pricing_case()
        revision = self.order.revision
        main = '42,"Blue, Ltd."' + ',-0-' * 10 + '\r\n43,Sample' + ',-0-' * 10
        aliases = '43,2,aka,"模拟 Bank",-0-'
        def submit(source=main, alt=aliases, tab="contract", **changes):
            data = dict(action="name_check", buyer_name="ＢＬＵＥ Ltd", paying_bank="模拟-bank", receiving_bank="某行",
                        published=day(), main=SimpleUploadedFile("SDN.CSV", source.encode("utf-8-sig")),
                        aliases=SimpleUploadedFile("ALT.CSV", alt.encode()), revision=revision, csrfmiddlewaretoken=self.csrf)
            return self.client.post(self.step_url(tab), {**data, **changes})
        page = submit()
        self.assertContains(page, "主名称相同 · 编号 42")
        self.assertContains(page, "别名相同 · 编号 43")
        self.assertContains(page, "收款行全称　某行")
        bulk = submit(source=main+"".join(f"\r\n{i},Company{i}" + ",-0-"*10 for i in range(100,20100)),
                      alt=aliases+"".join(f"\r\n{i},{i},aka,Alias{i},-0-" for i in range(100,20100)),
                      receiving_bank="Alias20099")
        self.assertContains(bulk, "别名相同 · 编号 20099")
        self.assertEqual(bulk.context["name_result"]["primary"], 20002)
        self.assertContains(submit(buyer_name="Red", paying_bank="Some"), "不能据此认定交易安全")
        for change in (dict(source=main + "\ninvalid"), dict(alt="44,2,aka,Bank,-0-"), dict(alt=aliases+"\n"+aliases),
                       dict(published=day(1)), dict(source=main+"\n"+main), dict(revision=revision-1)):
            response = submit(**change)
            self.assertTrue(response.context["name_form"].errors)
            self.assertNotIn("name_result", response.context)
        self.assertEqual(submit(tab="design").status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertFalse(self.order.steps.filter(kind="bank_review").exists())

    def test_bank_review_separates_warning_from_hold_and_rejects_incomplete_release(self):
        self.pricing_case()
        self.order.market = "Belarus"
        self.order.save(update_fields=["market"])
        self.assertFalse(state(self.order)["bank_review"]["note"])
        self.order.market = "Russia"
        self.order.save(update_fields=["market"])
        self.assertContains(self.client.get(self.step_url("contract")), "目的市场涉及俄罗斯")
        self.assertFalse(state(self.order)["bank_review"]["hold"])
        entry = dict(action="bank_review", buyer_name="模拟客户", buyer_country="中国", paying_country="ＲＵ",
                     bank_note="模拟付款行疑点", decision="暂缓放单")
        self.step("contract", **entry)
        page = self.client.get(self.step_url("payment"))
        self.assertContains(page, "付款行所在地涉及俄罗斯")
        self.assertContains(page, "模拟付款行疑点")
        self.assertFalse(page.context["bank_review_form"]["decision"].value())
        entry.update(decision="已人工复核", confirmed_review="on")
        self.step("payment", "请补齐买方", **entry)
        self.step("payment", "不能晚于今天", **entry, checked_on=day(1))
        self.assertTrue(state(self.order)["bank_review"]["hold"])
        self.assertFalse(state(self.order)["contract"])
        self.assertEqual(self.client.post(self.step_url("design"), dict(entry, csrfmiddlewaretoken=self.csrf)).status_code, 403)

    def test_precheck_carries_no_old_evidence_after_design_or_market_change(self):
        self.pricing_case()
        style = dict(item="A", name="缎带", request="涂层", spec="WIRE EDGE", color="蓝", qty=100,
                     per_box=50, sample="样", finishes=["植绒", "亮片", "丝印"])
        self.step("design", **style)
        url = self.step_url("contract")
        self.assertContains(self.client.get(url), "铁丝边、亮片或闪粉、油墨、印花或烫金、植绒或贴合")
        fields = dict(action="precheck", region="欧盟", destination="德国模拟进口方", wood="待确认",
                      composition_note="检测报告A")
        self.step("contract", "请先确认是否使用", **fields, pallet_note="未明")
        row = self.step("contract", **fields)
        self.assertEqual(row.kind, "precheck")
        self.assertEqual(len(row.details["missing"]), 3)
        self.assertFalse(state(self.order)["contract"])
        self.assertContains(self.client.get(url), "材质依据请核对 EU REACH")
        fields.update(region="英国大不列颠", destination="伦敦模拟进口方", wood="不使用",
                      pallet_note="纸箱", packing_note="已询进口方", origin_note="核过编码和产地")
        self.step("contract", "核实后勾选沿用", **fields)
        self.step("contract", **fields, same_basis="on")
        page = self.client.get(url)
        self.assertContains(page, "材质依据请核对 UK REACH")
        self.assertContains(page, "四类说明已填")
        self.assertFalse(page.context["precheck_form"]["same_basis"].value())
        self.step("design", **dict(style, color="黑"))
        page = self.client.get(url)
        self.assertContains(page, "款式有变，需重查")
        self.assertFalse(page.context["precheck_form"]["composition_note"].value())
        self.assertContains(page, "德国模拟进口方")
        self.assertEqual(self.client.post(self.step_url("design"), {**fields, "csrfmiddlewaretoken": self.csrf}).status_code, 403)

    def test_purchase_tax_trial_distinguishes_estimate_from_payment(self):
        self.pricing_case()
        revision = self.order.revision
        url = self.step_url("cost")
        data = {"csrfmiddlewaretoken": self.csrf, "action": "purchase_tax", "base_quote": 105,
                "invoiced": 113, "net_basis": 100, "refund_pct": 9}
        result = self.client.post(url, data)
        self.assertContains(result, "未确认退税条件")
        self.assertEqual(result.context["purchase_tax"]["difference"], 8)
        data["refund_checked"] = "on"
        result = self.client.post(url, data)
        self.assertContains(result, "乙预计可退 9.00 元")
        self.assertEqual(result.context["purchase_tax"], {"cash": 113, "net": 104, "refund": 9,
                                                          "difference": -1, "tax": 13, "cash_gap": 8})
        for change in ({"refund_pct": ""}, {"refund_pct": 14}, {"net_basis": 120}, {"invoiced": "113.001"}):
            invalid = self.client.post(url, {**data, **change})
            self.assertTrue(invalid.context["purchase_tax_form"].errors)
            self.assertNotContains(invalid, "乙预计净成本")
        zero = self.client.post(url, {**data, "refund_pct": 0})
        self.assertContains(zero, "乙预计可退 0.00 元")
        self.assertEqual(self.client.post(self.step_url("design"), data).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)

    def test_lead_note_cannot_be_mistaken_for_a_form_command(self):
        self.pricing_case()
        for note in ("trial", "idle", "floor_move", "check_load", "复核"):
            row = self.step("lead", channel="展会", segment="批发商", source="模拟", stage="等回复",
                            next_date=day(1), action=note)
            self.assertEqual(row.details["action"], note)

    def test_unmatched_action_cannot_become_a_normal_save(self):
        self.pricing_case()
        url = self.step_url("design")
        revision = self.order.revision
        data = dict(item="B", name="样品", request="模拟", spec="花带", color="蓝", qty=10, per_box=5,
                    sample="样", revision=revision, csrfmiddlewaretoken=self.csrf)
        for action in ("check_load", "carton_limit", "make_buy", "settle", "retired", "", ["settle", "trial"]):
            with self.subTest(action=action):
                response = self.client.post(url, {**data, "action": action})
                self.assertEqual(response.status_code, 403)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, revision)
        self.assertEqual(self.client.post(url, {**data, "revision": [revision, revision]}).status_code, 403)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.post(url, data), "本单已更新")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision + 1)

    def test_price_trial_and_material_trial_use_separate_forms(self):
        self.pricing_case()
        price = self.client.get(self.step_url("cost"))
        design = self.client.get(self.step_url("design"))
        self.assertContains(price, 'name="material_change"', count=1)
        self.assertNotContains(price, "新品试制")
        self.assertContains(design, "新品试制", count=1)
        self.assertNotContains(design, 'name="material_change"')
        for tab, action in (("design", "price_trial"), ("cost", "trial")):
            response = self.client.post(self.step_url(tab), {"action": action, "csrfmiddlewaretoken": self.csrf})
            self.assertEqual(response.status_code, 403)

    def test_batch_price_trial_marks_missing_inputs_and_does_not_revise_quotes(self):
        cost = self.pricing_case()
        offer = self.step("offer", item="A", vendor="模拟", position="备选", reference="模拟", unit="码",
                          price=2, tax="含税含运", moq=100, need=200, extra=0, lead=2, quality="稳定", priority="价格")
        self.step("cost", source="供应商实报", offer=offer.pk, old=1, **cost)
        self.step("design", item="B", name="其他", request="模拟", spec="卷带", color="白", qty=100, per_box=50, sample="样")
        rev = self.order.revision
        fields = dict(action="price_trial", price_basis="historic", material_change=10, delivery_change=50,
                      new_rate=5, floor=0, csrfmiddlewaretoken=self.csrf)
        result = self.client.post(self.step_url("cost"), fields)
        self.assertContains(result, "低于警戒线 1 款，待补 1 款")
        row = result.context["price_trial"]["lines"][0]
        self.assertEqual((row["cost"], row["margin"], row["suggested"]), (Decimal("1.12"), -12, Decimal("1.40")))
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, rev)
        self.step("labor", item="A", process="卷带", seconds=42, pieces=1, wage=10, factor=100)
        self.assertContains(self.client.post(self.step_url("cost"), fields), "请重新测算")

    def test_make_buy_requires_matching_scope_and_does_not_sum_old_measurements(self):
        self.pricing_case()
        fields = dict(action="make_buy", compare_item="A", basis="timed", scope="卷带\n装袋",
                      inside_extra=0, outside_price="0.4", outside_extra="0.1", inside_fixed=15,
                      outside_fixed=0, csrfmiddlewaretoken=self.csrf)
        url = self.step_url("labor")
        self.assertContains(self.client.post(url, fields), "尚缺 装袋")
        self.assertContains(self.client.post(url, dict(fields, scope="1) 卷带\n卷带")), "不能留空或重复")
        for seconds in (72, 36):
            self.step("labor", item="A", process="装袋", seconds=seconds, pieces=1, wage=10, factor=100)
        revision = self.order.revision
        result = self.client.post(url, fields)
        self.assertContains(result, "本批自产少花 15 元")
        self.assertEqual(result.context["make_buy"]["switch"], 50)
        self.assertContains(self.client.post(url, dict(fields, basis="actual")), "暂不比较")
        self.order.refresh_from_db()
        self.assertEqual(revision, self.order.revision)

    def test_interstage_queue_and_capacity_already_used_today(self):
        first, = self.prepare_reports()
        second = self.step("plan", item="A", station="包装", operator="乙", start=day(), machines=1,
                           workers=1, rate=30, process="包装", sequence=2)
        common = dict(day=day(), operator="甲", hours=3, bad=0, waste=0)
        self.step("report", plan=first.pk, used=100, good=100, **common)
        self.step("report", plan=second.pk, used=0, good=20, **common)
        stage = state(self.order)["plans"][str(second.pk)]
        self.assertEqual((stage.waiting, stage.queue_days, stage.next_count), (80, 3, 10))
        self.assertEqual(stage.finish, day(3))
        self.assertContains(self.client.get(self.step_url("report")), "约需 3 个生产日")
        self.step("report", plan=second.pk, used=0, good=10, **common)
        stage = state(self.order)["plans"][str(second.pk)]
        self.assertEqual((stage.waiting, stage.next_count, stage.begin, stage.finish), (70, 0, day(1), day(3)))

    def test_reusable_process_routes_keep_only_operations_and_measured_times(self):
        self.prepare_reports(two_stages=True)
        self.step("labor", item="A", process="卷带", seconds=3432, pieces=400, wage=14, factor=80, actual="0.03")
        url = self.step_url("plan")
        data = dict(action="save_route", shape="线轴打卷", title="试存路线", style="A",
                    revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertContains(self.client.post(url, dict(data, revision=0)), "刷新后核对")
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(response["Location"]), "已另存为新模板")
        self.assertNotContains(self.client.get(response.url), "已另存为新模板")
        stale = self.client.post(response.url, data)
        self.assertContains(stale, "工序或工时有更新")
        self.assertNotContains(stale, "已另存为新模板")
        self.assertNotContains(self.client.get(url + "&route_saved=1"), "已另存为新模板")
        template = self.order.steps.last()
        route = template.details["operations"]
        self.assertEqual([r["process"] for r in route], ["卷带", "贴标"])
        self.assertEqual(set(route[0]), {"process", "sequence", "station", "workers", "machines", "rate",
                                        "seconds", "pieces", "factor"})
        self.assertNotIn("seconds", route[1])
        self.pricing_case()
        previous = self.order.revision
        for tab in ("labor", "plan"):
            page = self.client.get(self.step_url(tab))
            self.assertContains(page, "查看我保存的工艺模板")
            self.assertNotContains(page, "试存路线")
            self.assertContains(self.client.get(self.step_url(tab)+"&routes=1"), "试存路线")
        labor = self.step_url("labor")+f"&route={template.pk}&operation=1"
        self.assertContains(self.client.get(labor), "试存路线")
        init = self.client.get(labor).context["form"].initial
        self.assertEqual(str(init["seconds"]), "3432")
        self.assertNotIn("wage", init)
        plan = self.step_url("plan")
        init = self.client.get(plan+f"&route={template.pk}&operation=2").context["form"].initial
        self.assertEqual(init["process"], "贴标")
        self.assertNotIn("operator", init)
        for shape, name in (("roll","粘纸管"), ("bow","机器结"), ("hand","手结蝴蝶结"), ("pail","制桶")):
            draft = self.client.get(plan+f"&route={shape}&operation=1").context["form"].initial
            self.assertEqual(draft["process"], name)
            self.assertNotIn("rate", draft)
        self.assertEqual(self.client.get(plan+"&route=roll&operation=0").status_code, 404)
        self.order.refresh_from_db()
        self.assertEqual(previous, self.order.revision)
        other, _ = self.verified_client(self.other_owner)
        foreign = TradeOrder.objects.create(owner=self.other_owner, number="Other", customer="模拟",
                                             currency="CNY", due=day(10))
        foreign_url = self.ops+f"?order={foreign.pk}&tab=plan"
        self.assertNotContains(other.get(foreign_url), "试存路线")
        self.assertEqual(other.get(foreign_url+f"&route={template.pk}").status_code, 404)

    def test_workshop_totals_do_not_connect_missing_days_or_mix_stages(self):
        from enterprise_portal.trade_risks import workshop
        first,second=self.prepare_reports(two_stages=True)
        def put(kind,**details):
            return TradeStep.objects.create(order=self.order,actor=self.owner,kind=kind,details=details)
        for days,good,hours,plan in [(-14,1,1,first),(-13,0,1,first),(-11,10,1,first),
                                      (0,30,3,first),(0,2,1,first),(0,1,3,second)]:
            put("report",day=str(day(days)),plan=str(plan.pk),good=good,hours=str(hours),bad=1)
        old=put("idle",day=str(day()),plan=str(first.pk),minutes=5,people=4,reason="设备故障")
        put("idle_cancel",original=str(old.pk),explanation="误报")
        put("idle",day=str(day(-1)),plan=str(first.pk),minutes=30,people=2,reason="待料")
        with self.assertNumQueries(3):
            data=workshop(self.owner,day(),"卷带")
        self.assertEqual(data["lost"],60)
        self.assertEqual(data["mean"],"7")
        self.assertEqual(data["path"],"M10,128.00 M110,12.00 M660,35.20")
        self.assertIsNone(workshop(self.other_owner,day(),"卷带"))
        page=self.client.get(self.ops+"?report=risks&process=卷带")
        self.assertContains(page,"待料 · 60")
        self.assertContains(page,"平均 7 合格件")
        self.assertContains(page,"未填日报",count=11)
        self.assertContains(page,'height="44.00"')
        self.assertNotContains(page,"设备故障")
        self.assertEqual(workshop(self.owner,day(),"贴标")["mean"],"0.333333")
        put("idle",day=str(day()),plan=str(second.pk),minutes=1,people=2,reason="其他")
        third=put("plan",process="新工序")
        put("idle",day=str(day()),plan=str(third.pk),minutes=10,people=1,reason="其他")
        idle_only=self.client.get(self.ops+"?report=risks&process=新工序")
        self.assertContains(idle_only,"尚无产量日报")
        self.assertContains(idle_only,"已记停工 10 人分钟")
        self.assertContains(idle_only,"level=1&amp;process=%E6%96%B0%E5%B7%A5%E5%BA%8F")
        self.assertNotContains(idle_only,"<circle")

    def test_downtime_uses_report_scope_and_never_changes_output(self):
        from django.contrib.auth import get_user_model
        plan,=self.prepare_reports()
        member=get_user_model().objects.create_user(username="floor-time-qa")
        self.step("assign", member=member.username, duty="report", method="分配")
        target=reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=report&idle=1"
        owner_url=self.step_url("report")+"&idle=1"
        staff=fixtures.EmailVerifiedClient()
        staff.force_login(member)
        entry=dict(action="idle",plan=plan.pk,start=f"{day(-1)}T09:30",end=f"{day(-1)}T10:00",
                   reason="待料",note="等卷芯",people=3,revision=self.order.revision)
        self.assertContains(staff.post(target,dict(entry,end=f"{day(1)}T10:00")),"请核对已结束")
        self.assertContains(staff.post(target,dict(entry,revision=0)),"本单已更新")
        self.assertEqual(staff.post(target,entry).status_code,302)
        self.order.refresh_from_db()
        page=self.client.get(owner_url)
        self.assertContains(page,"累计 90 人分钟")
        self.assertContains(page,"等卷芯")
        self.assertContains(staff.post(target,dict(entry,revision=self.order.revision,start=f"{day(-1)}T09:59")),"重叠")
        row=self.order.steps.get(kind="idle")
        cancel=dict(action="idle_cancel",original=row.pk,explanation="重复抄录",revision=self.order.revision)
        self.assertEqual(staff.post(target,cancel).status_code,403)
        self.assertEqual(self.client.post(owner_url,dict(cancel,csrfmiddlewaretoken=self.csrf)).status_code,302)
        self.assertContains(self.client.get(owner_url),"累计 0 人分钟")
        self.assertContains(self.client.get(owner_url),"已撤回，不计入统计")
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        self.order.refresh_from_db()
        self.step("assign",member=member.username,duty="report",method="撤回")
        self.assertEqual(staff.get(target).status_code,403)

    def test_report_log_preview_is_local_explicit_and_requires_validated_save(self):
        from django.contrib.auth import get_user_model
        first, second = self.prepare_reports(two_stages=True)
        member = get_user_model().objects.create_user(username="entry-text-qa")
        self.step("assign", member=member.username, duty="report", method="分配")
        worker_url = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=report"
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(member)
        def preview(line, version=self.order.revision):
            return staff.post(worker_url, dict(action="read_report", revision=version, entry_text=line))
        snippet = "今天，A款，卷带，甲班，3人时，合格100件，不良0件，投入100米，报废0米"
        self.assertContains(preview(snippet, 0), "本单有更新")
        mismatch = preview(snippet)
        self.assertContains(mismatch, "单位与本款领料单位")
        self.assertNotIn("used", mismatch.context["form"].initial)
        self.assertFalse(preview("合格１，０００件").context["form"].initial.get("good"))
        snippet = snippet.replace("米", "码")
        unknown = preview("昨天，A款，2人3小时，合格1,000件，不良1件，不良2件，投入100米")
        self.assertContains(unknown, "未能唯一确定工序")
        self.assertContains(unknown, "出现多次")
        incomplete = unknown.context["form"].initial
        self.assertEqual(incomplete["day"], day(-1))
        for key in ("plan","good","hours","bad","used"):
            self.assertFalse(incomplete.get(key))
        self.assertContains(preview("卷带，投入100克，报废0米"), "单位与本款领料单位")
        filled = preview(snippet)
        self.assertContains(filled, "尚未保存")
        values = filled.context["form"].initial
        self.assertEqual(values, dict(plan=str(first.pk), day=day(), operator="甲班", hours="3",
                                      good="100", bad="0", used="100", waste="0"))
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        self.assertContains(staff.post(worker_url, dict(values, revision=self.order.revision, good=101)), "超过该工序")
        self.assertEqual(staff.post(worker_url, dict(values, revision=self.order.revision)).status_code, 302)
        record = self.order.steps.get(kind="report")
        self.assertNotIn("entry_text", record.details)
        self.assertEqual(state(self.order)["plans"][str(first.pk)].done, 100)

    def test_floor_inspection_needs_correction_then_owner_review(self):
        from django.contrib.auth import get_user_model
        self.prepare_reports()
        member = get_user_model().objects.create_user(username="site-qa")
        self.step("assign", member=member.username, duty="report", method="分配")
        url = self.step_url("report")+"&inspection=1"
        worker_url = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=report&inspection=1"
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(member)
        data = dict(action="floor_check", inspector="班长", day=day(-2), zone="包材区", place="A 排",
                    rule="模拟检查表", findings="缺位置标识", result="待整改", due=day(-1))
        self.assertContains(staff.post(worker_url, data), "请填整改负责人")
        self.assertEqual(staff.post(worker_url, dict(data, responsible="甲", revision=self.order.revision)).status_code, 302)
        issue = self.order.steps.get(kind="floor_check")
        def review(decision, worker=False):
            self.order.refresh_from_db()
            details = dict(action="floor_review", issue=issue.pk, person="核对员", basis="模拟处理依据",
                           revision=self.order.revision, decision=decision)
            if worker:
                return staff.post(worker_url, details)
            return self.client.post(url, dict(details, csrfmiddlewaretoken=self.csrf))
        self.assertContains(review("复查通过"), "请先登记整改")
        self.assertEqual(review("待复查", True).status_code, 302)
        self.assertEqual(review("复查通过", True).status_code, 403)
        self.assertEqual(review("待整改").status_code, 302)
        self.assertContains(self.client.get(self.step_url("report")), "现场巡检有 1 项待处理，逾期 1 项")
        self.assertEqual(review("待复查", True).status_code, 302)
        self.assertEqual(review("复查通过").status_code, 302)
        self.assertNotContains(self.client.get(self.step_url("report")), "现场巡检有 1 项待处理")
        self.assertContains(staff.get(worker_url), "模拟处理依据", count=4)
        self.assertContains(staff.get(worker_url), "0 项待处理")

    def test_floor_move_waits_for_receipt_and_does_not_change_report_counts(self):
        from django.contrib.auth import get_user_model
        first, second = self.prepare_reports(two_stages=True)
        self.step("report", plan=first.pk, used=100, good=100, day=day(), operator="甲", hours=3, bad=0, waste=0,
                  note="仅报工人可见")
        member = get_user_model().objects.create_user(username="floor-qa")
        self.step("assign", member=member.username, duty="report", method="分配")
        owner_url = self.step_url("report")+"&floor=1"
        staff_url = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=report&floor=1"
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(member)
        data = dict(action="floor_move", plan=first.pk, units=60, zone="半成品区", slot="架三二层",
                    sender="卷带班", tag="H-001", csrfmiddlewaretoken=self.csrf)
        def send(**changes):
            self.order.refresh_from_db()
            return self.client.post(owner_url, dict(data, revision=self.order.revision, **changes))
        self.assertContains(self.client.get(self.step_url("report")), "车间交接")
        self.assertEqual(send().status_code, 302)
        self.assertContains(send(units=41, tag="H-002"), "超过本工序")
        self.assertContains(send(units=1), "已交过这个标识")
        first_move = self.order.steps.filter(kind="floor_move").get()
        page = staff.get(staff_url)
        self.assertContains(page, "架三二层")
        self.assertContains(page, "未交 40 件")
        self.assertContains(page, "贴标")
        self.assertNotContains(page, "仅报工人可见")
        def take(**changes):
            self.order.refresh_from_db()
            args = dict(action="floor_receipt", movement=first_move.pk, decision="接收", checked=59,
                        receiver="贴标班", placement="退回原工位核数", revision=self.order.revision)
            return staff.post(staff_url, dict(args, **changes))
        self.assertContains(take(), "点数不符")
        self.assertContains(take(checked=60, revision=0), "本单已更新")
        self.assertEqual(take(decision="退回").status_code, 302)
        self.assertEqual(send(units=100).status_code, 302)
        current = self.order.steps.filter(kind="floor_move").last()
        self.assertEqual(take(movement=current.pk, checked=100, placement="贴标线入口").status_code, 302)
        self.assertContains(staff.get(staff_url), "贴标线入口")
        self.assertNotEqual(take(movement=current.pk, checked=100).status_code, 302)
        self.assertEqual(self.order.steps.filter(kind="floor_receipt").count(), 2)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
        self.assertEqual(state(self.order)["plans"][str(second.pk)].done, 0)
        self.step("assign", member=member.username, duty="report", method="撤回")
        self.assertEqual(staff.get(staff_url).status_code, 403)

    def test_wage_review_adds_time_and_piece_work_without_double_count_or_payment(self):
        from django.contrib.auth import get_user_model
        first, second = self.prepare_reports(two_stages=True)
        fields = dict(operator="代填人", day=day(), hours=3, bad=0, waste=0)
        hours = self.step("report", plan=first.pk, used=100, good=100, **fields)
        pieces = self.step("report", plan=second.pk, used=0, good=20, **fields)
        page = self.step_url("report")
        self.assertContains(self.client.get(page), "按人时或合格件核算")
        url = page + "&wages=1"
        def record(row, method, rate, **changes):
            self.order.refresh_from_db()
            args = dict(action="work_rate", report_id=row.pk, method=method, wage_rate=rate, shift="早班",
                        payee="模拟工人", evidence="班组核对", revision=self.order.revision,
                        csrfmiddlewaretoken=self.csrf, confirm="on")
            return self.client.post(url, dict(args, **changes))
        self.assertContains(record(first, "按人时", "14"), "有效")
        self.assertContains(record(hours, "按人时", "14", revision=0), "请刷新")
        self.assertEqual(record(hours, "按人时", "14").status_code, 302)
        self.assertContains(self.client.get(url), "1 份日报待核对")
        self.assertEqual(record(pieces, "按合格件", "0.03").status_code, 302)
        self.assertContains(self.client.get(url), "已核算 42.60 元")
        self.assertEqual(record(hours, "按人时", "15.005").status_code, 302)
        after = self.client.get(url)
        self.assertContains(after, "已核算 45.62 元")
        self.assertContains(after, "第 2 版")
        self.assertEqual(len(after.context["weekly"]), 1)
        self.assertEqual(len(after.context["daily"]), 2)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
        self.order.refresh_from_db()
        worker = get_user_model().objects.create_user(username="wage-report-check")
        self.step("assign", member=worker.username, duty="report", method="分配")
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks")+f"?order={self.order.pk}&tab=report"
        self.assertNotContains(staff.get(tasks), "模拟工人")
        self.assertEqual(staff.get(tasks+"&wages=1").status_code, 403)
        self.assertEqual(staff.post(tasks, {"action":"work_rate"}).status_code, 403)

    def test_staff_period_guards_whole_shift_and_preserves_old_team_names(self):
        from enterprise_portal.trade_contacts import overview, picks
        self.prepare_reports()
        directory = self.ops+"?directory=staff"
        fields = dict(label="临时甲", area="包装", specialty="烫金", source="模拟招募",
            employment="暑期", first_day=day(), last_day=day(1), status="候选", csrfmiddlewaretoken=self.csrf)
        self.assertContains(self.client.post(directory, dict(fields, last_day=day(-1))), "不能早于到岗日")
        self.assertEqual(self.client.post(directory, fields).status_code, 302)
        worker = TradeContact.objects.get(owner=self.owner, label="临时甲")
        edit = directory+f"&edit={worker.pk}"
        self.assertEqual(overview(self.owner)["staff"], 0)
        self.assertNotContains(self.client.get(directory), "选单排班")
        self.assertContains(self.client.get(directory+"&q=暑期"), "临时甲")
        key = dict(item="A", station="烫金", operator="临时甲", start=day(), machines=1, workers=1,
                   rate=50, process="烫金", sequence=3, extra_days=f"{day(1)} {day(2)}")
        self.step("plan", "尚未确认在岗", **key)
        fields.update(status="在岗")
        self.assertEqual(self.client.post(edit, dict(fields, version=1)).status_code, 302)
        self.assertEqual(list(picks(self.owner,"staff")), [worker])
        self.assertEqual(overview(self.owner)["staff"], 1)
        self.step("plan", "超出在岗日期", **key)
        self.assertEqual(self.order.steps.filter(kind="plan").count(), 1)
        self.assertEqual(self.client.post(edit, dict(fields, last_day=day(2), version=2)).status_code, 302)
        self.step("plan", **key)
        self.step("plan", "临时甲 超出在岗日期", **dict(key, sequence=2, operator="另一班",
            process="印刷", station="印刷机"))
        self.assertEqual(self.client.post(edit, dict(fields, first_day=day(-4), last_day=day(-1),
                                                     version=3)).status_code, 302)
        self.assertEqual(overview(self.owner)["staff"], 0)
        self.assertFalse(picks(self.owner,"staff").exists())
        self.assertNotContains(self.client.get(directory), "选单排班")
        self.assertEqual(self.order.steps.filter(kind="plan").count(), 2)

    def test_plan_counts_actual_workdays_in_both_directions_and_excludes_days_off(self):
        self.prepare_reports()
        key = dict(item="A", station="烫金", operator="乙", start=day(), machines=1, workers=1, rate=50,
                   process="烫金", sequence=2, week="双休", rest_days=str(day()))
        self.step("plan", "不能既休息又补班", extra_days=str(day()), **key)
        plan = self.step("plan", extra_days=f"{day(1)} {day(2)} {day(9)} {day(10)}", **key)
        stage = state(self.order)["plans"][str(plan.pk)]
        self.assertEqual((stage.begin, stage.finish, stage.latest), (day(1), day(2), day(9)))
        self.assertEqual((stage.work_note, stage.next_count), ("今日未排班", 0))
        self.assertContains(self.client.get(self.step_url("plan")), "2 个生产日")

    def test_supplier_payment_is_linked_once_can_be_undone_and_requires_actual_fx(self):
        self.prepare_reports()
        material = self.order.steps.get(kind="material")
        terms = dict(purchase_group=material.pk, total_cny=200, advance=60, advance_due=day(),
                     credit_days=60, terms_proof="模拟协议")
        self.step("payable", **terms)
        money = self.step("payment", direction="实际支出", amount=80, day=day(), ref="付款001", note="实际付款")
        args = dict(action="settle", transaction_ref=money.pk, target_bill=material.pk, basis="凭证")
        self.step("payable", "请勿改写", amount_cny=90, **args)
        self.step("payable", amount_cny=80, **args)
        page = self.client.get(self.step_url("payable"))
        self.assertContains(page, "已核对 80 元，待核对 120 元")
        self.assertContains(page, "定金 0，尾款 120")
        self.step("payable", "已经核对过", amount_cny=80, **args)
        self.step("payable", "低于已核对", **dict(terms, total_cny=75))
        self.step("payable", **dict(args, target_bill="undo"))
        page = self.client.get(self.step_url("payable"))
        self.assertContains(page, "待核对 200 元")
        self.assertEqual(page.context["outflow"], 80)
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 1)

    def test_supplier_terms_wait_for_all_accepted_units_and_keep_history(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="采购账期", customer="模拟",
                                               currency="USD", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        for seq, key in enumerate(["甲", "乙"], 1):
            line = self.step("material", item="A", material=key, category="标准件", spare=3, spare_pricing="free",
                             vendor="甲厂", name=key, purchase="P", tax="含税", arrival=day(), sequence=seq,
                             checks="对样", unit="码", usage=1, unit_price=2)
        terms = dict(purchase_group=line.pk, total_cny=400, advance=120, advance_due=day(-5),
                     credit_days=60, terms_proof="模拟协议")
        self.step("payable", "请先核对通过", **terms)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.step("payable", "不能大于约定", **dict(terms, advance=401))
        self.step("payable", **terms)
        for name in ("甲", "乙"):
            self.step("stock", material=name, movement="到货验收", day=day(-4), amount=103,
                      bad=int(name=="乙"), location="仓", note="模拟")
        self.assertContains(self.client.get(self.step_url("payable")), "尾款未起算")
        def trial(currency):
            response = self.client.post(self.shipping, dict(action="forecast", currency=currency,
                                        opening=100, csrfmiddlewaretoken=self.csrf))
            return response.context["cash"]
        cash = trial("CNY")
        self.assertEqual((cash["late_payable"], cash["pending"], cash["periods"][0]["gap"]), (120, 280, 20))
        report=self.client.post(self.ops+"?report=risks",dict(action="forecast",currency="CNY",
            opening=100,csrfmiddlewaretoken=self.csrf))
        self.assertEqual(report.context["cash"],cash)
        self.assertContains(report,self.shipping+f"?order={self.order.pk}&amp;tab=payable",count=2)
        self.assertEqual(trial("USD")["periods"][2]["outgo"], 0)
        money = self.step("payment", direction="实际支出", amount=10, day=day(), ref="美元001", note="模拟")
        match = dict(action="settle", transaction_ref=money.pk, target_bill=line.pk, basis="模拟银行折算凭据")
        self.step("payable", "外币订单请填写", **match)
        self.step("payable", "超过该采购单", amount_cny=401, **match)
        self.step("payable", amount_cny=70, **match)
        self.assertEqual(trial("CNY")["late_payable"], 50)
        self.step("stock", material="乙", movement="到货验收", day=day(-1), amount=1, bad=0, location="仓", note="补齐")
        self.step("stock", material="乙", movement="到货验收", day=day(), amount=1, bad=0, location="仓", note="另送")
        page = self.client.get(self.step_url("payable"))
        self.assertContains(page, f"尾款到期 {day(59)}")
        self.assertContains(page, "尾款 280 元")
        self.step("payable", **dict(terms, credit_days=45, terms_proof="修改协议"))
        page = self.client.get(self.step_url("payable"))
        self.assertEqual(len(page.context["obligations"]), 1)
        self.assertEqual(len(page.context["history"]), 2)
        self.assertContains(page, f"尾款到期 {day(44)}")
        self.assertEqual([p["outgo"] for p in trial("CNY")["periods"]], [50, 330, 330])
        other, csrf = self.verified_client(self.other_owner)
        other_trial = other.post(self.shipping, dict(action="forecast", currency="CNY",
                                 opening=0, csrfmiddlewaretoken=csrf))
        self.assertEqual(other_trial.context["cash"]["periods"][-1]["outgo"], 0)

    def test_monthly_workbook_filters_owner_and_month_without_double_count_or_formulas(self):
        from io import BytesIO
        from openpyxl import load_workbook
        for name, owner, currency, when in (("模拟", self.owner, "CNY", day()),
                                            ("外币", self.owner, "USD", day()),
                                            ("别家", self.other_owner, "CNY", day()),
                                            ("旧账", self.owner, "CNY", day(-40))):
            order = TradeOrder.objects.create(owner=owner, number=name, customer="模拟", currency=currency, due=day())
            for kind, data in [
                ("payment", dict(direction="客户到账", ref="00123", amount="50", note="=1+1")),
                ("payment", dict(direction="实际支出", ref="00234", amount="20.5", note="合计", expense_type="工资")),
                ("payment", dict(direction="客户退款", ref="00345", amount="1", note="退差价")),
                ("report", dict(plan="4", operator="车间", hours="2.5", good=12, bad=0)),
                ("ship", dict(stage="已报关", ref="B01", note="单据"))]:
                TradeStep.objects.create(order=order, actor=owner, kind=kind, details=dict(data, day=str(when)))
        fields = dict(action="month_book", month=str(day())[:7], csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.shipping, dict(fields, month="2026-13")).status_code, 400)
        response = self.client.post(self.shipping, fields)
        self.assertIn("no-store", response["Cache-Control"])
        sheet = load_workbook(BytesIO(response.content))
        self.assertEqual(list(sheet["按币种汇总"].values)[1:], [
            (fields["month"], c, 50, 1, 20.5, 28.5) for c in ("CNY", "USD")])
        self.assertEqual(sheet["收支流水"].max_row, 7)
        self.assertEqual(sheet["收支流水"]["F2"].value, "00123")
        self.assertEqual(sheet["收支流水"]["J2"].data_type, "s")
        for name in ("工资及装柜劳务", "出运凭证索引", "报工工时"):
            self.assertEqual(sheet[name].max_row, 3)
        limited = fixtures.EmailVerifiedClient()
        limited.force_login(self.registrar)
        self.assertEqual(limited.post(self.shipping, fields).status_code, 403)

    def test_month_work_rates_are_optional_latest_and_separate_from_paid_expenses(self):
        from io import BytesIO
        from openpyxl import load_workbook
        for title, user, when in (("时", self.owner, day()), ("件", self.owner, day()),
                                  ("外", self.other_owner, day()), ("旧", self.owner, day(-40)),
                                  ("待", self.owner, day())):
            order = TradeOrder.objects.create(owner=user, number=title, customer="模拟", currency="USD", due=day())
            report = TradeStep.objects.create(order=order, actor=user, kind="report", details=dict(
                day=str(when), plan="1", operator="代填", good=10, bad=0, hours="2"))
            if title == "待":
                continue
            for amount in ("777.77", "4.50" if title == "件" else "30.00"):
                TradeStep.objects.create(order=order, actor=user, kind="work_rate", details=dict(
                    day=str(when), report_id=str(report.pk), payee="=测试甲", shift="早班",
                    method="按合格件" if title == "件" else "按人时", amount=amount,
                    wage_rate="0.45" if title == "件" else "15", quantity="10" if title == "件" else "2"))
        fields = dict(action="month_book", month=str(day())[:7], csrfmiddlewaretoken=self.csrf)
        plain = load_workbook(BytesIO(self.client.post(self.shipping, fields).content))
        self.assertNotIn("工钱核对", plain.sheetnames)
        book = load_workbook(BytesIO(self.client.post(self.shipping, dict(fields, include_rates="on")).content))
        self.assertEqual(book["工钱核对"].max_row, 4)
        self.assertIn("待核对", [row[5] for row in book["工钱核对"].values])
        self.assertEqual(list(book["按人或班组汇总"].values)[1:], [(fields["month"], "=测试甲", 2, 30, 4.5, 34.5)])
        self.assertEqual(book["按人或班组汇总"]["B2"].data_type, "s")
        self.assertEqual(book["按币种汇总"].max_row, 1)
        self.assertEqual(book["工资及装柜劳务"].max_row, 1)

    def test_expenses_split_only_once_and_compare_present_budgets(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="运费", customer="模拟",
                                               currency="CNY", due=day(10))
        self.step("contract", contract="C", amount=1000, deposit=0, balance_date=day(10), terms="模拟")
        fields = dict(direction="实际支出", day=day(), amount=400, ref="装柜", note="模拟",
                      expense_type="装柜劳务", container_no="模拟柜", evidence="凭证.png")
        self.step("payment", "分项合计 300", expense_lines="200 甲\n100 乙", **fields)
        self.step("payment", "拆分第 1 行", expense_lines="NaN 甲", **fields)
        self.step("payment", "退款不能填写", **dict(fields, direction="客户到账"))
        saved = self.step("payment", expense_lines="200 甲\n100 乙\n100 丙", **fields)
        self.assertIn("分为 3 项", saved.details["result"])
        saved = self.step("payment", **dict(fields, amount=2420, expense_budget=2500, ref="代理", expense_type="货代"))
        self.assertIn("比预计少付 80", saved.details["result"])
        self.step("payment", **dict(fields, amount=50, ref="临时", expense_type="货代"))
        result = self.client.get(self.step_url("payment"))
        self.assertContains(result, "有预算部分差额 -80")
        self.assertContains(result, "2 笔实付 2470")
        self.assertEqual(result.context["outflow"], 2870)
        self.assertEqual(result.context["balance"], 1000)

    def test_same_bank_reference_cannot_be_counted_twice_across_orders(self):
        def create(number, customer="客户甲", currency="CNY"):
            self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer=customer,
                                                   currency=currency, due=day(10))
            self.step("contract", contract=number, amount=100, deposit=0, balance_date=day(10), terms="模拟")

        receipt = dict(direction="客户到账", day=day(), note="模拟")
        create("A")
        self.step("payment", ref="Single", amount=100, **receipt)
        self.step("payment", "不能小于本单", ref="bad", amount=11, receipt_total=10, **receipt)
        self.step("payment", "只适用于客户到账", ref="bad", amount=11, receipt_total=55,
                  **dict(receipt, direction="实际支出"))
        self.step("payment", ref="Split", amount=35, receipt_total=100, **receipt)
        self.assertContains(self.client.get(self.step_url("payment")), "整笔到账金额")
        create("B")
        self.step("payment", "该流水已登记", ref="single", amount=100, **receipt)
        self.step("payment", "该流水已登记", ref="SINGLE", amount=1, receipt_total=101, **receipt)
        self.step("payment", "该流水已登记", ref="Split", amount=65, **receipt)
        self.step("payment", "与首笔不一致", ref="Split", amount=65, receipt_total=120, **receipt)
        self.step("payment", "与首笔不一致", ref="Split", amount=65, receipt_total=100,
                  **dict(receipt, day=day(-1)))
        self.step("payment", "超过整笔", ref="split", amount=66, receipt_total=100, **receipt)
        create("C", customer="客户乙")
        self.step("payment", "与首笔不一致", ref="Split", amount=65, receipt_total=100, **receipt)
        create("D", currency="USD")
        self.step("payment", "与首笔不一致", ref="Split", amount=65, receipt_total=100, **receipt)
        self.order = TradeOrder.objects.get(owner=self.owner, number="B")
        self.step("payment", ref="SPLIT", amount=65, receipt_total=100, **receipt)
        self.assertEqual(state(self.order)["paid"], 65)
        create("E")
        self.step("payment", "超过整笔", ref="sPLIt", amount="0.000001", receipt_total=100, **receipt)
        self.assertEqual(state(self.order)["paid"], 0)
        other = TradeOrder.objects.create(owner=self.other_owner, number="F", customer="客户甲",
                                          currency="CNY", due=day(10))
        TradeStep.objects.create(order=other, actor=self.other_owner, kind="payment",
                                 details=dict(ref="Other", amount="100", day=str(day()), direction="客户到账"))
        self.step("payment", ref="Other", amount=100, **receipt)

    def test_cash_plan_keeps_overdue_currency_and_actual_payments_separate(self):
        for name, owner, currency, due in (("早到期", self.owner, "CNY", -1),
                                           ("外币", self.owner, "USD", 1),
                                           ("别人", self.other_owner, "CNY", 1),
                                           ("期外", self.owner, "CNY", 91)):
            order = TradeOrder.objects.create(owner=owner, number=name, customer="模拟", currency=currency, due=day(5))
            TradeStep.objects.create(order=order, actor=owner, kind="contract",
                                     details=dict(amount="200", deposit="0", balance_date=str(day(due))))
        self.order = TradeOrder.objects.create(owner=self.owner, number="分期", customer="模拟",
                                               currency="CNY", due=day(50))
        self.step("contract", contract="C", amount=1000, deposit=300, deposit_date=day(30),
                  balance_date=day(60), terms="模拟")
        for i, (direction, amount) in enumerate((("客户到账", 150), ("客户退款", 50), ("实际支出", 200))):
            self.step("payment", direction=direction, day=day(), amount=amount, ref=str(i), note="模拟")
        count = TradeStep.objects.count()
        fields = dict(action="forecast", currency="CNY", opening=80, csrfmiddlewaretoken=self.csrf,
                      expenses=f"{day(1)} 150 租金\n{day(30)} 10 运费\n{day(90)} 80 工资")
        response = self.client.post(self.shipping, fields)
        self.assertContains(response, "最大缺口 70")
        result = response.context["cash"]
        self.assertEqual(result["overdue"], 200)
        self.assertEqual([(p["income"], p["outgo"], p["balance"], p["low_day"]) for p in result["periods"]],
                         [(200, 160, 120, day(1)), (900, 160, 820, day(1)), (900, 240, 740, day(1))])
        self.assertEqual(len(result["details"]), 6)
        risk_url=self.ops+"?report=risks&level=1"
        overview=self.client.post(risk_url,fields)
        self.assertEqual(overview.context["cash"],result)
        self.assertContains(overview,"最大缺口 70")
        self.assertContains(overview,self.shipping+f"?order={self.order.pk}&amp;tab=payment")
        self.assertEqual(overview.context["risks"]["selected"],"1")
        self.assertNotIn("cash",self.client.post(risk_url,dict(fields,expenses="明天 1 元")).context)
        for bad in ("明天 90 工资", f"{day(91)} 8 租金", f"{day()} NaN 工资", f"{day()} -5 退款"):
            response = self.client.post(self.shipping, dict(fields, expenses=bad))
            self.assertContains(response, "第 1 行")
            self.assertNotIn("cash", response.context)
        self.assertEqual(TradeStep.objects.count(), count)
        limited = fixtures.EmailVerifiedClient()
        limited.force_login(self.registrar)
        self.assertEqual(limited.get(self.shipping).status_code, 403)
        self.assertEqual(limited.post(self.shipping, fields).status_code, 403)

    def test_design_attributes_keep_source_and_normalize_confirmed_roll_measurements(self):
        self.pricing_case()
        data = dict(item="A", name="模拟", request="原话", spec="模拟", color="红", qty=100, per_box=50,
                    sample="原样", fabric="仿麻", theme="秋季", finishes=["丝印","拷边","丝印"],
                    width="6.3 cm", width_mm=63, length="9.144米/卷", roll_unit="码", roll_size=10)
        self.step("design", "核实毫米", **dict(data, width_mm=50))
        self.step("design", "核实米和码", **dict(data, roll_unit="米"))
        self.step("design", "同时填写每卷", **dict(data, roll_unit=""))
        row = self.step("design", **data)
        self.assertEqual(row.details["finishes"], ["丝印","拷边"])
        self.assertEqual(row.details["length"], "9.144米/卷")
        self.assertEqual(Decimal(row.details["length_metres"]), Decimal("9.144"))
        response = self.client.get(self.step_url("design")+f"&copy={row.pk}")
        self.assertContains(response, "丝印、拷边")
        self.assertEqual(response.context["form"]["finishes"].value(), ["丝印","拷边"])

    def test_barcodes_preserve_zeros_and_stop_conflicts_in_current_order(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Barcodes", customer="模拟",
                                               currency="CNY", due=day(10))
        fields = dict(name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        self.step("design", "末位校验码不符", item="A", code="4006381333930", other_barcodes="on", **fields)
        self.step("design", "13 位数字", item="A", code="36000291452", **fields)
        self.step("design", "本款的单件条码重复", item="A", code="4006381333931", carton_code="4006381333931", **fields)
        saved = self.step("design", item="A", code=" 00360 00291452 ", carton_code="4006381333931", **fields)
        self.assertEqual(saved.details["code"], "0036000291452")
        self.step("design", "款号 A 的外箱条码重复", item="B", code=" 4006381333931", **fields)
        self.step("design", item="A", code="0036000291452", carton_code="厂-A", other_barcodes="on", **fields)
        self.step("design", item="B", code="4006381333931", **fields)

    def test_recall_cross_checks_quote_versions_and_superseded_designs_without_guessing(self):
        self.pricing_case()
        self.quote(sample_status="passed",delivery_status="possible")
        payload=dict(item="A",name="仿麻带",request="礼品",spec="单卷 3 米",color="白色",
                     qty=100,per_box=50,customer_part="603",paper="专用卷标",sample="样",width_mm="63.00",
                     code="4006381333931")
        self.step("design",**payload)
        self.step("design",**dict(payload,width_mm="163",paper="新标签",per_box=20))
        target=self.ops+"?report=recall"
        def search(words,client=None,csrf=None):
            return (client or self.client).post(target,dict(csrfmiddlewaretoken=csrf or self.csrf,words=words))
        self.assertContains(self.client.get(target),"查历次报价")
        old=search("今年给模拟 63 mm 仿麻带报过什么价？")
        self.assertContains(old,"专用卷标")
        self.assertContains(old,"已有新版，请勿照用")
        self.assertNotContains(old,"新标签")
        self.assertContains(search("模拟 603 白色的卷标和箱规是多少？"),"每箱 20 件")
        self.assertContains(search("4006 3813 33931"),"每箱 50 件")
        self.assertNotContains(search("去年 模拟 603"),"专用卷标")
        current=search("测试客户 38 毫米 罗纹带")
        self.assertContains(current,"核对这版报价")
        self.assertContains(current,"单价 3.22 CNY/m")
        self.assertNotContains(search("测试客户 138mm"),"核对这版报价")
        self.assertContains(search("a b c d e f g"),"请输入一到六个关键词")
        peer,token=self.verified_client(self.other_owner)
        self.assertNotContains(search("模拟",peer,token),"新标签")
        self.assertNotContains(search("38mm",peer,token),"核对这版报价")

    def test_monthly_cash_series_keeps_currency_dates_gaps_and_owner_separate(self):
        from datetime import date
        from enterprise_portal.trade_turnover import months
        today = date(2027,2,12)
        def record(owner, currency, rows):
            order=TradeOrder.objects.create(owner=owner,number=currency+str(owner.pk),
                                            currency=currency,customer="模拟",due=today)
            for date_text, movement, amount in rows:
                TradeStep.objects.create(order=order,actor=owner,kind="payment",
                                         details=dict(day=date_text,direction=movement,amount=amount))
        record(self.owner,"CNY",[("2026-02-28","客户到账","4444"),("2026-03-01","客户到账","100"),
             ("2026-03-02","实际支出","100"),("2027-01-28","客户到账","0.000001"),
             ("2027-02-01","客户到账","6"),("2027-02-02","客户退款","4"),
             ("2027-02-12","实际支出","8"),("2027-02-13","实际支出","222")])
        record(self.owner,"USD",[("2026-09-10","客户到账","32")])
        record(self.other_owner,"CNY",[("2027-01-26","客户到账","6500")])
        with self.assertNumQueries(1):
            data = months(self.owner,today,"CNY")
        self.assertEqual(data["names"],["CNY","USD"])
        self.assertEqual(data["series"][0]["amounts"],["100","0","100","0"])
        self.assertFalse(data["series"][1]["count"])
        self.assertEqual(data["series"][-1]["amounts"],["6","4","8","-6"])
        self.assertEqual(data["line"].count("M"),2)
        self.assertEqual(data["line"].count("L"),1)
        self.assertEqual(dict(data["totals"])["收支净额"],"-5.999999")
        self.assertEqual(dict(months(self.owner,today,"USD")["totals"])["收支净额"],"32")
        url = self.ops+"?report=turnover"
        from unittest.mock import patch
        with patch("enterprise_portal.trade_views.timezone.localdate",return_value=today):
            page=self.client.get(url)
        self.assertContains(page,"-5.999999")
        self.assertContains(page,"返回经营总览")
        self.assertNotContains(page,"6500")
        self.assertEqual(self.client.post(url,dict(csrfmiddlewaretoken=self.csrf)).status_code,403)

    def test_empty_order_shortcuts_do_not_confuse_first_use_and_empty_filter(self):
        cost = self.client.get(self.ops, {"step": "cost"})
        self.assertContains(cost, "<h1>成本与售价</h1>")
        self.assertContains(cost, "先在下方建立询盘或订单")
        self.assertNotContains(cost, "选择一张单据开始核算")
        new_link = self.ops + "?new=1"
        self.assertContains(self.client.get(self.shipping), f'href="{new_link}"')
        self.assertContains(self.client.get(new_link), "<details open><summary>＋ 新建询盘或订单")
        self.pricing_case()
        shipping = self.client.get(self.shipping, {"q": "absent"})
        self.assertContains(shipping, "没有匹配的单据")
        self.assertNotContains(shipping, f'href="{new_link}"')
        for step, label in [("cost", "成本与售价"), ("material", "备料与采购"),
                            ("stock", "库存与收发料"), ("documents", "核对单据")]:
            filtered = self.client.get(self.ops, {"step": step, "q": "absent"})
            self.assertContains(filtered, f"<h1>{label}</h1>")
            self.assertNotContains(filtered, "<details open><summary>＋ 新建询盘或订单")
            self.assertContains(filtered, f'href="?step={step}">清除')
            listing = self.client.get(self.ops, {"step": step})
            self.assertContains(listing, f'?order={self.order.pk}&amp;tab={step}')
        self.assertNotContains(self.client.get(self.ops, {"step": "unknown"}), "tab=unknown")

    def assert_practice_isolated(self, queries):
        # Live policy checks may read this owner's access mode and revision only.
        table = '"enterprise_portal_tradeenablement"'
        policy = (f'select {table}."mode" as "mode", {table}."revision" as "revision" '
                  f'from {table} where {table}."owner_id" = {self.owner.pk}')
        for query in queries:
            sql = query["sql"].lower()
            if sql in (policy + ' limit 1', policy + f' order by {table}."owner_id" asc limit 1'):
                continue
            for private in ("enterprise_portal_trade", "workbench_customer", "enterprise_portal_businessquote",
                            "enterprise_portal_ownercustomer", "enterprise_portal_ownersupplier"):
                self.assertNotIn(private, sql)

    def test_practice_is_stateless_and_only_accepts_simulation_choices(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.pricing_case()
        target = self.ops+"?report=practice"
        listing = self.client.get(self.ops)
        self.assertNotContains(listing, "模拟订单练习")
        self.assertNotContains(listing, "report=practice")
        with CaptureQueriesContext(connection) as queries:
            result = self.client.get(target)
        self.assertNotContains(result,self.order.number)
        self.assertNotContains(result,self.owner.username)
        self.assertContains(result,"暂不能放单")
        self.assertContains(result,"第 5 箱 · 每箱 15 件")
        self.assertContains(result,"应到 278.1 米，计费 270 米，参考总价 540 元")
        self.assertContains(result,"5.7639 元")
        self.assertContains(result,"778.13 元")
        self.assertIn("no-store",result.headers["Cache-Control"])
        self.assert_practice_isolated(queries)
        ready = self.client.get(target+"&qty=120&vendor=3&margin=25&paid=100&cargo=copy")
        self.assertContains(ready,"可以交给负责人复核放单")
        self.assertContains(ready,"8.8000 元")
        self.assertNotContains(ready,"（尾箱）")
        self.assertContains(self.client.get(target+"&paid=100&cargo=shipped"),"请先交提单副本")
        self.assertContains(self.client.get(target+"&paid=0&cargo=copy"),"还要收齐")
        for extra in ("&qty=666", "&paid=0&paid=100", "&order="+str(self.order.pk)):
            self.assertEqual(self.client.get(target+extra).status_code,403)
        self.assertEqual(self.client.post(target,dict(csrfmiddlewaretoken=self.csrf)).status_code,403)
        self.assertEqual(TradeOrder.objects.count(),1)
        self.assertEqual(TradeStep.objects.count(),2)

    def test_private_progress_renders_only_step_presence_without_order_data(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.pricing_case()
        self.step("offer",vendor="SENSITIVE-VENDOR",item="A",position="固定",reference="模拟",unit="码",
                  price="345.67",tax="含税含运",moq=20,need=200,extra=0,lead=2,quality="稳定",priority="价格")
        version = self.order.revision
        self.assertContains(self.client.get(self.step_url("design")),"隐私展示")
        target = self.ops+"?report=display"
        data = dict(csrfmiddlewaretoken=self.csrf,selected_order=self.order.pk)
        with CaptureQueriesContext(connection) as queries:
            page = self.client.post(target,data)
        self.assertContains(page,"有记录</b>",count=3)
        self.assertContains(page,"已结束展示，返回单据列表")
        for text in (self.order.pk,self.order.number,self.order.customer,self.owner.username,
                     self.order.due,"USD","SENSITIVE-VENDOR","345.67","卷带","selected_order","<form","<script"):
            self.assertNotContains(page,str(text))
        self.assertIn("no-store",page.headers["Cache-Control"])
        self.assertEqual(page.headers["Referrer-Policy"],"no-referrer")
        sql = " ".join(q["sql"] for q in queries if "enterprise_portal_trade" in q["sql"])
        self.assertIn('"kind"',sql)
        for field in ('"customer"','"details"','"number"','"content"'):
            self.assertNotIn(field,sql)
        self.assertEqual(self.client.get(target).status_code,403)
        self.assertEqual(self.client.post(target,dict(data,action="save")).status_code,403)
        self.assertEqual(self.client.post(target,dict(data,selected_order="x")).status_code,404)
        peer,token=self.verified_client(self.other_owner)
        self.assertEqual(peer.post(target,dict(data,csrfmiddlewaretoken=token)).status_code,404)
        self.order.refresh_from_db()
        self.assertEqual(version,self.order.revision)

    def pricing_case(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Pricing", customer="模拟",
                                               currency="USD", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        return dict(item="A", usage=2, loss=0, tube="0.2", disc="0.1", bag="0.2", carton=5,
                    other="0.1", rent=10, freight=10, customs=10, margin=20, exchange=7, basis="模拟")

    def test_container_check_includes_all_styles_and_cannot_update_an_order(self):
        self.pricing_case()
        self.step("design", item="B", name="花带", request="模拟", spec="卷带", color="蓝", qty=50, per_box=50, sample="样")
        fields = dict(length=40, width=30, height=20, net=9, gross=10, marks="模拟", confirmed_marks="on")
        self.step("pack", item="A", first=1, **fields)
        url = self.step_url("pack")
        load = dict(action="check_load", capacity="0.1", payload=20, revision=self.order.revision,
                    csrfmiddlewaretoken=self.csrf)
        self.assertContains(self.client.post(url, load), "还有 1 款未装箱")
        partial = self.client.post(url, dict(load, freight_total="100"))
        self.assertContains(partial, "请补齐后再分摊")
        self.assertNotIn("freight_shares", partial.context)
        self.step("pack", item="B", first=3, **fields)
        revision = self.order.revision
        stale = self.client.post(url, dict(load, freight_total="100", share_by="cbm"))
        self.assertIsNone(stale.context.get("freight_shares"))
        self.assertIsNone(stale.context.get("load"))
        self.assertContains(stale, "请核对当前装箱清单后重新试算")
        self.assertContains(stale, 'name="freight_total" value="100"')
        panel = stale.content.decode().split('value="check_load"', 1)[0].rsplit("<form", 1)[1]
        self.assertIn(f'name="revision" value="{revision}"', panel)
        load["revision"] = revision
        response = self.client.post(url, load)
        self.assertContains(response, "体积占 72.00%")
        self.assertContains(response, "载重占 150.00%（超重）")
        self.assertContains(response, "至少需要 2 柜")
        self.assertContains(self.client.post(url, dict(load, inside_width=70)), "一并填写")
        narrow = self.client.post(url, dict(load, door_width=29, door_height=25))
        self.assertContains(narrow, "箱规与柜内或柜门尺寸不符")
        self.assertNotContains(narrow, "至少需要")
        fit = self.client.post(url, dict(load, inside_length=35, inside_width=100, inside_height=50,
                                         door_width=40, door_height=25, payload=30))
        self.assertContains(fit, "至少需要 1 柜")
        shared = self.client.post(url, dict(load, freight_total="100", share_by="cbm"))
        self.assertContains(shared, "整批费用分摊 · 100.00 元")
        self.assertEqual({r["item"]:r["amount"] for r in shared.context["freight_shares"]},
                         {"A":"66.67", "B":"33.33"})
        self.assertContains(self.client.post(url, dict(load, freight_total="-1")), "errorlist")
        self.order.refresh_from_db()
        self.assertEqual(revision, self.order.revision)

    def test_special_process_rechecks_supplier_and_cost_before_contract(self):
        pricing = self.pricing_case()
        design = dict(item="A", name="提花带", request="模拟", spec="定位印", color="红", qty=100,
                      per_box=50, sample="样")
        self.step("design", **design)
        self.assertContains(self.client.get(self.step_url("offer")), "提花、定位印")
        design["critical_process"] = "双面定位印"
        self.step("design", **design)
        quote = dict(item="A", vendor="甲厂", position="备选", reference="模拟", price=2, unit="码",
                     tax="含税含运", moq=200, need=200, lead=2, quality="稳定", priority="价格")
        signed = dict(contract="C", amount=100, deposit=0, balance_date=day(5), terms="模拟")
        pending = self.step("offer", **quote)
        self.assertIn("特殊工艺待核实", pending.details["result"])
        self.assertNotIn(str(pending.pk), dict(self.client.get(self.step_url("cost")).context["form"].fields["offer"].choices))
        self.step("contract", "签约前请先", **signed)
        quote.update(sample_status="passed", delivery_status="possible", capability="甲厂样卡 C-17")
        valid = self.step("offer", **quote)
        self.step("contract", "签约前请先", **signed)
        first = self.step("cost", source="供应商实报", offer=valid.pk, **pricing)
        self.step("offer", **dict(quote, sample_status="failed"))
        self.step("draft", "已有更新的工艺回复", cost=first.pk, valid=day(2), confirm="on")
        self.step("contract", "签约前请先", **signed)
        self.step("offer", **quote)
        self.step("design", **dict(design, color="蓝"))
        self.assertContains(self.client.get(self.step_url("offer")), "重新核实工艺和价格")
        latest = self.step("offer", **dict(quote, capability="新样卡 C-18"))
        actual = self.step("cost", source="供应商实报", offer=latest.pk, **pricing)
        self.step("draft", cost=actual.pk, valid=day(2), confirm="on")
        contract = self.step("contract", **signed)
        self.assertEqual(contract.details["process_basis"]["A"]["cost"], actual.pk)
        self.assertContains(self.client.get(self.step_url("contract")), "新样卡 C-18")

    def test_critical_process_after_signature_rechecked_before_first_receipt(self):
        pricing = self.pricing_case()
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=day(5), terms="模拟")
        design = dict(item="A", name="花带", request="改款", spec="定位印", color="红", qty=100,
                      per_box=50, sample="样", critical_process="双面定位印")
        self.step("design", **design)
        self.step("design", "原款含必核工艺", **dict(design, critical_process=""))
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="甲厂", name="M",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        review = dict(decision="核对通过", sample="样", note="模拟")
        self.step("review", "承接工厂和价格", **review)
        quote = dict(item="A", vendor="甲厂", position="备选", reference="模拟", price=2, unit="码",
                     tax="含税含运", moq=200, need=200, lead=2, quality="稳定", priority="价格",
                     sample_status="passed", delivery_status="possible", capability="甲厂试样记录")
        receipt = dict(material="M", movement="到货验收", day=day(), amount=100, bad=0, location="仓", note="模拟")
        for i in (1, 2):
            vendor = self.step("offer", **quote)
            cost = self.step("cost", source="供应商实报", offer=vendor.pk, **pricing)
            self.step("stock", "请先核对通过生产指令", **receipt)
            decision = self.step("review", **review)
            self.assertEqual(decision.details["process_costs"], {"A":cost.pk})
            if i == 1:
                self.step("offer", **dict(quote, delivery_status="impossible"))
                self.step("stock", "请先核对通过生产指令", **receipt)
        self.step("stock", **receipt)
        self.step("offer", **dict(quote, lead=40))
        self.step("stock", **dict(receipt, movement="生产领料"))
        self.assertNotIn("process_basis", self.order.steps.get(kind="contract").details)

    def test_small_batch_shortfall_and_break_even_in_order_currency(self):
        cost = self.pricing_case()
        fields = dict(item="A", vendor="工厂", position="备选", reference="模拟", price=2, unit="码",
                      tax="含税含运", moq=400, need=200, lead=2, quality="稳定", priority="价格")
        pending = self.step("offer", **fields)
        self.assertIn("需多购 400 元材料", pending.details["result"])
        self.step("cost", "请先取得补价确认", source="供应商实报", offer=pending.pk, **cost)
        charged = self.step("offer", extra=50, **fields)
        self.assertIn("0.25 元/码", charged.details["result"])
        saved = self.step("cost", source="供应商实报", offer=charged.pk, old="0.7", **cost)
        self.assertIn("分摊每件 0.5 元", saved.details["result"])
        self.assertEqual(saved.details["break_even"], "0.8000")
        self.assertIn("预计亏损 10 USD", saved.details["result"])
        waived = self.step("offer", extra=0, **fields)
        profitable = self.step("cost", source="供应商实报", offer=waived.pk, old=1, **cost)
        self.assertNotIn("亏损", profitable.details["result"])

    def test_compare_offers_only_when_units_and_inbound_charges_are_known(self):
        self.pricing_case()
        fields = dict(item="A", vendor="工厂", position="备选", reference="模拟", price=96,
                      tax="含税含运", moq=10, need=10, lead=2, quality="稳定", priority="价格")
        measured = self.step("offer", unit="kg", yards_per_kg="29.5", **fields)
        self.assertEqual(Decimal(measured.details["yard_price"]), Decimal("3.254237"))
        self.assertEqual(Decimal(measured.details["price"]), 96)
        self.assertContains(self.client.get(self.step_url("offer")), "含税到厂 3.254237 元/码")
        fabric = self.step("offer", unit="公斤", width_mm=50, gsm=100, **fields)
        self.assertEqual(Decimal(fabric.details["yard_price"]), Decimal("0.438912"))
        self.step("offer", "请同时填写带宽和克重", unit="千克", gsm=90, **fields)
        self.step("offer", "请勿重复添加", unit="米", inbound=10, **fields)
        untouched = self.step("offer", unit="件", **fields)
        self.assertNotIn("yard_price", untouched.details)
        unpriced = dict(fields, tax="不含税不含运")
        waiting = self.step("offer", unit="米", inbound=10, **unpriced)
        self.assertNotIn("yard_price", waiting.details)
        loaded = self.step("offer", unit="米", charge_tax=20, inbound=10, extra=10, **unpriced)
        self.assertEqual(Decimal(loaded.details["landed_total"]), 1000)
        self.assertEqual(Decimal(loaded.details["yard_price"]), Decimal("91.44"))
        rolled = self.step("offer", unit="卷", roll_metres=300, **fields)
        self.assertEqual(Decimal(rolled.details["yard_price"]), Decimal("0.292608"))

    def test_cost_include_landed_fees_exactly_once_and_only_when_present(self):
        cost = self.pricing_case()
        offer = self.step("offer", item="A", vendor="工厂", position="备选", reference="模拟", unit="码",
                          price=2, tax="不含税不含运", moq=1, need=200, lead=2, quality="稳定", priority="价格",
                          inbound=10, charge_tax=20)
        fields = dict(cost, offer=offer.pk, source="供应商实报")
        self.assertTrue(self.client.get(self.step_url("cost")).context["form"].extra_open)
        self.step("cost", "另列税运费共 30 元", **fields)
        included = self.step("cost", arrival_costs="include", **fields)
        elsewhere = self.step("cost", arrival_costs="included", **dict(fields, freight=20, customs=30))
        self.assertEqual(Decimal(included.details["cost_cny"]), Decimal("5.4"))
        self.assertEqual(included.details["unit_cost"], elsewhere.details["unit_cost"])
        reverse = self.step("cost", arrival_costs="include", target=2, **dict(fields, source="反推估价"))
        self.assertEqual(Decimal(reverse.details["material_budget"]), 980)

    def test_process_charges_use_confirmed_basis_and_cannot_be_added_twice(self):
        cost = self.pricing_case()
        self.step("design", item="A", name="仿麻布，定位印+0.03拷边带", request="模拟", spec="卷带",
                  color="红", qty=100, per_box=50, sample="样")
        offer = self.step("offer", item="A", vendor="模拟", position="备选", reference="模拟", unit="码",
                          price=2, tax="含税含运", moq=100, need=220, extra=0, lead=2, quality="稳定", priority="价格")
        self.assertContains(self.client.get(self.step_url("cost")), "品名提到 定位印 +0.03")
        data = dict(cost, source="供应商实报", offer=offer.pk, loss=10)
        self.step("cost", "待核实的加价", **data)
        self.step("cost", "请清空加价", **data, fee_name_1="定位印", fee_basis_1="已含或不另计", fee_price_1="0.03")
        base = self.step("cost", **data, fee_name_1="定位印", fee_basis_1="已含或不另计")
        fees = dict(fee_name_1="定位印", fee_basis_1="每采购单位", fee_price_1="0.03")
        self.step("cost", "重复", **data, **fees, fee_name_2="定位印", fee_basis_2="每件", fee_price_2="1")
        higher = self.step("cost", **data, **fees, fee_name_2="烫金", fee_basis_2="每件", fee_price_2="0.05",
                           fee_name_4="植绒", fee_basis_4="整批", fee_price_4="10")
        self.assertEqual(Decimal(higher.details["fee_total"]), Decimal("21.6"))
        self.assertEqual(Decimal(higher.details["cost_cny"])-Decimal(base.details["cost_cny"]), Decimal("0.216"))
        self.assertEqual(higher.details["breakdown"]["工艺加价"], "0.216")
        self.assertContains(self.client.get(self.step_url("cost")+f"&copy={higher.pk}"), "植绒 10 元")
        reverse = self.step("cost", **cost, source="反推估价", reverse_unit="码", reverse_extra=10, target=2, **fees)
        self.assertEqual(Decimal(reverse.details["max_price"]), Decimal("4.97"))
        self.assertIn("定位印", reverse.details["result"])
        self.step("draft", "反推估价不能生成", cost=reverse.pk, valid=day(3), confirm="on")

    def test_cost_reverse_with_or_without_a_supplier_is_estimate_only(self):
        cost = self.pricing_case()
        self.assertContains(self.client.get(self.step_url("cost")), "反推采购上限")
        self.step("cost", "正向测算请选择有效", source="供应商实报", **cost)
        reverse = dict(cost, source="反推估价", reverse_unit="码", reverse_extra=10)
        self.step("cost", "请填写反推目标售价", **reverse)
        saved = self.step("cost", target=2, **reverse)
        self.assertEqual(Decimal(saved.details["max_price"]), 5)
        self.assertEqual(Decimal(saved.details["material_budget"]), 1000)
        self.step("draft", "反推估价不能生成", cost=saved.pk, valid=day(5), confirm="on")
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        loss = self.step("cost", old="0.1", **reverse)
        self.assertNotIn("max_price", loss.details)
        self.assertIn("不足以覆盖材料", loss.details["result"])
        offer = self.step("offer", item="A", vendor="工厂", position="备选", reference="模拟", unit="码",
                          price=6, tax="含税含运", moq=100, need=200, extra=10, lead=2, quality="稳定", priority="价格")
        compare = self.step("cost", source="反推估价", offer=offer.pk, old=2, **cost)
        self.assertIn("现有报价超出上限", compare.details["result"])
        forward = self.step("cost", source="供应商实报", offer=offer.pk, **cost)
        self.assertEqual(Decimal(forward.details["unit_cost"]), Decimal("1.88571429"))
        self.step("cost", source="反推估价", offer=offer.pk, old=2, **cost)
        draft_form = self.client.get(self.step_url("draft")).context["form"]
        self.assertEqual([v for v, _ in draft_form.fields["cost"].choices if v], [str(forward.pk)])
        self.assertEqual(self.client.get(self.step_url("material")).context["form"].initial["vendor"], "工厂")
        self.step("draft", cost=forward.pk, valid=day(5), confirm="on")
        self.assertEqual(BusinessQuoteDraft.objects.count(), 1)

    def prepare_reports(self, issued=100, *, two_stages=False, mixed=False):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Reports", customer="模拟",
                                               currency="CNY", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        materials = [("M", "码", 1)]
        if mixed:
            materials.append(("N", "克", 2))
        for seq, (key, unit, usage) in enumerate(materials, 1):
            self.step("material", item="A", material=key, category="标准件", spare=0, vendor="模拟工厂", name=key,
                      purchase="P", tax="含税", arrival=day(), sequence=seq, checks="对样", unit=unit,
                      usage=usage, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for key, _, usage in materials:
            for movement, amount in (("到货验收", 100 * usage), ("生产领料", issued * usage)):
                self.step("stock", material=key, movement=movement, day=day(), amount=amount, bad=0, location="仓", note="模拟")
        stages = ["卷带", "贴标"] if two_stages else ["卷带"]
        return [self.step("plan", item="A", process=stage, station="机", operator="班", start=day(), task_sample="样品柜 2",
                          machines=1, workers=1, rate=100, sequence=seq) for seq, stage in enumerate(stages, 1)]

    def test_bill_keeps_confirmed_width_when_the_original_column_describes_fabric(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.pricing_case()
        for code, width in (("B", "25.00"), ("C", "63"), ("D", "25")):
            self.step("design", item=code, name="花带", request="模拟", spec="卷带", color="白",
                      qty=10, per_box=5, sample="样", length="3米", fabric="雪纱", width="雪纱", width_mm=width)
        url = self.step_url("material")
        args = dict(action="bill_trial", raw_extra=3, tubes=0, discs=0, per_bag=0, roll_labels=0, box_labels=0,
                    style_codes=["B","C"], rolls="on", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        trial = self.client.post(url, args)
        raw = trial.context["bill"]["raw"]
        self.assertEqual(len(raw), 2)
        self.assertEqual({r["gross"] for r in raw}, {Decimal("30.9")})
        for width in ("25mm", "63mm"):
            self.assertContains(trial, width)
        args["style_codes"].append("D")
        data = self.client.post(url, dict(args, action="bill_book"))
        book = load_workbook(BytesIO(data.content))
        totals = list(book["主料汇总"].values)[1:]
        self.assertEqual(len(totals), 2)
        self.assertEqual(sorted(r[4] for r in totals), [30.9, 61.8])
        for sheet, index in (("主料汇总", 1), ("采购需求草稿", 4)):
            labels = [r[index] for r in list(book[sheet].values)[1:]]
            for width in ("25mm", "63mm"):
                self.assertTrue(any(width in label and "雪纱" in label for label in labels))

    def test_bill_trial_checks_lengths_carton_boundaries_and_revision(self):
        self.pricing_case()
        item = dict(name="花带", request="模拟", spec="卷带", color="蓝", qty=25, per_box=10,
                    sample="样", length="3码/卷", width="25mm")
        self.step("design", item="B", **item)
        self.step("design", item="C", **item)
        self.step("design", item="D", **dict(item, color="白"))
        old = self.order.revision
        args = dict(action="bill_trial", raw_extra=3, tubes=1, discs=2, per_bag=8, roll_labels=1,
                    box_labels=2, revision=old, csrfmiddlewaretoken=self.csrf)
        url = self.step_url("material")
        self.assertContains(self.client.post(url, args), "errorlist")
        args["rolls"] = "on"
        response = self.client.post(url, args)
        self.assertContains(response, "主料尚未算全")
        self.assertEqual(response.context["bill"]["needs_length"], ["A"])
        self.assertEqual(len(response.context["bill"]["raw"]), 2)
        self.assertContains(self.client.post(url, dict(args, revision=old-1)), "重新算料")
        args["style_codes"] = ["B", "B"]
        values = self.client.post(url, args).context["bill"]["totals"]
        self.assertEqual([values[k] for k in ("qty", "tubes", "discs", "bags", "box_labels", "boxes")],
                         [25, 25, 50, 5, 6, 3])
        self.assertEqual(values["gross"], Decimal("70.6374"))
        self.assertEqual(self.client.post(self.step_url("stock"), args).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, old)

    def test_instruction_sheet_before_production_and_after_packing(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from django.core.exceptions import ValidationError
        from enterprise_portal.trade_sheets import extract
        self.pricing_case()
        def download():
            args = dict(action="instruction_book", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
            result = self.client.post(self.step_url("review"),args)
            return load_workbook(BytesIO(result.content))
        self.assertIn("请勿投产", download().active["A1"].value)
        link = self.step_url("pack").replace("&", "&amp;")
        review = self.client.get(self.step_url("review"))
        self.assertContains(review, "计划箱号不能用于打印箱唛")
        self.assertContains(review, f'href="{link}">去装箱核对正唛和侧唛')
        self.assertNotContains(review, "#packing-export")
        self.assertContains(self.client.get(self.step_url("pack")), "预览正唛和侧唛")
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="工厂", name="M",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        checked = dict(decision="核对通过", sample="样", note="模拟", buyer_po="001", remarks="说明甲\n说明乙")
        self.step("review", "下单日期", **checked, placed=day(1))
        self.step("review", "顺延后的箱号", **checked, start_box=99999999)
        self.step("review", **checked, start_box=7001, placed=day())
        book = download()
        sheet = book.active
        self.assertIn("指令已核对", sheet["A1"].value)
        self.assertEqual([sheet[c].value for c in ("F13", "G13", "L14", "N14", "W14")], [7001, 7002, 100, 2, "待核对"])
        self.assertEqual(book.worksheets[2]["A4"].value, "说明乙")
        with self.assertRaisesMessage(ValidationError, "计划箱号不能当作实际"):
            extract(list(sheet.values), "pack")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        book = download()
        self.assertIn("与计划不符", book.worksheets[1]["D4"].value)
        review = self.client.get(self.step_url("review"))
        self.assertContains(review, f'href="{link}#packing-export">去装箱核对正唛和侧唛')
        packing = self.client.get(self.step_url("pack"))
        self.assertContains(packing, 'id="packing-export"', count=1)
        self.assertContains(packing, 'value="packing_book" disabled')
        self.assertEqual([book.active[c].value for c in ("S14", "U14", "W14")], [0.048,18,20])

    def test_preproduction_sample_requires_new_edition_and_recheck(self):
        self.pricing_case()
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="工厂", name="M",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        review = dict(decision="核对通过", sample="样", note="确认")
        self.step("review", **review)
        form = dict(action="proof", item="A", version="V1", evidence="仅老板看到的客户反馈", decision="退回整改",
                    defect="裁掉了图案", checkpoint="核对印花边距")
        self.step("sample", "请填写发现的问题", **dict(form, checkpoint=""))
        self.step("sample", **form)
        self.assertContains(self.client.get(self.step_url("review")), "去确认产前样")
        self.step("review", "请先确认本版产前样", **review)
        receipt = dict(material="M", movement="到货验收", day=day(), amount=100, bad=0, location="仓", note="模拟")
        self.step("stock", "请先核对通过生产指令", **receipt)
        ok = dict(form, decision="确认封样", defect="", location="样品柜三", checkpoint="按封样检查")
        self.step("sample", "复样的新编号", **ok)
        ok.update(version="V2")
        self.step("sample", "整改与复验结果", **ok)
        ok.update(correction="已缩菲林，已复核")
        self.step("sample", **ok)
        self.step("review", **review)
        for tab in ("material", "review", "quality"):
            page = self.client.get(self.step_url(tab))
            self.assertContains(page, "核对印花边距")
            self.assertNotContains(page, form["evidence"])
        self.step("design", item="A", name="丝带", request="加宽", spec="新规格", color="红", qty=100, per_box=50, sample="样")
        self.step("review", "请先确认本版产前样", **review)
        self.step("sample", **dict(ok, version="V3"))
        self.step("review", **review)
        self.step("stock", **receipt)
        locked = self.client.get(self.step_url("sample"))
        self.assertContains(locked, "产前样已锁定")
        self.assertNotContains(locked, "保存本次确认")
        self.step("sample", "产前样已锁定", **form)
        self.assertEqual(self.order.steps.filter(kind="proof").count(), 3)

    def test_proof_checklist_carries_to_documents_and_inspection_but_private_notes_do_not(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.pricing_case()
        proof = dict(action="proof", item="A", evidence="内部客户反馈", checkpoint="双面印花无切边")
        older = self.step("sample", expect_success="产前样记录已保存", **proof, decision="退回整改", version="1", defect="客户记录缺陷")
        latest = self.step("sample", **dict(proof, checkpoint="耐磨"), decision="确认封样", version="2",
                           location="三号柜", correction="已重做")
        for tab, action in [("review", "instruction_book"), ("material", "bill_book")]:
            args = dict(action=action, raw_extra=0, tubes=0, discs=0, per_bag=0, roll_labels=0, box_labels=0,
                        rolls="on", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
            doc = self.client.post(self.step_url(tab), args)
            text = str([list(ws.values) for ws in load_workbook(BytesIO(doc.content))])
            self.assertIn("双面印花无切边", text)
            self.assertIn("耐磨", text)
            self.assertNotIn("内部客户反馈", text)
            self.assertNotIn("客户记录缺陷", text)
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="工厂", name="M",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="确认")
        for move in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=move, day=day(), amount=100, bad=0, location="仓", note="模拟")
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=day(),
                         machines=1, workers=1, rate=100, sequence=1)
        self.assertContains(self.client.get(self.step_url("report")), "双面印花无切边")
        self.step("report", plan=plan.pk, used=100, good=100, day=day(), operator="甲", hours=3, bad=0, waste=0)
        check = dict(item="A", day=day(), checked=10, defects=0, decision="通过", note="模拟")
        self.step("quality", "尚未逐项通过", **check, checked_proof=[latest.pk])
        self.step("quality", **dict(check, defects=1, decision="待返工"), checked_proof=[latest.pk])
        self.step("quality", "尚未逐项通过", **dict(check, decision="复检通过"))
        passed = self.step("quality", **dict(check, decision="复检通过"), checked_proof=[older.pk, latest.pk])
        self.assertEqual(passed.details["proof_results"], [["双面印花无切边", True], ["耐磨", True]])
        self.assertContains(self.client.get(self.step_url("quality")), "产前样 · 已核对通过")

    def test_swatch_is_bound_to_current_design_and_export_only(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import load_workbook
        from PIL import Image
        self.pricing_case()
        url = self.step_url("review")
        design = self.order.steps.get(kind="design")
        field = f"swatch_{design.pk}"
        self.assertContains(self.client.get(url), field)
        args = dict(action="instruction_book", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        img = BytesIO()
        Image.new("RGB", (310, 420), "red").save(img, "PNG")
        def file():
            return SimpleUploadedFile("red.png", img.getvalue())
        def send(key, value):
            return self.client.post(url, {**args, key:value})
        self.assertContains(send("swatch_0", file()), "无法一一对应")
        self.assertContains(send(field, [file(), file()]), "无法一一对应")
        self.assertContains(send(field, SimpleUploadedFile("red.png", b"bad")), "无法读取")
        book = load_workbook(BytesIO(send(field, file()).content))
        self.assertEqual(len(book.active._images), 1)
        anchor = book.active._images[0].anchor
        self.assertEqual((anchor._from.col, anchor._from.row), (8, 12))
        self.assertLessEqual(anchor.ext.height, 60*9525)
        plain = load_workbook(BytesIO(self.client.post(url, args).content))
        self.assertEqual(plain.active._images, [])
        self.assertEqual(plain.active["I13"].value, "核对原样")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, args["revision"])

    def test_material_request_lists_commitments_and_marks_unknowns(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.prepare_reports(issued=40)
        url = self.step_url("material")
        args = dict(action="bill_book", raw_extra=0, tubes=0, discs=0, per_bag=0, roll_labels=0, box_labels=0,
                    rolls="on", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        doc = self.client.post(url, args)
        self.assertIn("material-request", doc["Content-Disposition"])
        book = load_workbook(BytesIO(doc.content))
        self.assertEqual(book.active.max_row, 3)
        self.assertEqual((book.active["F2"].value, book.active["E3"].value), ("待核对", "待核对"))
        self.assertEqual(book.active["F3"].value, 2)
        self.assertEqual([book["本单已登记备料"][c].value for c in ("D2","F2","G2")], ["P", 100, 60])
        self.assertEqual(self.client.post(self.step_url("stock"), args).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, args["revision"])

    def test_machine_outage_only_flags_open_work_in_same_owner_station(self):
        from ..models import MachineOutage, WorkshopMachine
        plan, = self.prepare_reports()
        def machine(owner, code, station="机", stopped=True):
            row = WorkshopMachine.objects.create(owner=owner, code=code, name="卷带机", keeper="甲",
                interval=30, station=station, next_service=day())
            if stopped:
                MachineOutage.objects.create(machine=row, code=code, station=station,
                                             started=timezone.now()-timedelta(hours=1), reason="卡料")
            return row
        machine(self.registrar, "OTHER-OWNER")
        from ..trade_risks import board as risk_board
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=day(10), terms="模拟")
        def risks():
            row, = risk_board(self.owner, day(), {})["page"]
            return [e["message"] for e in row["events"] if e["level"] == 0]
        different = machine(self.owner, "DIFFERENT", "机二")
        self.assertEqual(risks(), [])
        recovered = machine(self.owner, "RESUMED")
        self.assertIn("RESUMED 停机中", " ".join(risks()))
        recovered.outages.update(resumed=timezone.now())
        self.assertEqual(risks(), [])
        target = self.ops + "?report=equipment&machine="
        report = self.ops + "?report=readiness"
        self.assertNotContains(self.client.get(report), "停机中")
        self.assertNotContains(self.client.get(target + str(different.pk)), "Reports")
        broken = machine(self.owner, "STOP-1")
        alternative = machine(self.owner, "READY-1", stopped=False)
        url = target + str(broken.pk)
        revision = self.order.revision
        page = self.client.get(url)
        self.assertContains(page, "Reports")
        self.assertContains(page, "还需 100 件")
        self.assertContains(page, alternative.code)
        self.assertNotContains(page, "OTHER-OWNER")
        self.assertNotContains(page, "DIFFERENT")
        with self.assertNumQueries(3):
            self.assertIn("STOP-1 停机中", " ".join(risks()))
        incident = broken.outages.get()
        draft_link = url + f"&draft={incident.pk}.{plan.pk}"
        self.assertContains(page, "生成紧急外发预案")
        trial = self.client.get(draft_link)
        self.assertContains(trial, "暂按 100 件询价")
        self.assertNotIn(self.order.customer, trial.context["inquiry"])
        self.assertNotIn(self.order.number, trial.context["inquiry"])
        self.assertContains(self.client.get(draft_link + "&quantity=30"), "暂按 30 件询价")
        self.assertContains(self.client.get(draft_link + "&quantity=101"), "询价数量超过当前剩余件数")
        self.assertEqual(self.client.get(draft_link + "&quantity=0").status_code, 400)
        self.assertContains(self.client.get(url + f"&draft={different.outages.get().pk}.{plan.pk}"), "预案已失效")
        self.assertEqual(self.client.post(draft_link, {"csrfmiddlewaretoken": self.csrf}).status_code, 400)
        board = self.client.get(report)
        self.assertContains(board, "STOP-1 停机中")
        self.assertEqual(board.context["urgent_count"], 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.step("report", plan=plan.pk, used=100, good=100, day=day(), operator="甲", hours=3, bad=0, waste=0)
        self.assertNotContains(self.client.get(report), "STOP-1 停机中")
        self.assertEqual(risks(), [])
        self.assertNotContains(self.client.get(url), "Reports")
        self.assertContains(self.client.get(draft_link), "预案已失效")
        self.assertNotContains(self.client.get(draft_link), "暂按 100 件询价")

    def test_readiness_priorities_show_blocker_without_rescheduling(self):
        from ..trade_readiness import production_queue
        url = self.ops + "?report=readiness"
        self.assertContains(self.client.get(url), "暂无需要跟进的生产单")
        self.assertEqual(self.client.post(url, {"csrfmiddlewaretoken":self.csrf}).status_code, 403)
        self.assertEqual(self.client.get(self.shipping + "?report=readiness").status_code, 403)
        self.prepare_reports()
        self.step("contract", contract="C", amount=100, deposit=0, balance_date=day(10), terms="模拟")
        first = self.order
        self.pricing_case()
        self.step("design", item="B", name="蓝丝带", request="模拟", spec="卷带", color="蓝", qty=30, per_box=5, sample="样")
        self.step("contract", contract="C2", amount=100, deposit=0, balance_date=day(10), terms="模拟")
        for code in "AB":
            self.step("material", item=code, material=code, category="标准件", spare=0, vendor="模拟工厂", name="色带",
                      purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        stock = dict(movement="到货验收", day=day(), bad=0, location="仓", note="模拟")
        self.step("stock", material="A", amount=100, **stock)
        self.step("stock", material="B", amount=20, **stock)
        old = self.order.revision
        with self.assertNumQueries(2):
            result = production_queue(self.owner, day())
        self.assertEqual(result["urgent"], 1)
        self.assertEqual([r["pk"] for r in result["rows"]], [self.order.pk, first.pk])
        response = self.client.get(url)
        self.assertContains(response, "部分齐套，整单仍缺料")
        self.assertContains(response, "缺 10 码")
        self.assertContains(response, "已齐 1/2 款")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, old)
        self.step("stock", material="B", amount=10, **stock)
        self.assertContains(self.client.get(url), "已齐套，待排工序")
        self.assertEqual(production_queue(self.registrar, day())["rows"], [])
        TradeStep.objects.create(order=self.order, kind="ship", actor=self.owner, details={"stage":"已出运"})
        self.assertEqual([r["pk"] for r in production_queue(self.owner, day())["rows"]], [first.pk])

    def test_compare_report_usage_with_quote_uses_same_denominator_and_pre_work_version(self):
        cost = dict(self.pricing_case(), loss=3, usage=1, source="供应商实报")
        offer = self.step("offer", item="A", vendor="工厂", position="备选", reference="模拟", price=1, unit="码",
                          tax="含税含运", moq=10, need=103, lead=2, quality="稳定", priority="价格")
        estimate = self.step("cost", offer=offer.pk, **cost)
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="工厂", name="织带",
                  purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码", usage=1, unit_price=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=day(), amount=105, bad=0, location="仓", note="模拟")
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=day(),
                         machines=1, workers=1, rate=100, sequence=1)
        fields = dict(plan=plan.pk, day=day(), operator="班", hours=4, good=50, bad=0)
        self.step("report", used="51.5", waste="1.5", **fields)
        self.assertContains(self.client.get(self.step_url("report")), "未超出预留用量")
        self.step("report", used="53.5", waste="3.5", **fields)
        self.step("cost", offer=offer.pk, **cost)
        page = self.client.get(self.step_url("report"))
        self.assertContains(page, f"对照测算 #{estimate.pk}。")
        self.assertContains(page, "报价另留 3 码")
        self.assertContains(page, "比预留后用量多 2 码")
        self.assertContains(page, "4.8%")
        self.assertContains(page, "本款报废占投入 4.8%（未分批）")
        self.assertContains(page, "分批核对")
        self.assertNotContains(page, "本款报废占投入 5.0%")

    def test_revoke_one_task_with_other_duties_preserves_only_allowed_work(self):
        from django.contrib.auth import get_user_model
        self.prepare_reports()
        worker = get_user_model().objects.create_user(username="partial-handoff")
        self.step("assign", member=worker.username, duty="report", method="分配")
        self.step("assign", member=worker.username, duty="stock", method="分配")
        staff = fixtures.EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(worker)
        tasks = reverse("enterprise-trade-tasks")
        link = tasks + f"?order={self.order.pk}&tab="
        old = staff.get(link + "report")
        self.assertContains(old, "live-permissions.js")
        revision = old.context["enterprise_policy_revision"]
        self.step("assign", member=worker.username, duty="report", method="撤回")
        stock = staff.get(link + "stock")
        self.assertEqual(stock.status_code, 200)
        self.assertNotEqual(revision, stock.context["enterprise_policy_revision"])
        before = self.order.steps.count()
        for suffix in ("report", "report&floor=1", "report&inspection=1", "report&idle=1"):
            url = link + suffix
            self.assertContains(staff.get(url), "查看我的待办", status_code=403)
            denied = staff.post(url, dict(csrfmiddlewaretoken=staff.cookies["csrftoken"].value,
                                          revision=self.order.revision, good=12))
            self.assertContains(denied, "本次没有提交任何内容", status_code=403)
            self.assertNotIn(self.order.number, denied.content.decode())
        self.assertEqual(before, self.order.steps.count())
        second = TradeOrder.objects.create(owner=self.owner, number="另一张", customer="内部",
                                           currency="CNY", due=day(3))
        second.assignments.create(member=worker, duty="report")
        self.step("assign", member=worker.username, duty="stock", method="撤回")
        self.assertContains(staff.get(link + "stock"), "查看我的待办", status_code=404)
        self.assertContains(staff.get(tasks), "另一张")
        second.assignments.all().delete()
        self.assertContains(staff.get(tasks), "返回工作总览", status_code=403)

    def test_staff_list_fetches_only_own_assignments_without_loading_steps(self):
        from django.contrib.auth import get_user_model
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from enterprise_portal.models import TradeAssignment
        worker = get_user_model().objects.create_user(username="my-duties-only")
        other = get_user_model().objects.create_user(username="other-duties")
        client = fixtures.EmailVerifiedClient()
        client.force_login(worker)
        url = reverse("enterprise-trade-tasks")
        for idx in range(20):
            order = TradeOrder.objects.create(owner=self.owner, number=f"任务单{idx}", customer="内部客户",
                                               currency="CNY", due=day(4))
            TradeAssignment.objects.create(order=order, member=worker, duty="report")
            TradeAssignment.objects.create(order=order, member=other, duty="payment")
            if idx == 0:
                client.get(url)
                with CaptureQueriesContext(connection) as single:
                    client.get(url)
        with CaptureQueriesContext(connection) as batch:
            page = client.get(url)
        self.assertEqual(len(single), len(batch))
        self.assertFalse(any("enterprise_portal_tradestep" in q["sql"] for q in batch))
        self.assertContains(page, "生产日报", count=20)
        self.assertNotContains(page, "财务对账")
        self.assertNotContains(page, "内部客户")
        TradeAssignment.objects.filter(member=worker).delete()
        self.assertEqual(client.get(url).status_code, 403)

    def test_today_card_respects_previous_stage_and_only_shows_shared_sample(self):
        from django.contrib.auth import get_user_model
        first, last = self.prepare_reports(issued=60, two_stages=True)
        worker = get_user_model().objects.create_user(username="report-only")
        self.step("assign", member=worker.username, duty="report", method="分配")
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(worker)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        response = staff.get(url)
        self.assertContains(response, "等待上道工序")
        self.assertContains(response, "样品柜 2")
        self.assertNotContains(response, "模拟工厂")
        self.assertNotContains(response, "参考总价")
        self.assertEqual(response.context["plans"][str(first.pk)].next_count, 60)
        self.step("report", plan=first.pk, day=day(), operator="班", hours=2, good=40, bad=0, waste=0, used=40)
        current = staff.get(url).context["plans"]
        self.assertNotContains(staff.get(url), "实际耗料与报价预留")
        self.assertContains(self.client.get(self.step_url("report")), "未拆分用料，不合并比较")
        front, back = current[str(first.pk)], current[str(last.pk)]
        self.assertEqual((front.done_today, front.next_count, back.next_count), (40, 20, 40))
        self.assertEqual(front.handoff["process"], "贴标")
        self.assertIsNone(back.handoff)
        self.step("assign", member=worker.username, duty="report", method="撤回")
        self.assertEqual(staff.get(url).status_code, 403)

    def test_report_short_issue_needs_explicit_reason_and_records_it(self):
        plan, = self.prepare_reports(issued=1)
        url = self.step_url("report")
        self.assertNotContains(self.client.get(url), 'name="usage_reason"')
        fields = dict(plan=plan.pk, day=day(), operator="班", hours=8, good=100, bad=0, waste=0, used=1, note="正常")
        response = self.client.post(url, dict(fields, revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertContains(response, "已有领料不足")
        self.assertContains(response, 'name="usage_reason"')
        self.assertEqual(response.context["form"]["good"].value(), "100")
        self.step("report", "确有差异请填写原因", usage_reason="   ", **fields)
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        self.step("report", usage_reason="另用上批余料", **fields)
        history = self.client.get(url)
        self.assertContains(history, "耗料差异已说明")
        self.assertContains(history, "另用上批余料")
        self.assertEqual(state(self.order)["plans"][str(plan.pk)].done, 100)

    def test_cross_order_remnants_move_once_without_crediting_supplier(self):
        from unittest.mock import patch
        from ..trade_remnants import available_lots
        plan, = self.prepare_reports()
        self.step("stock", material="M", day=day(), bad=0, location="仓", note="模拟", amount=12, movement="到货验收")
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=2, good=100, bad=0, used=100, waste=0)
        lot = self.step("stock", action="remnant", material="M", day=day(), remaining=10, tag="Lot1", bin_name="A3",
                        roll_count=4, single_length="2.5", evidence="实点")
        origin = self.order
        self.pricing_case()
        for i, (unit, name) in enumerate((("码","M"),("米","M"),("码","N")), 1):
            self.step("material", item="A", material=str(i), category="标准件", spare=0, vendor="工厂", name=name,
                      purchase="P", tax="含税", arrival=day(), sequence=i, checks="对样", unit=unit,
                      usage="0.075", unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="通过")
        self.assertFalse(available_lots(self.registrar, self.order))
        self.assertFalse(available_lots(self.owner, origin))
        info = dict(action="reuse", material="1", source_lot=lot.pk, amount=5, checked="on", location="仓2", evidence="核对实物")
        self.step("stock", "单位不同", **dict(info, material="2"))
        self.step("stock", "规格或颜色不一致", **dict(info, material="3"))
        self.step("stock", "整卷转出", **dict(info, amount=4))
        self.step("stock", "超过本单当前缺口", **dict(info, amount=10))
        create = TradeStep.objects.create
        def fail_second(**values):
            if values["kind"] == "stock":
                raise RuntimeError("模拟转入中断")
            return create(**values)
        with patch.object(TradeStep.objects, "create", side_effect=fail_second):
            with self.assertRaisesMessage(RuntimeError, "模拟转入中断"):
                self.step("stock", **info)
        self.assertEqual(state(origin)["materials"]["M"].reserved, 10)
        self.assertFalse(self.order.steps.filter(kind="stock").exists())
        self.step("stock", expect_success="余料已转入", **info)
        self.step("stock", "余料有变", **info)
        before = state(origin)["materials"]["M"]
        after = state(self.order)["materials"]["1"]
        self.assertEqual((before.available, before.reserved, before.free), (7, 5, 2))
        self.assertEqual((after.received, after.carried, after.available, after.shortage), (0, 5, 5, Decimal("2.5")))
        newer = available_lots(self.owner, self.order)[0][0]
        self.step("stock", **dict(info, source_lot=newer, amount="2.5"))
        self.assertEqual(state(self.order)["materials"]["1"].shortage, 0)
        self.assertEqual(state(origin)["materials"]["M"].free, 2)

    def test_remnant_recounts_do_not_increase_stock_or_leave_it_available_twice(self):
        plan, = self.prepare_reports()
        supply = dict(material="M", day=day(), bad=0, location="仓", note="模拟", amount=12)
        self.step("stock", movement="到货验收", **supply)
        info = dict(action="remnant", material="M", day=day(), remaining=10, tag="Lot1", bin_name="A3",
                    roll_count=4, single_length="2.5", evidence="实点")
        self.step("stock", "完成本款全部工序", **info)
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=2, good=100, bad=0, used=100, waste=0)
        self.step("stock", "最后一份生产日报", **dict(info, day=day(-1)))
        self.step("stock", "与实点数量不符", **dict(info, roll_count=3))
        lot = self.step("stock", expect_success="已记录余料盘点", **info)
        self.step("stock", "重新盘点", **dict(info, tag="lot1"))
        self.step("stock", "最多可登记 2", **dict(info, tag="Lot2"))
        self.step("stock", "超过可用数量 2", movement="生产领料", **supply)
        self.assertContains(self.client.get(self.step_url("stock")+f"&lot_edit={lot.pk}"), "正在更正已有记录")
        changed = self.step("stock", **dict(info, remaining=5, roll_count=2, recount=lot.pk))
        material = state(self.order)["materials"]["M"]
        self.assertEqual((material.available, material.reserved, material.free), (12, 5, 7))
        self.step("stock", **dict(info, remaining=0, roll_count="", single_length="", recount=changed.pk))
        self.assertEqual(state(self.order)["materials"]["M"].free, 12)

    def test_returns_cannot_reuse_reported_consumption(self):
        plan, = self.prepare_reports()
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=2, good=60, bad=0, used=65, waste=5)
        fields = dict(material="M", movement="余料退库", day=day(), bad=0, location="余料架", note="实点")
        self.step("stock", "最多可退 35", **fields, amount=36, return_basis="不能把已用的退回")
        self.step("stock", **fields, amount=35)
        self.step("stock", "最多可退 0", **fields, amount=1)
        self.assertEqual(state(self.order)["materials"]["M"].available, 35)

    def test_mixed_returns_check_one_stage_once_in_material_units(self):
        first, second = self.prepare_reports(two_stages=True, mixed=True)
        for plan in (first, second):
            self.step("report", plan=plan.pk, day=day(), operator="班", hours=2, good=60, bad=0, used=80, waste=0)
        fields = dict(material="N", movement="余料退库", day=day(), bad=0, location="余料架", note="实点")
        self.step("stock", "对应定额 120", **fields, amount=81)
        self.step("stock", **fields, amount=80)
        row = self.step("stock", **fields, amount=1, return_basis="实点节省一克")
        self.assertIn("低于定额 1 克", row.details["result"])

    def test_report_checks_net_current_usage_and_cumulative_issue_on_correction(self):
        plan, = self.prepare_reports()
        fields = dict(plan=plan.pk, day=day(), operator="班", hours=4, bad=0, waste=0)
        self.step("report", good=60, used=60, **fields)
        self.step("report", "低于合格品标准用量", good=40, used=40, **dict(fields, waste=1))
        self.step("report", "累计投入超过实际领料", good=40, used=41, **fields)
        self.step("report", "超过该工序剩余数量", good=41, used=41, usage_reason="有说明", **fields)
        saved = self.step("report", good=40, used=40, usage_reason="更正前的说明", **fields)
        self.assertNotIn("usage_reason", saved.details)
        self.assertEqual(state(self.order)["plans"][str(plan.pk)].done, 100)

    def test_report_respects_cumulative_good_across_partial_batches(self):
        first, last = self.prepare_reports(issued=60, two_stages=True)
        fields = dict(day=day(), operator="班", hours=3, bad=0, waste=0)
        self.step("report", plan=first.pk, good=60, used=60, **fields)
        self.step("report", plan=last.pk, good=60, used=0, **fields)
        self.step("report", "已有领料不足", plan=first.pk, good=40, used=40, **fields)
        self.step("stock", material="M", movement="生产领料", day=day(), amount=40, bad=0, location="仓", note="补领")
        self.step("report", plan=first.pk, good=40, used=40, **fields)
        self.step("report", plan=last.pk, good=40, used=0, **fields)
        self.assertTrue(all(r.left == 0 for r in state(self.order)["plans"].values()))

    def test_report_does_not_add_different_units_or_double_count_stages(self):
        first, last = self.prepare_reports(two_stages=True, mixed=True)
        fields = dict(day=day(), operator="班", hours=4, good=100, bad=0, waste=0)
        self.step("report", "超过前一道工序", plan=last.pk, used=0, usage_reason="不能绕过", **fields)
        self.step("report", plan=first.pk, used=100, **fields)
        self.step("report", plan=last.pk, used=0, **fields)
        self.assertTrue(all(r.done == 100 for r in state(self.order)["plans"].values()))

    def test_buyer_marks_show_only_private_candidates_without_assignment(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import Workbook
        from enterprise_portal.models import BuyerRoute
        from django.contrib.auth import get_user_model
        self.order=TradeOrder.objects.create(owner=self.owner,number="Mark-QA",customer="不变",currency="CNY",due=day(2))
        other=get_user_model().objects.create_user("buyer-mark-private")
        buyer=Customer.objects.create(display_name="候选终端")
        for i,(user,mark) in enumerate(((self.owner,"AB"),(self.owner,"V1001"),(self.owner,"v1001"),
                                       (other,"AB"),(self.owner,"V100"),(self.owner,"V2002"))):
            purchaser=Customer.objects.create(display_name=f"中间商-{i}")
            BuyerRoute.objects.create(owner=user,purchaser=purchaser,buyer=buyer,evidence="模拟",mark=mark)
        book=Workbook()
        sheet=book.active
        sheet["B12"], sheet["D12"], sheet["M12"]="产品编号","Customer Part","装箱率"
        for n in (13,14):
            sheet[f"B{n}"],sheet[f"D{n}"],sheet[f"L{n}"],sheet[f"M{n}"]=str(n),f"ABXY{n}",100,50
        sheet["B17"],sheet["B18"]="正唛：长边","Supplier code: V1001"
        sheet["B20"],sheet["B21"]="备注：","SUPPLIER CODE: V2002"
        data=BytesIO()
        book.save(data)
        book.close()
        response=self.client.post(self.step_url("design"),dict(action="preview",csrfmiddlewaretoken=self.csrf,
            sheet=SimpleUploadedFile("sample.xlsx", data.getvalue())))
        self.assertContains(response,"核对买家线索")
        for i in range(3):
            self.assertContains(response,f"中间商-{i} → 候选终端")
        for i in range(3,6):
            self.assertNotContains(response,f"中间商-{i}")
        self.order.refresh_from_db()
        self.assertEqual(self.order.customer,"不变")
        self.assertEqual(BuyerRoute.objects.count(),6)
        self.assertFalse(self.order.steps.exists())

    def test_contract_preview_then_supply_missing_price_before_save(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import Workbook

        self.order = TradeOrder.objects.create(owner=self.owner, number="Preview-price", customer="模拟",
                                               currency="CNY", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        book = Workbook()
        sheet = book.active
        sheet["A12"], sheet["B12"], sheet["D12"] = "序号", "参考图片", "定单数（码）"
        sheet.append([1, None, "25mm", 100, None])
        sheet.append([None, None, None, 100, "合计"])
        data = BytesIO()
        book.save(data)
        book.close()
        url = self.step_url("material")
        preview = self.client.post(url, dict(action="preview", csrfmiddlewaretoken=self.csrf,
                                           sheet=SimpleUploadedFile("sample.xlsx", data.getvalue())))
        self.assertContains(preview, "带入第 13 行")
        self.assertNotContains(preview, "带入第 14 行")
        initial = preview.context["preview"][0]["values"]
        prefilled = self.client.post(url, dict(initial, action="prefill", csrfmiddlewaretoken=self.csrf))
        self.assertContains(prefilled, "补填采购单价")
        self.assertFalse(prefilled.context["form"]["unit_price"].value())
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        fields = dict(initial, item="A", material="M", category="标准件", spare=0, vendor="模拟供应商",
                      purchase="P", tax="含税", arrival=day(), sequence=1, checks="样板", usage=1)
        failed = self.client.post(url, dict(fields, revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertIn("unit_price", failed.context["form"].errors)
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        saved = self.step("material", unit_price="1.25", **fields)
        self.assertEqual(Decimal(saved.details["unit_price"]), Decimal("1.25"))
        self.assertEqual(saved.details["name"], "25mm")

    def test_material_pricing_keeps_free_units_in_receiving_and_out_of_price(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Spare", customer="模拟",
                                               currency="CNY", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        fields = dict(item="A", material="M", category="标准件", spare=3, vendor="工厂", name="织带",
                      purchase="P", tax="含税", arrival=day(), sequence=1, checks="对样", unit="码",
                      usage=1, unit_price=2)
        self.step("material", "选择备品计费", **fields)
        paid = self.step("material", spare_pricing="paid", **fields)
        self.assertEqual(Decimal(paid.details["reference_total"]), 206)
        # Older records predate the explicit pricing choice.
        older = {k: v for k, v in paid.details.items()
                 if k not in {"spare_pricing", "reference_total", "billable"}}
        older["result"] = "旧版参考总价 206 元"
        legacy = TradeStep.objects.create(order=self.order, actor=self.owner, kind="material", details=older)
        self.assertEqual(state(self.order)["materials"]["M"].billable, 103)
        self.assertEqual(TradeStep.objects.get(pk=legacy.pk).details, older)
        free = self.step("material", spare_pricing="free", **fields)
        self.assertEqual(Decimal(free.details["reference_total"]), 200)
        self.assertEqual(Decimal(free.details["billable"]), 100)
        self.assertContains(self.client.get(self.step_url("material")), "应到 103 码，计费 100 码，参考总价 200 元")
        self.step("review", decision="核对通过", sample="样", note="对样无误")
        self.step("stock", material="M", movement="到货验收", day=day(), amount=100, bad=0, location="仓", note="首批")
        material = state(self.order)["materials"]["M"]
        self.assertEqual((material.required, material.billable, material.shortage), (103, 100, 3))
        self.assertContains(self.client.get(self.step_url("material")), "免费备品还差 3 码")
        self.assertContains(self.client.get(self.step_url("stock")), "建议补发 3 码")
        self.step("stock", material="M", movement="到货验收", day=day(), amount=3, bad=0, location="仓", note="备品")
        self.assertEqual(state(self.order)["materials"]["M"].shortage, 0)
        self.assertNotContains(self.client.get(self.step_url("material")), "建议补发")

    def test_vendor_replenishment_excludes_free_goods_and_internal_transfers(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Short", customer="模拟",
                                               currency="CNY", due=day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        for code, pricing in (("M", "free"), ("N", "paid")):
            self.step("material", item="A", material=code, category="标准件", spare=3, spare_pricing=pricing,
                      vendor="工厂", name="织带", purchase="P", tax="含税", arrival=day(), sequence=1,
                      checks="对样", unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="对样无误")
        for code in ("M", "N"):
            self.step("stock", material=code, movement="到货验收", day=day(), amount=100, bad=2,
                      location="仓", note="首批")
        page = self.client.get(self.step_url("material"))
        self.assertContains(page, "建议补发 5 码", count=2)
        self.assertContains(page, "计费部分还差 2 码，免费备品还差 3 码")
        self.assertContains(page, "计费部分还差 5 码")
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="stock",
                                 details=dict(material="M", movement="余料转入", day=str(day()), amount="5", bad="0"))
        m = state(self.order)["materials"]["M"]
        self.assertEqual(m.shortage, 0)
        self.assertEqual(m.replenish["total"], "5")
        self.assertFalse(self.order.steps.filter(kind__in=("payment", "settle", "claim")).exists())

    def test_invalid_sheet_only_flags_preview_and_keeps_picker_open(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="Preview", customer="模拟", currency="CNY", due=day(10))
        response = self.client.post(self.step_url("design"), {"action": "preview", "csrfmiddlewaretoken": self.csrf})
        self.assertContains(response, "请选择不超过 6 MB")
        self.assertContains(response, "<details open><summary>从表格带入")
        self.assertFalse(response.context["form"].is_bound)
        self.assertFalse(self.order.steps.exists())

    def test_order_reply_selector_matches_seed_guard_without_blocking_foreign_sourcing(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="A", customer="模拟", currency="CNY", due=day(10))
        valid = self.add_reply(self.client, self.csrf, self.sourcing, supplier="模拟人民币厂")
        usd = self.add_reply(self.client, self.csrf, self.sourcing, currency="USD", supplier="模拟美元厂")
        # Model an older record whose unit the current sourcing form does not offer.
        other = type(valid).objects.create(
            owner=self.owner, sourcing=self.sourcing, request_key="a" * 32, payload_digest="b" * 64,
            terms=dict(valid.terms, supplier="模拟箱装厂", unit="box"),
        )
        url = self.step_url("offer")
        page = self.client.get(url)
        self.assertContains(page, f"&reply={valid.pk}")
        self.assertContains(page, "模拟美元厂 · 不可选 · 此回复不是人民币报价")
        self.assertContains(page, "模拟箱装厂 · 不可选 · 本单只支持米、码或件")
        for reply in (usd, other):
            self.assertNotContains(page, f"&reply={reply.pk}")
            old = self.client.get(url + f"&reply={reply.pk}")
            self.assertContains(old, "只可带入有效的人民币报价")
            self.assertFalse(old.context.get("seeded"))
        self.assertTrue(self.client.get(url + f"&reply={valid.pk}").context["seeded"])
        self.assertContains(self.client.get(self.url), f'option value="{usd.pk}"')
        self.assertFalse(self.order.steps.exists())

    def test_unusable_replies_kept_but_blocked_at_quote_and_order(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="A", customer="模拟", currency="CNY", due=day(10))
        for fields, reason in [
            (dict(source="试样未通过，不保证本次颜色"), "样品未通过"),
            (dict(lead_time="45 天，赶不上本单船期"), "无法按期交货"),
            (dict(sample_status="failed"), "样品未通过"),
            (dict(delivery_status="impossible"), "无法按期交货"),
        ]:
            reply, response = self.quote(**fields)
            self.assertContains(response, reason, status_code=400)
            self.assertNotContains(self.client.get(self.url), f'option value="{reply.pk}"')
            self.assertContains(self.client.get(self.step_url("offer")+f"&reply={reply.pk}"), "只可带入有效的人民币报价")
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100, per_box=50, sample="样")
        for extra in (dict(lead=12), dict(lead=3, sample_status="failed")):
            row = self.step("offer", item="A", vendor="模拟", position="备选", reference="合成", unit="码",
                            price=2, tax="含税含运", moq=100, need=100, quality="未验证", priority="品质", **extra)
            self.assertIn("仅留档", row.details["result"])
            self.assertNotContains(self.client.get(self.step_url("cost")), f'option value="{row.pk}"')
            self.step("cost", "有效", item="A", offer=str(row.pk))
        self.assertFalse(TradeStep.objects.filter(kind="cost").exists())

    def test_bad_quote_link_cannot_seed_terms_or_block_existing_production(self):
        from django.contrib.auth import get_user_model
        reply, response = self.quote(sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        link = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        payload = dict(number="H1", due=day(14), confirm_quote="on", csrfmiddlewaretoken=self.csrf)
        for param in ("tier=1", "version=1", f"quote={draft.pk}"):
            with self.subTest(param=param):
                rejected = self.client.post(link+"&"+param, payload)
                self.assertContains(rejected, "没有新建单据", status_code=404)
                self.assertIn("no-store", rejected["Cache-Control"])
                self.assertContains(rejected, reverse("enterprise-owner-quote-drafts"), status_code=404)
                self.assertFalse(TradeOrder.objects.exists())
        from unittest.mock import patch
        from django.http import Http404
        from enterprise_portal import trade_quote
        read = trade_quote.selection
        def stale(request, *, lock=False):
            if lock:
                raise Http404
            return read(request)
        with patch.object(trade_quote, "selection", stale):
            self.assertContains(self.client.post(link, payload), "返回个人报价草稿", status_code=404)
        self.assertFalse(TradeOrder.objects.exists())
        self.assertEqual(self.client.post(link, payload).status_code, 302)
        self.order = TradeOrder.objects.get()
        other = get_user_model().objects.create_user(username="factory-handoff")
        self.step("assign", member=other.username, duty="report", method="分配")
        staff = fixtures.EmailVerifiedClient()
        staff.force_login(other)
        task = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        def check_factory():
            view = staff.get(task)
            self.assertContains(view, "生产日报")
            self.assertNotContains(view, reply.terms["reference"])
            self.assertNotContains(view, "本单报价依据")
            self.assertNotContains(view, "原报价无法核对")
            self.assertEqual(staff.get(task.replace("report", "contract")).status_code, 403)
        check_factory()
        self.assertContains(self.client.get(self.step_url("design")), "本单报价依据")
        for changes in ({"quote_tier": 500}, {"quote_tier": 1, "currency": "USD"}):
            TradeOrder.objects.filter(pk=self.order.pk).update(**changes)
            page = self.client.get(self.step_url("design"))
            self.assertContains(page, "原报价无法核对")
            self.assertNotContains(page, reply.terms["reference"])
            self.assertNotIn("name", page.context["form"].initial)
            check_factory()
        self.step("design", item="A", request="卷带", name="自填", spec="20mm", color="红",
                  qty=100, per_box=30, sample="样")
        self.assertContains(self.client.get(self.step_url("design")), "自填")

    def test_saved_limit_is_shown_once_and_not_after_a_duplicate_edit(self):
        self.pricing_case()
        url = self.step_url("pack")
        data = dict(action="carton_limit", evidence="客户限重修订", confirmed="on", carton_limit=15,
                    revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        result = self.client.post(url, data)
        self.assertEqual(result.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.carton_limit, 15)
        self.assertContains(self.client.get(result.url), "已保存限重", count=1)
        duplicate = self.client.post(result.url, dict(data, revision=self.order.revision))
        self.assertContains(duplicate, "本单已使用这个限重")
        self.assertNotContains(duplicate, "已保存限重")
        self.assertNotContains(self.client.get(result.url), "已保存限重")
        self.assertNotContains(self.client.get(url + "&limit_saved=1"), "已保存限重")
        self.assertEqual(self.order.steps.filter(kind="carton_limit").count(), 1)

    def test_quote_to_collection(self):
        reply, response = self.quote(sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        self.assertContains(self.client.get(response.url), f"quote={draft.pk}&amp;version=1&amp;tier=1")
        link = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertEqual(self.client.get(link+"0").status_code, 404)
        self.assertEqual(self.client.get(link.replace("version=1", "version=2")).status_code, 404)
        other, _ = self.verified_client(self.other_owner)
        denied = other.get(link)
        self.assertContains(denied, "返回工作总览", status_code=404)
        self.assertNotContains(denied, reply.terms["reference"], status_code=404)
        self.assertContains(self.client.get(link), reply.terms["reference"])
        payload = dict(number="Q1", due=day(14), customer="伪造", currency="USD",
                       carton_limit="16", csrfmiddlewaretoken=self.csrf)
        self.assertContains(self.client.post(link, payload), "这个字段是必填项")
        payload.update(confirm_quote="on")
        self.assertContains(self.client.post(link, dict(payload, due=day(3))), "交货天数超过")
        self.assertFalse(TradeOrder.objects.exists())
        self.assertEqual(self.client.post(link, payload).status_code, 302)
        self.order = TradeOrder.objects.get()
        self.assertEqual(self.order.quote_revision.draft_id, draft.pk)
        self.assertEqual(self.order.customer, self.sourcing.requirements["customer_label"])
        self.assertEqual(self.order.currency, "CNY")
        self.assertEqual(self.order.carton_limit, 16)

        def seed(tab):
            return self.client.get(self.step_url(tab)).context["form"].initial.copy()

        design = seed("design")
        self.assertNotIn("qty", design)
        self.assertEqual(design["name"], self.sourcing.requirements["item_label"])
        design.update(code="4006381333931", carton_code="5901234123457", customer_part="=1+2")
        self.step("design", item="A", request="卷带", color="红", qty=100, per_box=30, sample="样", **design)
        contract = seed("contract")
        self.assertIn(str(draft.pk), contract["quote"])
        self.assertEqual(Decimal(contract["amount"]), Decimal("294.4368"))
        self.step("contract", contract="C", deposit=0, balance_date=day(15), terms="收齐放单", **contract)
        material = seed("material")
        self.assertEqual((material["usage"], material["unit"], material["vendor"]), ("1", "码", reply.terms["supplier"]))
        self.step("material", material="M", category="标准件", spare=0, purchase="PO", arrival=day(),
                  sequence=1, checks="样板", **material)
        self.step("review", decision="核对通过", sample="样板", note="已核对")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=day(), amount=100, bad=0, location="仓", note="模拟")
        plan = self.step("plan", process="卷带", station="机", operator="班", start=day(),
                         machines=1, workers=1, rate=100, sequence=1, **seed("plan"))
        self.step("report", plan=plan.pk, day=day(), operator="班", hours=8, good=100, bad=0, waste=0, used=100)
        good = dict(item="A", day=day(), checked=10, defects=0, decision="通过", note="模拟")
        self.step("quality", "请扫描或填写本款单件条码", **good)
        good.update(scan_code="4006381333931", scan_carton_code="5901234123457", measured_gross="16")
        self.step("quality", "没有待返工记录", **dict(good, decision="复检通过"))
        self.step("quality", "不能早于最后报工", **dict(good, day=day(-1)))
        self.step("quality", **good)
        first_failure = self.step("quality", **dict(good, defects=3, decision="待返工"))
        self.step("quality", "需选择复检通过", **good)
        self.step("quality", **dict(good, defects=1, decision="待返工"))
        self.step("quality", "至少复检 3 件", **dict(good, checked=1, decision="复检通过"))
        reviewed = self.step("quality", **dict(good, checked=3, decision="复检通过"))
        self.assertEqual(reviewed.details["rework_from"], first_failure.pk)
        from enterprise_portal.trade_inspection import CHECKS
        checked = dict(good, **dict.fromkeys(CHECKS, "符合"), scan_code="4006 3813 33931",
                       scan_carton_code="5901234123457", measured_gross="16")
        self.step("quality", "请逐项选择", **dict(checked, tape_ok=""))
        self.step("quality", "请实际核对", **dict(checked, match_sample="不适用"))
        self.step("quality", "单件条码与款式记录不符", **dict(checked, scan_code="4006381333932"))
        self.step("quality", "实测毛重超过", **dict(checked, measured_gross="16.01"))
        self.step("quality", "登记待返工", **dict(checked, wire="不符合"))
        self.step("quality", **dict(checked, tape_ok="不符合", defects=1, decision="待返工"))
        self.step("quality", "继续逐项填写", **dict(good, decision="复检通过"))
        final_check = self.step("quality", **dict(checked, decision="复检通过"))
        self.assertEqual(final_check.details["scan_code"], "4006381333931")
        self.assertContains(self.client.get(self.step_url("quality")), "待核对项目 · 美纹胶纸牢固")
        pack = dict(item="A", first=1, length=40, width=30, height=20, net=14, gross=16,
                    tail_net=3, tail_gross=4, marks="唛头")
        for key in ("gross", "tail_gross"):
            self.step("pack", "毛重上限", **dict(pack, **{key:17}))
        self.step("pack", "取得客户二次确认", **pack)
        preview = self.client.post(self.step_url("pack"), dict(pack, action="preview_marks", marks="",
                                   revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertContains(preview, "QUANTITY: 30 EACH")
        self.assertContains(preview, "QTY: 10 EACH")
        self.assertContains(preview, "尾箱 4")
        self.assertContains(preview, "净重 3 kg · 毛重 4 kg")
        self.assertContains(preview, 'name="confirmed_marks"')
        self.assertFalse(self.order.steps.filter(kind="pack").exists())
        pack["confirmed_marks"] = "on"
        saved = self.step("pack", **pack)
        self.assertTrue(saved.details["confirmed_marks"])
        self.assertEqual([(m["first"], m["last"], m["each"]) for m in saved.details["mark_rows"]],
                         [(1,3,30), (4,4,10)])
        self.assertContains(self.client.get(self.step_url("pack")), "已登记客户二次确认")
        from io import BytesIO
        from openpyxl import load_workbook
        download = dict(action="packing_book", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        exported = self.client.post(self.step_url("pack"), download)
        self.assertIn("attachment", exported["Content-Disposition"])
        sheet = load_workbook(BytesIO(exported.content)).active
        self.assertEqual((sheet["A5"].value, sheet["B5"].value, sheet["I5"].value), (1, 3, 90))
        self.assertEqual((sheet["A6"].value, sheet["I6"].value, sheet["K6"].value), (4, 10, 4))
        self.assertEqual([sheet[k+"7"].value for k in "GIJKL"], [4, 100, 45, 52, 0.096])
        self.assertEqual((sheet["D5"].value, sheet["D5"].data_type), ("=1+2", "s"))
        self.assertEqual(sheet.page_setup.fitToWidth, 1)
        labels = sheet.parent["正侧唛核对稿"]
        self.assertEqual([br.id for br in labels.row_breaks.brk], [16])
        self.assertEqual(str(labels.page_setup.paperSize), str(labels.PAPERSIZE_A4))
        self.assertEqual((labels["B2"].value, labels["B7"].value), ("1–3", "30 EACH"))
        self.assertEqual((labels["B18"].value, labels["B23"].value), ("4", "10 EACH"))
        self.assertEqual((labels["B4"].value, labels["B4"].data_type), ("=1+2", "s"))
        self.assertEqual(labels["B29"].value, "3 kg  /  4 kg")
        booking = sheet.parent["订舱托书核对稿"]
        self.assertEqual([booking[f"B{i}"].value for i in (4, 18, 19, 20, 21)], ["待核对", 4, 100, 52, 0.096])
        from zipfile import ZipFile
        from PIL import Image
        codes = self.client.post(self.step_url("pack"), dict(download, action="barcode_zip"))
        with ZipFile(BytesIO(codes.content)) as bundle:
            self.assertEqual(bundle.namelist(), ["001-unit-4006381333931.png", "001-carton-5901234123457.png", "条码清单.txt"])
            image = Image.open(BytesIO(bundle.read(bundle.namelist()[0])))
            self.assertEqual(image.size, (1130, 810))
            self.assertEqual(image.crop((0, 0, 110, 692)).getextrema(), (255, 255))
            self.assertEqual(image.crop((1060, 0, 1130, 692)).getextrema(), (255, 255))
        self.assertEqual(self.client.post(self.step_url("report"), download).status_code, 403)
        self.assertNotIn("商业发票核对稿", sheet.parent.sheetnames)
        self.step("pack", action="booking_info", shipper="发货", consignee="收货", load_port="A", unload_port="B",
                  equipment="拼箱", terms="FOB A", payment_terms="到付 B", source="内部来源")
        pk = self.order.steps.get(kind="design").pk
        self.step("pack", action="invoice_info", invoice_no="001", issued=day(), buyer="买方", seller="卖方",
                  sale_terms="合同", sale_source="内部价格依据", extra=0, deduction=0, **{f"sale_{pk}":"2.944368"})
        download["revision"] = self.order.revision
        plain = self.client.post(self.step_url("pack"), download)
        self.assertNotIn("商业发票核对稿", load_workbook(BytesIO(plain.content)).sheetnames)
        priced = self.client.post(self.step_url("pack"), dict(download, action="invoice_book"))
        self.assertIn("priced-invoice-", priced["Content-Disposition"])
        ci = load_workbook(BytesIO(priced.content))["商业发票核对稿"]
        self.assertEqual([ci[c].value for c in ("E10", "F10", "G10", "G11")], [100, 2.944368, 294.4368, 294.4368])
        self.assertEqual(ci["B10"].data_type, "s")
        self.assertFalse(any("内部" in str(c.value) for r in ci.rows for c in r))
        declaration = ci.parent["报关资料核对表"]
        self.assertEqual([declaration[c].value for c in ("B5", "H5", "I5", "J5", "K5", "M6")],
                         ["待核对", 4, 100, 45, 52, 294.4368])
        ship = dict(day=day(), ref="BL", note="模拟")
        self.step("ship", stage="已订舱", **ship)
        limit = dict(action="carton_limit", evidence="客户限重修订", confirmed="on")
        self.step("pack", carton_limit=15, **limit)
        self.assertFalse(state(self.order)["ready"])
        self.assertContains(self.client.post(self.step_url("pack"), download), "刷新核对装箱")
        self.assertContains(self.client.post(self.step_url("pack"), dict(download, revision=self.order.revision)), "请先核清合同")
        self.assertContains(self.client.get(self.step_url("pack")), "客户限重修订")
        self.step("ship", "毛重上限", stage="已报关", **ship)
        self.step("pack", **dict(pack, gross=15))
        revised = state(self.order)
        self.assertFalse(revised["ready"])
        self.assertIn("抽检毛重超过现限重", revised["items"]["A"].pending)
        self.assertContains(self.client.post(self.step_url("pack"), dict(download, revision=self.order.revision)), "请先核清合同")
        self.step("ship", "请先完成合同", stage="已报关", **ship)
        self.step("quality", **dict(checked, measured_gross="15"))
        self.assertTrue(state(self.order)["ready"])
        self.assertEqual(self.order.steps.get(pk=final_check.pk).details["measured_gross"], "16")
        self.step("pack", carton_limit=18, **limit)
        self.step("pack", **dict(pack, gross=17))
        for stage in ("已报关", "已出运", "已交提单副本"):
            self.step("ship", stage=stage, **ship)
        self.step("pack", "已经出运", carton_limit=19, **limit)
        release = dict(channel="电放", proof="模拟确认", confirm="on")
        self.step("release", "放单", **release)
        self.assertContains(self.client.get(self.step_url("release")), "还差 294.4368 CNY")
        self.step("payment", direction="客户到账", day=day(), amount=contract["amount"], ref="R", note="模拟")
        self.step("payment", direction="客户到账", day=day(), amount=5, ref="R2", note="模拟超收")
        self.assertNotContains(self.client.get(self.shipping), "待收 -")
        self.assertContains(self.client.get(self.step_url("release")), "超收 5 CNY")
        self.step("release", "放单", **release)
        self.step("payment", "累计实收会小于零", direction="客户退款", day=day(-1), amount=5, ref="F", note="模拟")
        self.step("payment", direction="客户退款", day=day(), amount=5, ref="F", note="模拟")
        review = dict(action="bank_review", buyer_name="买方", buyer_country="中国", paying_bank="模拟银行甲",
                      paying_country="中国", receiving_bank="模拟银行乙", receiving_country="中国",
                      source_version="模拟名单V1", checked_on=day(), decision="暂缓放单", bank_note="模拟待查")
        self.assertTrue(state(self.order)["can_release"])
        self.step("payment", **review)
        self.assertFalse(state(self.order)["can_release"])
        self.step("release", "暂停放单", **release)
        review.update(decision="已人工复核", bank_note="模拟复核记录")
        self.step("release", "银行意见后再确认", **review)
        self.step("release", **review, confirmed_review="on")
        from .bl_bank_review import verify_order_receipts
        verify_order_receipts(self, self.order)
        audit = self.step("release", **release)
        self.assertEqual(self.client.post(self.step_url("payment"), dict(review, csrfmiddlewaretoken=self.csrf)).status_code, 403)
        self.assertEqual(audit.details["copy_ref"], "BL")
        self.assertEqual(Decimal(audit.details["paid_at_release"]), Decimal(contract["amount"]))
        self.assertTrue(state(self.order)["released"])
        self.step("pack", action="customs_info", styles=["A"], goods_code="0012345678", goods_name="测试",
                  specification="模拟", origin="甲", source_place="乙", final_market="丙", evidence="内部")
        self.assertContains(self.client.get(self.step_url("pack")), "货已出运")
        self.step("pack", "超过本箱实装量", action="complaint", case_no="TAIL-X", box=4, reported=day(), affected=11,
                  contact="甲", issue="尾箱数量核对", status="待核实", follow_up=day(), replacement=0, credit=0)
        changed = dict(download, action="invoice_book", revision=self.order.revision)
        docs = load_workbook(BytesIO(self.client.post(self.step_url("pack"), changed).content))
        self.assertEqual(docs["报关资料核对表"]["B5"].value, "0012345678")
        self.assertEqual(docs["订舱托书核对稿"]["B13"].value, "BL")
        from zipfile import ZipFile
        import json
        archive = self.client.post(self.step_url("documents"), dict(action="evidence", revision=self.order.revision,
                                                                    csrfmiddlewaretoken=self.csrf))
        with ZipFile(BytesIO(b"".join(archive.streaming_content))) as packet:
            records = [json.loads(line) for line in packet.read("03-原始记录.jsonl").splitlines()]
            self.assertEqual([r["number"] for r in records], list(self.order.steps.values_list("pk",flat=True)))
            self.assertIn("0012345678", packet.read("02-操作与凭据.txt").decode())
            self.assertIn("未见对应记录", packet.read("01-先看这里.txt").decode())
        self.assertTrue(state(self.order)["released"])
        self.assertEqual(self.order.steps.get(kind="release").pk, audit.pk)
        self.step("pack", "已出运", **pack)
        arrival = dict(action="transit", expected=day(1), route="改船", tracking_source="模拟到港", insurance="对方办理")
        self.step("ship", **arrival, arrived=day())
        self.step("ship", "保留实际到港日期", **arrival)
        self.assertNotContains(self.client.get(self.shipping), "船期变动 · 改船")
        self.assertContains(self.client.get(self.step_url("ship")), "实际到港")
        self.step("payment", direction="客户退款", day=day(), amount=1, ref="F2", note="模拟售后")
        after = self.client.get(self.step_url("release"))
        self.assertContains(after, "放单后账款有变化")
        self.assertContains(after, "放单时实收 294.4368 CNY")
        self.assertContains(after, "还差 1 CNY")
        self.assertContains(self.client.get(self.step_url("payment")), reply.terms["reference"])
        review = dict(action="cash_review", confirmed="on", statement="模拟回单", received_total=294)
        self.step("payment", "银行实收净额与登记结果不符", **review)
        self.step("payment", direction="客户到账", day=day(), amount=1, ref="R3", note="补收")
        changed = state(self.order)
        self.assertEqual(changed["balance"], 0)
        self.assertEqual([r.details["ref"] for r in changed["pending_cash"]], ["F2","R3"])
        self.assertContains(self.client.get(self.step_url("payment")), "2 笔待核对")
        review.update(received_total=contract["amount"])
        row = self.step("payment", **review)
        self.assertEqual(row.details["payments"], [r.pk for r in changed["pending_cash"]])
        self.assertFalse(state(self.order)["pending_cash"])
        self.step("payment", "没有待复核", **review)
        self.step("payment", direction="客户退款", day=day(), amount=2, ref="F3", note="模拟售后")
        self.assertContains(self.client.get(self.step_url("payment")), "1 笔待核对")
        self.step("payment", **dict(review,received_total="292.4368"))
        self.assertContains(self.client.get(self.step_url("release")), "放单后仍有收款差额")
        self.assertEqual(self.order.steps.get(kind="release").pk, audit.pk)

    def test_private_due_dates_are_latest_per_customer_and_separate_from_contacts(self):
        customer = Customer.objects.create(display_name="模拟 A")
        def plan(owner, name):
            profile = OwnerCustomerProfile.objects.create(owner=owner, customer=customer, details={"display_name":name})
            OwnerCustomerCommunication.objects.create(profile=profile, happened_on=day(-1), channel="email",
                                                       next_follow_up_on=day(), summary="私密内容")
            return profile
        mine = plan(self.owner, "我的回访")
        plan(self.other_owner, "其他回访")
        TradeContact.objects.create(owner=self.owner, kind="buyers", label="渠道", next_day=day(), status="待联系")
        page = reverse("enterprise-workbench-overview")
        response = self.client.get(page)
        self.assertContains(response, "客户档案 1 · 名录 1")
        self.assertContains(response, "我的回访")
        self.assertNotContains(response, "其他回访")
        self.assertNotContains(response, "私密内容")
        agenda=self.ops+"?report=risks"
        response=self.client.get(agenda)
        self.assertContains(response,"客户回访 · 我的回访")
        self.assertNotContains(response,"其他回访")
        self.assertNotContains(response,"私密内容")
        mine.archived = True
        mine.save()
        self.assertNotContains(self.client.get(agenda),"我的回访")
        self.assertContains(self.client.get(page), "客户档案 0 · 名录 1")
        mine.archived = False
        mine.save()
        OwnerCustomerCommunication.objects.create(profile=mine, happened_on=day(), channel="phone",
                                                   next_follow_up_on=day(5), summary="已改期")
        self.assertContains(self.client.get(page), "客户档案 0 · 名录 1")
        self.assertContains(self.client.get(agenda),"客户回访 · 我的回访",count=1)
        mine.status=OwnerCustomerProfile.Status.BLACKLIST
        mine.save()
        self.assertNotContains(self.client.get(agenda),"我的回访")
