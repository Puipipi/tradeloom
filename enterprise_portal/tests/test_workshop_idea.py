"""Synthetic supplier and annual inputs through the owner design and trial forms."""
from datetime import timedelta
from django.urls import reverse
from django.utils import timezone
from enterprise_portal.models import BusinessQuoteDraft, OwnerSupplierReply, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as quotes
from . import test_trade_handoff as handoff


class WorkshopIdeaTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(quotes.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = quotes.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(quotes.OwnerSupplierQuoteTests.post)
    create_sourcing = quotes.OwnerSupplierQuoteTests.create_sourcing
    reply_fields = quotes.OwnerSupplierQuoteTests.reply_fields
    add_reply = quotes.OwnerSupplierQuoteTests.add_reply
    step_url = handoff.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client,self.csrf=self.verified_client()
        self.order=TradeOrder.objects.create(owner=self.owner,number="M104",market="试验国",customer="模拟",
            due=timezone.localdate()+timedelta(days=30), currency="USD")
        self.design=TradeStep.objects.create(order=self.order,actor=self.owner,kind="design",
            details=dict(item="ORIG",name="试验缎带",qty=100,per_box=5,width_mm="25",color="蓝",fabric="色丁",
                         critical_process="确认贴合",finishes=["切边","贴合"]))
        self.ops=reverse("enterprise-trade-operations")
        self.url=self.step_url("design")
        self.sourcing,_=self.create_sourcing(self.client,self.csrf)
        self.reply=self.add_reply(self.client,self.csrf,self.sourcing,source="新品 斜纹拼色 仅供参考")
        self.rows="2024\tA\t红\t星星\t节庆\tUSD\t成交\t8\t1\n2024\tB\t绿\t条纹\t简约\tUSD\t成交\t2\t2"
        self.data=dict(action="sample_proposal",idea_mode="workshop",revision=0,csrfmiddlewaretoken=self.csrf,
            work_base=self.design.pk,work_reply=self.reply.pk,work_feature="斜纹拼色",work_review="on",
            annual_market="试验国",annual_unit="卷",annual_scope="模拟渠道 5米 含税",annual_source="合成表三",
            annual_confirm="on",annual_rows=self.rows,work_axis="颜色",work_value="红",work_currency="USD")

    def preview(self,**updates):
        return self.client.post(self.url,self.data|updates)

    def test_blank_assessment_is_unknown_not_zero_or_approval(self):
        chooser=self.client.get(self.url+"&idea_q=")
        self.assertContains(chooser,'name="work_reply"')
        self.assertContains(chooser,"合成供应商甲")
        page=self.preview()
        for fragment in ("斜纹拼色","保留原款","红","8/10 卷","80.00%","机宽待核实","裁边损耗待测",
                         "工序复杂度待核实","后道待试做","未保存","确认贴合"):
            self.assertContains(page,fragment)
        self.assertEqual(set(page.context["form"].initial),{"feasibility"})
        self.assertFalse(page.context["trial_form"].initial)
        self.assertEqual(self.order.steps.count(),1)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_preview_then_review_new_style_measured_partial_failure_and_revision(self):
        page=self.preview(work_machine="29",work_trim="5",work_route="切边\n套色\n贴合",work_finish="打卷检查脱胶")
        for text in ("3 道","需要 30 毫米","超过机宽","20.00%","打卷检查脱胶","后道待试做"):
            self.assertContains(page,text)
        self.assertEqual(self.order.steps.count(),1)
        self.assertNotContains(page,"仅供参考")
        self.assertNotIn("proposal",self.preview(work_machine="29",work_trim="5",work_review="").context)
        corrected=self.preview(work_machine="32",work_trim="5",work_route="切边\n套色\n贴合",work_finish="打卷检查脱胶")
        self.assertContains(corrected,"未超过机宽")
        note=corrected.context["form"]["feasibility"].value()
        self.assertIn(str(self.reply.pk),note)
        self.assertIn("合成表三",note)
        self.assertContains(corrected,"与原款登记工艺名称未匹配：套色")
        self.assertNotIn("仅供参考",note)
        new=dict(csrfmiddlewaretoken=self.csrf,revision=0,item="NEW",name="新配色",request="合成已复核",
                 spec="保留底布，调整细边",color="蓝红",qty=10,per_box=5,sample="新样",feasibility=note)
        self.assertEqual(self.client.post(self.url,new).status_code,302)
        style=self.order.steps.get(details__item="NEW")
        self.assertEqual(style.details["feasibility"],note)
        self.assertNotIn("proposal",self.preview().context)
        trial=dict(action="trial",csrfmiddlewaretoken=self.csrf,revision=1,item="NEW",route="切边 套色 贴合 打卷",
            unit="米",input_qty=25,leftover=1,net=2,allowance=10,tested=10,passed=9,
            downstream="需整改",evidence="合成试样第三卷脱胶")
        self.assertEqual(self.client.post(self.url,trial).status_code,302)
        measured=self.order.steps.get(kind="trial")
        self.assertEqual(measured.details["design_id"],style.pk)
        self.assertEqual(measured.details["extra"],"33.333333")
        page=self.client.get(self.url)
        for text in ("另耗超过","合成试样第三卷脱胶","通过 9/10","待确认封样"):
            self.assertContains(page,text)
        self.assertEqual(self.client.post(self.url,dict(new,revision=2,color="深蓝红")).status_code,302)
        self.assertContains(self.client.get(self.url),"款式已改版，请重新试做")
        self.design.refresh_from_db()
        self.assertEqual(self.design.details["color"],"蓝")
        self.assertFalse(self.order.steps.exclude(kind__in=["design","trial"]).exists())
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_unverified_stale_foreign_or_incomplete_never_yield_a_proposal(self):
        bad=self.add_reply(self.client,self.csrf,self.sourcing,source="斜纹拼色",sample_status="failed")
        foreign=OwnerSupplierReply.objects.create(owner=self.other_owner,sourcing=self.sourcing,
            request_key="f"*32,payload_digest=self.reply.payload_digest,terms=dict(self.reply.terms,supplier="不应出现"))
        for change in (dict(work_reply=foreign.pk),dict(work_reply=bad.pk),dict(work_review=""),dict(work_feature="编造"),
                       dict(work_value="绿"),dict(work_currency="EUR"),dict(work_base=[self.design.pk]*2),dict(revision=1),
                       dict(annual_rows=self.rows.replace("成交","标价")),dict(annual_confirm=""),
                       dict(annual_rows=self.rows.replace("8\t1","-\t-")),dict(work_machine="-1"),dict(work_trim="未测")):
            with self.subTest(change=change):
                page=self.preview(**change)
                self.assertNotContains(page,"不应出现")
                self.assertNotIn("proposal",page.context)
        self.assertEqual(self.order.steps.count(),1)
        self.assertEqual(self.preview(csrfmiddlewaretoken="").status_code,403)
        client,token=self.verified_client(self.other_owner)
        self.assertEqual(client.post(self.url,dict(self.data,csrfmiddlewaretoken=token)).status_code,404)

    def test_same_scope_annual_change_and_tied_options(self):
        prior=self.rows.replace("2024","2023").replace("8\t1","2\t1")
        page=self.preview(annual_rows=prior+"\n"+self.rows,work_axis="图案",work_value="星星")
        self.assertContains(page,"上升 30.00 个百分点")
        self.assertContains(page,"星星")
        tied=self.preview(annual_rows=self.rows.replace("8\t1","2\t1"),work_axis="风格",work_value="简约")
        self.assertContains(tied,"并列领先")
        self.assertContains(tied,"简约")

    def test_zero_trim_and_equal_width_do_not_invent_trial_success(self):
        page=self.preview(work_machine="25",work_trim="0",work_route="切边")
        self.assertContains(page,"另耗 0.00%")
        self.assertContains(page,"未超过机宽")
        self.assertContains(page,"后道待试做")
        self.assertNotContains(page,"本次样件达到")
        self.assertFalse(self.order.steps.filter(kind="trial").exists())
        blocked=self.preview(work_machine="24.999",work_trim="0")
        self.assertContains(blocked,"超过机宽，先调整方案")
        self.assertNotIn("proposal",blocked.context)
        self.assertFalse(blocked.context["form"].initial)

    def test_expiry_gaps_and_changed_market_are_not_ignored(self):
        yesterday=timezone.localdate()-timedelta(days=1)
        expired=self.add_reply(self.client,self.csrf,self.sourcing,source="斜纹拼色",reference="已过期回复",
                               source_date=yesterday.isoformat(),valid_until=yesterday.isoformat())
        page=self.preview(work_reply=expired.pk)
        self.assertNotIn("proposal",page.context)
        self.assertNotContains(page,"已过期回复")
        self.assertNotIn("proposal",self.preview(annual_market="另一国").context)
        self.assertNotIn("proposal",self.preview(annual_rows=self.rows.replace("红","未知")).context)
        prior=self.rows.replace("2024","2022")
        self.assertContains(self.preview(annual_rows=prior+"\n"+self.rows),"缺少可比上年")
        latest_missing="2025\tC\t红\t星星\t节庆\tUSD\t成交\t-\t-"
        self.assertNotIn("proposal",self.preview(annual_rows=self.rows+"\n"+latest_missing).context)
        self.assertEqual(self.order.steps.count(),1)
