from datetime import date, timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from enterprise_portal.deadlines import summary, today, workday
from enterprise_portal.models import CompanyMilestone, PurchaseReceipt, PurchaseReturn, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class DeadlineTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("dates", email="dates@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")
        self.order = TradeOrder.objects.create(owner=self.owner, number="QA-10", customer="测试",
            due=today(), currency="USD")
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
            details={"item": "A", "name": "测试款", "qty": 100, "per_box": 25})
        for material in ("R1", "R2"):
            self.line = TradeStep.objects.create(order=self.order, actor=self.owner, kind="material",
                details={"vendor": "甲厂", "material": material, "purchase": "PO-22",
                         "item": "A", "usage": 1, "spare": 0, "unit": "米", "arrival": today().isoformat()})
        self.lines = self.url + "?order=" + str(self.order.pk)
        self.create = self.lines + "&line=" + str(self.line.pk)
        self.data = dict(action="save", sent=today()-timedelta(days=5), contact="跟进人", workdays=1)

    def assert_fresh_save(self, response, label):
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(response.url), label, count=1)
        self.assertNotContains(self.client.get(response.url), label)

    def test_confirmation_requires_the_actual_purchase_or_calendar_save(self):
        self.assertNotContains(self.client.get(self.url + "?saved=1"), "记录已更新。")
        self.assert_fresh_save(self.client.post(self.create, self.data), "记录已保存。")
        self.assert_fresh_save(self.client.post(self.url + "?new=1", dict(
            action="save", title="展前核对", category="展会", contact="我", due=today(),
            lead_days=0)), "记录已更新。")

    def test_agenda_combines_eligible_dates_and_keeps_old_entries(self):
        from enterprise_portal.models import TradeContact
        url=reverse("enterprise-trade-operations")+"?report=risks"
        task=CompanyMilestone.objects.create(owner=self.owner,title="展位提醒",category="展会",contact="我",
            remind_on=today(),due=today()+timedelta(days=12))
        po=PurchaseReturn.objects.create(order=self.order,vendor="供方",purchase="PO-22",contact="我",sent=today())
        TradeContact.objects.create(owner=self.owner,kind="buyers",label="已拒绝",status="拒绝联系",next_day=today())
        response=self.client.get(url)
        self.assertContains(response,"展位提醒")
        self.assertContains(response,"日期待确认")
        self.assertContains(response,self.url+f"?contract={po.pk}")
        self.assertNotContains(response,"已拒绝")
        task.done_on=today()
        task.save()
        self.assertNotContains(self.client.get(url),"展位提醒")
        for i in range(11):
            TradeContact.objects.create(owner=self.owner,kind="buyers",label=f"询盘{i:02d}",status="已联系",
                                        next_day=today()+timedelta(days=7))
        self.assertContains(self.client.get(url),"下一页事项")
        self.assertContains(self.client.get(url+"&agenda=2"),"询盘10")

    def test_risks_include_old_order_and_separate_paid_balances(self):
        from enterprise_portal.trade_risks import board
        ops=reverse("enterprise-trade-operations")
        target=ops+"?report=risks"
        def sign(order,days):
            TradeStep.objects.create(order=order,actor=order.owner,kind="contract",
                details=dict(amount="100",deposit="20",deposit_date=str(today()+timedelta(days=days)),
                             balance_date=str(today()+timedelta(days=days+1))))
        sign(self.order,-10)
        for i in range(20):
            order=TradeOrder.objects.create(owner=self.owner,number=f"Later{i}",customer="新单",
                currency="USD",due=today()+timedelta(days=60))
            sign(order,40)
        stranger=User.objects.create_superuser("other",email="other@example.test")
        alien=TradeOrder.objects.create(owner=stranger,number="NO-ACCESS",customer="私有",currency="USD",due=today())
        sign(alien,-20)
        with self.assertNumQueries(2):
            result=board(self.owner,today(),{})
        self.assertEqual(result["total"],21)
        self.assertEqual(result["page"][0]["number"],"QA-10")
        page=self.client.get(target)
        self.assertContains(page,"下一页")
        self.assertNotContains(page,"NO-ACCESS")
        self.assertContains(page,"应收定金已逾期 · 20 USD")
        self.assertContains(page,"应收尾款已逾期 · 80 USD")
        self.assertContains(page,"到期未齐")
        self.assertContains(page,f'?order={self.order.pk}&amp;tab=stock')
        self.assertContains(page,reverse("enterprise-trade-shipping")+f'?order={self.order.pk}&amp;tab=payment')
        self.assertNotContains(self.client.get(target+"&level=0"),"新单")
        TradeStep.objects.create(order=self.order,actor=self.owner,kind="payment",
            details=dict(direction="客户到账",amount="90",day=today().isoformat()))
        page=self.client.get(target+"&level=0")
        self.assertNotContains(page,"应收定金")
        self.assertContains(page,"应收尾款已逾期 · 10 USD")
        TradeStep.objects.create(order=self.order,actor=self.owner,kind="payment",
            details=dict(direction="客户到账",amount="5"))
        page=self.client.get(target+"&level=0")
        self.assertContains(page,"流水待核对")
        self.assertNotContains(page,"应收尾款已逾期")
        self.assertEqual(self.client.post(target,{}).status_code,403)
        self.assertEqual(self.client.get(reverse("enterprise-trade-shipping")+"?report=risks").status_code,403)
        self.client.force_login(User.objects.create_user("floor",email="floor@example.test"))
        self.assertEqual(self.client.get(target).status_code,403)

    def test_retail_history_and_isolation(self):
        from enterprise_portal.models import RetailObservation
        target=reverse("enterprise-trade-operations")+"?report=retail"
        first="2025-01-01,英国,模拟店,S1,25mm,GBP,卷,2,10,<img src=x>"
        next_row="2025-01-02,英国,模拟店,S1,25mm,gbp,卷,4,16,样张"
        others=[next_row.replace(k,v) for k,v in (
            ("英国","法国"),("模拟店","另一家"),("S1","S2"),("25mm","26mm"),("gbp","eur"),("卷","米"))]
        rows="\n".join([next_row,*others,first]).replace(",","\t")
        self.assertContains(self.client.get(target),"粘贴卖场报价")
        for action in ("preview","commit","edit"):
            page=self.client.post(target,dict(rows=rows,action=action))
            self.assertNotContains(page,"<img src=x>")
            self.assertEqual(bool(page.context.get("price_preview")),action!="edit")
        self.assertFalse(RetailObservation.objects.exists())
        page=self.client.post(target,dict(rows=rows,action="commit",checked="on"),follow=True)
        self.assertContains(page,"已保存 8 条记录")
        self.assertContains(page,"GBP 4 / 卷")
        self.assertContains(page,"首次记录",count=7)
        record,=[r for r in page.context["prices"] if getattr(r,"series_break",None)]
        self.assertEqual(record.rate,4)
        self.assertIsNone(record.previous)
        self.assertContains(page,"包装数量变化，暂不比较")
        self.assertNotContains(page,"-20.00%")
        series=target+f"&series={record.pk}"
        self.assertEqual(len(self.client.get(series).context["prices"]),2)
        self.assertEqual(len(self.client.get(target+"&q=26mm").context["prices"]),1)
        self.assertNotContains(self.client.get(target+"&saved=99"),"已保存 99")
        self.assertEqual(self.client.get(series+"x").status_code,404)
        self.client.force_login(User.objects.create_superuser("buyer2",email="buyer2@example.test"))
        self.assertEqual(self.client.get(series).status_code,404)
        self.assertNotContains(self.client.get(target),"模拟店")
        self.client.force_login(User.objects.create_user("worker2",email="worker2@example.test"))
        self.assertEqual(self.client.post(target,dict(rows=first,action="commit",checked="on")).status_code,403)

    def test_retail_public_page_read_only(self):
        import json
        from enterprise_portal.models import RetailObservation
        target=reverse("enterprise-trade-operations")+"?report=retail"
        offer={"@type":"Offer","priceCurrency":"GBP","price":7.5,"url":"https://example.invalid"}
        item={"@type":"Product","sku":"001","name":"ribbon, 20mm","offers":offer}
        payload={"@graph":[item,dict(item,offers=[offer,offer]),dict(item,sku=""),
                           dict(item,offers=dict(offer,priceValidUntil="2020-01-01")),dict(item,sku="=BAD"),
                           dict(item,sku="\ud800")]}
        html='<script>alert(1)</script><script type="application/ld+json">'+json.dumps(payload)+'</script>'
        other={"@type":"ItemList","itemListElement":[{"item":dict(item,sku="002")}]}
        meta=dict(action="read",market="英国",store="样店",unit="卷",count="3",observed="2025-01-02")
        files=[SimpleUploadedFile("sample.html",html.encode()),SimpleUploadedFile("other.json",json.dumps(other).encode()),
               SimpleUploadedFile("broken.json",b'{'),SimpleUploadedFile("empty.htm",b"<div>12.50</div>")]
        page=self.client.post(target,dict(meta,pages=files))
        for note in ("未找到标准商品信息","查看时已过期","缺少唯一明确的报价","缺少商品编号","格式异常","含异常字符"):
            self.assertContains(page,note)
        self.assertNotContains(page,"alert(1)")
        self.assertNotContains(page,"example.invalid")
        text=page.context["retail_form"]["rows"].value()
        self.assertEqual(len(text.splitlines()),2)
        self.assertIn('001,"ribbon, 20mm",GBP,卷,3,7.5,sample.html',text)
        self.assertFalse(RetailObservation.objects.exists())
        self.assertContains(self.client.post(target,dict(action="preview",rows=text)),"GBP 2.5 / 卷",count=2)
        self.assertFalse(RetailObservation.objects.exists())
        self.assertContains(self.client.post(target,dict(meta,pages=SimpleUploadedFile("not.xls",b"xx"))),"请选择保存")
        self.assertContains(self.client.post(target,meta),"一次选择")

    def test_retail_chart_uses_day_offsets_and_previous_page(self):
        from enterprise_portal.models import RetailObservation
        target=reverse("enterprise-trade-operations")+"?report=retail"
        def sample(offset,price):
            return RetailObservation(owner=self.owner,day=date(2024,1,1)+timedelta(days=offset),
                market="英国",store="店",item="S1",spec="款",currency="GBP",amount=2,price=price,unit="卷",source="价签")
        first=sample(0,4)
        first.save()
        series=target+f"&series={first.pk}"
        self.assertContains(self.client.get(series),"目前只有一次记录")
        RetailObservation.objects.bulk_create([sample(4,8),sample(1,2)])
        sparse=self.client.get(series)
        self.assertEqual(sparse.context["trend"]["segments"],["8.000,88.000 184.000,128.000"])
        self.assertContains(sparse,'cx="712.000" cy="8.000"')
        self.assertContains(sparse,"日期有间隔，暂不比较")
        RetailObservation.objects.bulk_create([sample(i,4) for i in range(5,94)])
        page=self.client.get(series)
        self.assertContains(page,"更早记录请翻页")
        self.assertEqual(len(page.context["trend"]["samples"]),90)
        self.assertEqual(page.context["prices"][-1].previous,date(2024,1,1)+timedelta(days=63))
        self.assertEqual(self.client.get(series+"&page=4").context["prices"][1].previous,None)

    def test_retail_reject_entire_batch(self):
        from enterprise_portal.models import RetailObservation
        target=reverse("enterprise-trade-operations")+"?report=retail"
        row="2025-02-01,中国,商店,S1,25mm,CNY,卷,2,10,样张"
        def commit(text):
            return self.client.post(target,dict(rows=text,action="commit",checked="on"))
        for text in [row+"\n"+row,"",row.replace("2025","9999"),row[:-2],row.replace(",2,",",0,"),
                     row.replace("10,","-1,"),row.replace("10,","NaN,"),row.replace("CNY","ZZZ")]:
            self.assertTrue(commit(text).context["retail_form"].errors)
        self.assertFalse(RetailObservation.objects.exists())
        self.assertEqual(commit(row).status_code,302)
        self.assertContains(commit(row+"\n"+row.replace("S1","S2")),"本批未写入")
        self.assertEqual(RetailObservation.objects.count(),1)

    def test_owner_profile_and_draft_reuse(self):
        from enterprise_portal.models import CompanyProfile
        target=self.url+"?profile=1"
        self.assertContains(self.client.get(self.url),"企业常用资料")
        data=dict(name_cn="织带模拟采购公司",revision=0,registration="00012",usd_tail="0021",
                  client_refs="内部客户标识",name_en="Ribbon Corp",address_en="Road")
        self.assertEqual(self.client.post(target,dict(data,usd_tail="123456")).status_code,200)
        self.assertFalse(CompanyProfile.objects.exists())
        self.assert_fresh_save(self.client.post(target, data), "已保存企业资料。")
        self.assertEqual(self.client.post(target,dict(data,name_cn="过期提交")).status_code,409)
        self.assertEqual(CompanyProfile.objects.get().usd_tail,"0021")
        page=self.client.get(self.create+"&draft=1")
        self.assertEqual(page.context["draft_form"].initial["buyer"],data["name_cn"])
        self.assertNotContains(page,"内部客户标识")
        self.client.force_login(User.objects.create_superuser("profile-two",email="two@example.test"))
        self.assertNotContains(self.client.get(target),"内部客户标识")
        self.client.force_login(User.objects.create_user("employee",email="readonly@example.test"))
        self.assertEqual(self.client.get(target).status_code,403)
        self.assertEqual(self.client.post(target,data).status_code,403)

    def test_profile_worksheets_limit_fields_and_never_save_overrides(self):
        from enterprise_portal.models import CompanyProfile
        from openpyxl import load_workbook
        profile=CompanyProfile.objects.create(owner=self.owner,name_cn="模拟企业",address_cn="测试路",
            usd_tail="6543",client_refs="内部对照",capacity="模拟工序",registration="00007215")
        for kind in ("vendor","subsidy","platform","expo"):
            target=self.url+"?prepare="+kind
            page=self.client.get(target)
            self.assertContains(page,"模拟企业")
            self.assertNotContains(page,"内部对照")
            self.assertNotContains(page,"6543")
            data=dict(page.context["worksheet"].initial,name_cn="本单临时名称",revision=1,
                      entry_0="=1+9",client_refs="内部对照",usd_tail="6543")
            self.assertContains(self.client.post(target,data),"下载 Excel 核对稿")
            data["reviewed"]="on"
            output=self.client.post(target,data)
            sheet=load_workbook(BytesIO(output.content)).active
            text=str(list(sheet.values))
            self.assertFalse(any(c.data_type=="f" for row in sheet for c in row))
            self.assertNotIn("6543",text)
            self.assertNotIn("内部对照",text)
            self.assertIn("待核对",text)
            self.assertIn("本单临时名称",text)
            self.assertEqual("模拟工序" in text,kind=="vendor")
            self.assertEqual(self.client.post(target,dict(data,revision=0)).status_code,409)
        profile.refresh_from_db()
        self.assertEqual(profile.name_cn,"模拟企业")
        self.assertEqual(self.client.get(self.url+"?prepare=other").status_code,404)

    def prepare_draft(self):
        for line in ("R1","R2","R3"):
            self.line = TradeStep.objects.create(order=self.order, actor=self.owner,kind="material",
                details=dict(self.line.details, material=line, name="=A1",spare=3,spare_pricing="free",
                    tax="不含税含到厂运费",checks="对样验货",unit_price="1.20",
                    vendor="乙厂" if line=="R3" else "甲厂"))
        self.draft_url = self.create + "&draft=1"
        self.fields = dict(revision=self.order.revision, buyer="采购方甲",supplier="甲厂",
            dated=today(),edition="修改01",payment="对账后按约付款",quality="检查接头",
            secret="图样限本批次使用",breach="按约处理",confirmed="on",free_min="3")

    def test_draft_uses_latest_rows_proof_and_no_unrelated_vendor_or_prices(self):
        from openpyxl import load_workbook
        self.assertContains(self.client.get(self.create), "生成采购合同核对稿")
        self.prepare_draft()
        rows = list(self.order.steps.filter(kind="material").order_by("pk"))
        self.draft_url=self.lines+f"&line={rows[-2].pk}&draft=1"
        self.assertContains(self.client.post(self.draft_url,dict(self.fields,revision=998)), "单据已有更新")
        self.assertContains(self.client.post(self.draft_url,dict(self.fields,free_min=4)), "未达到约定")
        output = BytesIO()
        Image.new("RGB",(210,180),"green").save(output,"PNG")
        photo = {f"swatch_{rows[-2].pk}": SimpleUploadedFile("ref.png",output.getvalue())}
        response=self.client.post(self.draft_url,{**self.fields,**photo})
        sheet=load_workbook(BytesIO(response.content)).active
        self.assertEqual(len(sheet._images),1)
        self.assertEqual(list(sheet.values)[5][4:9], ("100","103","100","1.20","120.00"))
        self.assertEqual(sheet.print_title_rows,"$1:$5")
        texts=str([list(page.values) for page in sheet.parent])
        for v in ("R1","R2","240.00","免费备品","不含税含到厂运费","修改01","检查接头"):
            self.assertIn(v,texts)
        for v in ("乙厂","R3","测试","ref.png"):
            self.assertNotIn(v,texts)
        self.assertFalse(any(c.data_type=="f" for page in sheet.parent for row in page for c in row))
        self.assertFalse(PurchaseReturn.objects.exists())

    def test_standard_purchase_is_opt_in_and_preserves_manual_terms(self):
        from openpyxl import load_workbook
        self.prepare_draft()
        item = self.order.steps.filter(kind="material", details__material="R2").latest("pk")
        draft_url = self.lines + f"&line={item.pk}&draft=1"
        manual = dict(self.fields, free_min="")
        self.assertContains(self.client.get(draft_url), "套用标准条款")
        self.assertContains(self.client.post(draft_url, dict(manual, payment="")), "请填写付款条件")
        standard = dict(manual, use_standard="on", payment="")
        for fields, selected in ((manual, False), (standard, True)):
            response = self.client.post(draft_url, fields)
            book = load_workbook(BytesIO(response.content))
            text = str([list(page.values) for page in book])
            self.assertEqual("每款至少另备 3% 免费备品" in text, selected)
            self.assertEqual("支付 30% 定金，收到合格货后 60 天支付 70% 尾款。" in text, selected)
            self.assertEqual("对账后按约付款" in text, not selected)
            self.assertIn("240.00", text)
        self.assertFalse(PurchaseReturn.objects.exists())

    def test_standard_purchase_rejects_weaker_or_conflicting_terms_and_checks_every_line(self):
        self.prepare_draft()
        item = self.order.steps.filter(kind="material", details__material="R2").latest("pk")
        draft_url = self.lines + f"&line={item.pk}&draft=1"
        fields = dict(self.fields, use_standard="on", payment="", free_min="")
        for change, error in (
            (dict(free_min="0"), "至少 3%"),
            (dict(free_min="2.99"), "标准条款要求"),
            (dict(free_min="4"), "未达到约定"),
            (dict(payment="货到付清"), "付款条件与标准条款不同"),
            (dict(use_standard=["on", "on"]), "合同条款重复"),
            (dict(use_standard="true"), "请重新选择"),
            (dict(free_min=["2", "3"]), "合同条款重复"),
            (dict(payment=["货到付清", ""]), "合同条款重复"),
        ):
            with self.subTest(change=change):
                self.assertContains(self.client.post(draft_url, {**fields, **change}), error)
        response = self.client.post(draft_url, dict(fields, confirmed=""))
        self.assertIn("confirmed", response.context["draft_form"].errors)
        for spare, pricing in ((2, "free"), (3, "paid")):
            latest = self.order.steps.create(kind="material", actor=self.owner,
                details=dict(item.details, spare=spare, spare_pricing=pricing))
            url = self.lines + f"&line={latest.pk}&draft=1"
            self.assertContains(self.client.post(url, fields), "R2 未达到约定")
        self.assertFalse(PurchaseReturn.objects.exists())

    def test_draft_preserves_distinct_purchase_units(self):
        from openpyxl import load_workbook
        self.prepare_draft()
        rows = list(self.order.steps.filter(kind="material").order_by("pk"))[-3:-1]
        for units in (("roll/length-12m", "roll/length-18m"), ("u" * 12, "u" * 13),
                      ("卷" * 180, "=unit/pack-12")):
            with self.subTest(lengths=tuple(map(len, units))):
                for row, unit in zip(rows, units):
                    latest = self.order.steps.create(kind="material", actor=self.owner,
                        details=dict(row.details, unit=unit))
                response = self.client.post(self.lines + f"&line={latest.pk}&draft=1", self.fields)
                book = load_workbook(BytesIO(response.content))
                sheet = book.active
                self.assertEqual((sheet["D6"].value, sheet["D7"].value), units)
                for n in (6, 7):
                    self.assertEqual(sheet[f"D{n}"].data_type, "s")
                    self.assertTrue(sheet[f"D{n}"].alignment.wrap_text)
                    self.assertEqual(tuple(c.value for c in sheet[n][4:9]), ("100", "103", "100", "1.20", "120.00"))
                if len(units[0]) == 180:
                    self.assertGreater(sheet.row_dimensions[6].height, 50)
                book.close()

    def test_draft_without_price_does_not_export_even_if_entry_exists(self):
        self.assertEqual(self.client.post(self.create, self.data).status_code,302)
        entry=PurchaseReturn.objects.get()
        self.prepare_draft()
        target=f"{self.url}?contract={entry.pk}&draft=1"
        self.order.steps.create(kind="material",actor=self.owner,
            details=dict(self.line.details, material="R1",vendor="甲厂",unit_price=None))
        self.assertContains(self.client.post(target,self.fields),"R1 缺少单价")
        self.assertFalse(PurchaseReceipt.objects.exists())
        other = User.objects.create_superuser("draft-outsider",email="buyer@example.test")
        self.client.force_login(other)
        self.assertEqual(self.client.get(target).status_code,404)

    def test_saved_versions_and_signed_receipt_do_not_overwrite(self):
        from openpyxl import load_workbook
        from enterprise_portal.models import PurchaseDraft
        day=today()-timedelta(days=3)
        self.client.post(self.create,dict(self.data,confirmed=day))
        entry=PurchaseReturn.objects.get()
        self.prepare_draft()
        edit=self.url+f"?contract={entry.pk}"
        target=edit+"&draft=1"
        def archive(**changes):
            return self.client.post(target,{**self.fields,"action":"archive","reason":"内部备注","dated":day,**changes})
        self.assertContains(archive(reason=""),"请写明")
        self.assertEqual(archive().status_code,302)
        first=PurchaseDraft.objects.get()
        old=bytes(first.content)
        self.assertNotIn("内部备注",str(list(load_workbook(BytesIO(old)).active.values)))
        self.assertContains(archive(edition="修改02"),"已有新稿")
        self.assertContains(archive(last_copy=first.pk),"已用过")
        self.order.steps.create(kind="material",actor=self.owner,details=dict(self.line.details,
                                material="R1",vendor="甲厂",unit_price="2.00"))
        self.assertEqual(archive(last_copy=first.pk,edition="修改02",reason="调价").status_code,302)
        second=PurchaseDraft.objects.exclude(pk=first.pk).get()
        self.assertIn("320.00",str(list(load_workbook(BytesIO(second.content)).active.values)))
        self.assertIn("240.00",str(list(load_workbook(BytesIO(old)).active.values)))
        copy=self.url+f"?copy={first.pk}"
        self.assertEqual(self.client.get(copy).content,old)
        self.assertContains(self.client.get(self.lines),"含历史供应商")
        stream=BytesIO()
        Image.new("RGB",(20,20)).save(stream,"PNG")
        def sign(draft):
            return self.client.post(edit,dict(action="file", revision=1,verified="on",draft=draft,
                received=f"{day}T12:10",attachment=SimpleUploadedFile("signed.png",stream.getvalue())))
        wrong=PurchaseDraft.objects.create(order=self.order,vendor="乙厂",purchase=entry.purchase,
            edition="wrong",content=b"not authorized",revision=1,dated=day,reason="模拟")
        self.assertEqual(sign(wrong.pk).status_code,200)
        self.assertFalse(PurchaseReceipt.objects.exists())
        self.assertEqual(sign(first.pk).status_code,302)
        self.assertEqual(sign(second.pk).status_code,409)
        receipt=PurchaseReceipt.objects.get()
        self.assertEqual(receipt.draft_id,first.pk)
        self.assertEqual(bytes(receipt.content),stream.getvalue())
        self.assertContains(self.client.get(edit),"对应核对稿")
        from zipfile import ZipFile
        bundle = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=documents"
        self.order.refresh_from_db()
        for with_copy, with_file in ((False,False),(True,False),(False,True),(True,True)):
            fields = dict(action="evidence",revision=self.order.revision,copies="on" if with_copy else "",
                          originals="on" if with_file else "")
            response = self.client.post(bundle, fields)
            with ZipFile(BytesIO(b"".join(response.streaming_content))) as packet:
                index = packet.read("01-先看这里.txt").decode("utf-8-sig")
                self.assertIn("签章对应核对稿　修改01",index)
                self.assertNotIn("修改02",index)
                self.assertNotIn("wrong",index)
                name = "回签对应核对稿/采购-0001.xlsx"
                self.assertEqual(name in packet.namelist(),with_copy)
                self.assertEqual("采购签章/采购-0001.png" in packet.namelist(),with_file)
                if with_copy:
                    self.assertEqual(packet.read(name),old)
                    self.assertNotEqual(packet.read(name),bytes(second.content))
        self.client.force_login(User.objects.create_superuser("third",email="third@example.test"))
        self.assertEqual(self.client.get(copy).status_code,404)

    def test_exhibition_preview_partial_entry_and_repeat_are_owner_scoped(self):
        url = self.url + "?exhibition=1"
        self.assertContains(self.client.get(self.url), "安排展会准备事项")
        self.assertContains(self.client.get(url), "展品寄送")
        plan = dict(name="模拟秋季展", contact="业务", action="preview", price=today()+timedelta(days=1),
                    price_lead=7, samples=today()+timedelta(days=14), samples_lead=14,
                    grant=today()+timedelta(days=30), grant_lead=2)
        preview = self.client.post(url, plan)
        self.assertContains(preview, "尚未保存 · 3 项")
        self.assertEqual(CompanyMilestone.objects.count(), 0)
        plan["action"] = "save"
        self.assertContains(self.client.post(url, dict(plan, price_lead="")), "请填提前天数")
        self.assertEqual(CompanyMilestone.objects.count(), 0)
        page = self.client.post(url, plan, follow=True)
        self.assertContains(page, "临近截止 · 还剩 1 天")
        self.assertContains(page, "提前准备 · 还剩 14 天")
        self.assertEqual(summary(self.owner)["due"], 2)
        self.assertEqual(CompanyMilestone.objects.get(category="补贴").remind_on, today()+timedelta(days=28))
        self.assertContains(self.client.post(url, plan), "已有记录")
        self.assertEqual(CompanyMilestone.objects.count(), 3)
        other = User.objects.create_superuser("other-fair", email="otherfair@example.test")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(self.url), "模拟秋季展")
        self.assertEqual(self.client.post(url, plan).status_code, 302)
        self.assertEqual(CompanyMilestone.objects.filter(owner=other).count(), 3)

    def test_milestone_window_done_and_reopen(self):
        due = today()+timedelta(days=7)
        payload = dict(category="办证", title="更新证件", contact="业务", due=due, lead_days=7, action="save")
        self.assertContains(self.client.get(self.url+"?new=1"), "新建企业事项")
        self.assertContains(self.client.post(self.url+"?new=1", payload, follow=True), "更新证件")
        m = CompanyMilestone.objects.get(owner=self.owner)
        edit = self.url+"?edit="+str(m.pk)
        self.assertEqual(summary(self.owner)["due"], 1)
        self.assertEqual(self.client.post(edit, dict(action="done", revision=1)).status_code, 302)
        self.assertEqual(summary(self.owner)["due"], 0)
        self.assertEqual(self.client.post(edit, dict(payload, revision=1)).status_code, 409)
        self.client.post(edit, dict(action="reopen", revision=2))
        self.assertEqual(summary(self.owner)["due"], 1)
        self.client.post(edit, dict(payload, lead_days=6, revision=3))
        self.assertEqual(summary(self.owner)["due"], 0)
        self.assertContains(self.client.post(edit, dict(payload, due=today()-timedelta(days=1),
            revision=4), follow=True), "逾期 1 天")

    def test_early_reminders_and_unconfirmed_purchases_are_not_buried_by_pagination(self):
        now = today()
        future = now + timedelta(days=5)
        for i in range(21):
            CompanyMilestone.objects.create(owner=self.owner, category="财税", title=f"稍后检查{i}",
                contact="经办", due=future, lead_days=0, remind_on=future)
            PurchaseReturn.objects.create(order=self.order, vendor="将来签回", purchase=str(i),
                sent=now, confirmed=now, due=future, workdays=5, contact="业务")
        self.client.post(self.url+"?new=1", dict(category="实缴", title="核对出资凭证", contact="经办",
            due=now+timedelta(days=90), lead_days=90, action="save"))
        self.client.post(self.create, self.data)
        self.assertEqual(summary(self.owner), {"due": 1, "follow": 1})
        for suffix in ("", "?pending=1"):
            page = self.client.get(self.url+suffix)
            self.assertContains(page, "核对出资凭证")
            self.assertContains(page, "PO-22")
        self.assertNotContains(page, "稍后检查")
        self.assertNotContains(page, "将来签回")
        CompanyMilestone.objects.update(remind_on=now)
        page = self.client.get(self.url+"?pending=1")
        self.assertContains(page, "pending=1&amp;m=2")
        self.assertContains(self.client.get(self.url+"?pending=1&m=2"), "核对出资凭证")

    def test_supplier_directory_roles_are_per_material_and_owner(self):
        from enterprise_portal.models import TradeContact
        ops = reverse("enterprise-trade-operations")
        base = ops+"?directory=suppliers"
        url = base+f"&order={self.order.pk}"
        data = dict(label="甲厂", status="合作中", specialty="织带", source="模拟展会",
                    main_items=" A   12mm\nB 25mm", backups="C", registration="QA-110",
                    person="测试联系人", settlement="月结", address="模拟路", reach="QA-电话")
        self.assertContains(self.client.post(url, dict(data, backups="a 12mm")), "只登记一次")
        self.assert_fresh_save(self.client.post(url, data), "已保存。可以在下方名录里继续跟进。")
        card = TradeContact.objects.get(label="甲厂")
        edit = url+f"&edit={card.pk}"
        self.assertContains(self.client.get(edit), "月结")
        self.assertContains(self.client.get(base+"&q=QA-110"), "甲厂")
        self.assertContains(self.client.get(base+"&q=12mm"), "主供 · A 12mm")
        search = url+"&material=A%2012mm"
        self.assertContains(self.client.get(search), "暂无可用备供")
        self.assertEqual(self.client.post(url, dict(data, label="乙厂", main_items="C",
            backups="a 12mm", registration="QA-120")).status_code, 302)
        self.assertContains(self.client.get(search), "已有主供和备供")
        self.assertEqual(self.client.post(edit, dict(data, version=1, status="暂停合作")).status_code, 302)
        self.assertContains(self.client.post(edit, dict(data, version=1)), "资料已更新")
        page = self.client.get(search)
        self.assertContains(page, "暂无可用主供")
        self.assertContains(page, "带回比价", count=1)
        self.assertNotContains(page, f"vendor={card.pk}")
        self.assertNotContains(self.client.get(ops+"?directory=staff"), "主供材料")
        self.client.force_login(User.objects.create_superuser("other-supply", email="supply@example.test"))
        self.assertEqual(self.client.get(base+f"&edit={card.pk}").status_code, 404)
        self.assertNotContains(self.client.get(base+"&material=C"), "乙厂")

    def test_staffing_gap_is_owner_scoped_and_never_counts_a_group_as_one_person(self):
        from enterprise_portal.models import TradeContact, StaffPeriod
        other = User.objects.create_superuser("staff-planner", email="planner@example.test")
        first, last = today(), today()+timedelta(days=7)
        for label, kind, status, end in [
            ("甲", "长期", "在岗", None), ("乙", "暑期", "在岗", last), ("丙", "临时", "待到岗", last),
            ("丁", "临时", "在岗", first), ("戊", "班组", "在岗", None), ("己", "", "在岗", None),
            ("庚", "临时", "在岗", None), ("已走", "长期", "已离岗", None), ("他厂姓名", "长期", "在岗", None)]:
            row = TradeContact.objects.create(owner=other if label=="他厂姓名" else self.owner, kind="staff",
                label=label, specialty="卷带与包装", status=status)
            StaffPeriod.objects.create(contact=row, employment=kind, first_day=first, last_day=end)
        url = reverse("enterprise-trade-operations")
        data = dict(directory="staff", staffing=1, skill="卷带", since=first, until=last, needed=5)
        page = self.client.get(url, data)
        self.assertContains(page, "全程在岗 2 人 · 缺口 3 人")
        self.assertContains(page, "需另核人数或日期 · 3 条")
        self.assertContains(page, "候选或待到岗 · 1 条")
        self.assertNotContains(page, "他厂姓名")
        self.assertContains(self.client.get(url, dict(data, needed=1)), "缺口 0 人")
        self.assertContains(self.client.get(url, dict(data, until=first-timedelta(days=1))), "结束日期不能早于")

    def test_linked_overview_and_shortcuts(self):
        new = self.client.get(self.url + "?new=1")
        self.assertContains(new, f'data-day="{today() + timedelta(days=1)}"')
        self.client.post(self.url + "?new=1", dict(category="展会", contact="QA", due=today(),
            lead_days=0, title="报名", action="save"))
        self.client.post(self.create, self.data)
        overview = self.client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, "事项提醒 1")
        self.assertContains(overview, "待跟进采购 1")
        self.assertContains(self.client.get(reverse("enterprise-trade-operations")), self.url)

    def test_supplier_calendar_retains_exceptions_and_explicit_due_wins(self):
        friday = date(2024, 5, 10)
        monday = friday + timedelta(days=3)
        plan = dict(self.data, sent=friday, confirmed=friday, days_off="2024-05-13，2024-05-13")
        self.assertContains(self.client.post(self.create, dict(plan, days_on="2024-05-13")), "不能既休息又补班")
        self.assertContains(self.client.post(self.create, dict(plan, days_on="2024-02-31")), "请核对日期")
        self.assertFalse(PurchaseReturn.objects.exists())
        self.assertEqual(self.client.post(self.create, plan).status_code, 302)
        purchase = PurchaseReturn.objects.get(order=self.order)
        self.assertEqual(purchase.due, monday + timedelta(days=1))
        self.assertEqual(purchase.days_off, "2024-05-13")
        edit = self.url + "?contract=" + str(purchase.pk)
        plan.update(days_on="2024-05-11", revision=1)
        self.assertEqual(self.client.post(edit, plan).status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual(purchase.due, friday + timedelta(days=1))
        self.assertContains(self.client.get(edit), "2024-05-11")
        self.assertEqual(self.client.post(edit, dict(plan, revision=2, override=monday)).status_code, 302)
        purchase.refresh_from_db()
        self.assertEqual(purchase.due, monday)

    def test_distinct_orders_and_workdays(self):
        self.assertEqual(workday(date(2026, 12, 18), 1), date(2026, 12, 21))
        self.assertContains(self.client.get(self.lines), "PO-22", count=1)
        self.assertEqual(self.client.get(self.lines+"&line=9999999").status_code, 404)
        self.assertContains(self.client.post(self.create, dict(self.data, vendor="篡改"), follow=True), "等供应商确认")
        self.assertEqual(self.client.post(self.create, self.data).status_code, 409)
        p = PurchaseReturn.objects.get(order=self.order)
        self.assertIsNone(p.due)
        self.assertEqual(p.vendor, "甲厂")
        edit = self.url+"?contract="+str(p.pk)
        self.assertEqual(self.client.post(edit, dict(action="file", revision=1)).status_code, 400)
        self.assertContains(self.client.post(edit, dict(self.data, override=today(), revision=1)), "确认后才能")
        self.assertContains(self.client.post(edit, dict(self.data, confirmed=today(), revision=1,
            secret_from=today())), "请记录实际")
        self.assertEqual(self.client.post(edit, dict(self.data, confirmed=today(), revision=1,
            override=today(), terms="保密", secret_from=today())).status_code, 302)
        self.assertContains(self.client.get(self.url), "今天到期")

    def test_order_original_versions_are_private_and_do_not_replace_receipts(self):
        from zipfile import ZipFile
        from enterprise_portal.models import OrderAttachment
        url = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=documents"

        def post(raw, revision):
            return self.client.post(url, dict(action="file_original", revision=revision,
                category="出货抽检", reference="批次 A", confirm_file="on",
                attachment=SimpleUploadedFile("check.png", raw)))

        photos = []
        for color in ("red", "blue"):
            out = BytesIO()
            Image.new("RGB", (25, 25), color).save(out, "PNG")
            photos.append(out.getvalue())
        self.assertContains(post(b"not png", 0), "无法识别")
        self.assertEqual(post(photos[0], 0).status_code, 302)
        self.assertContains(post(photos[1], 0), "请刷新后再归档")
        self.assertContains(post(photos[0], 1), "无需重复归档")
        self.assertEqual(post(photos[1], 1).status_code, 302)
        self.assertContains(self.client.get(url), "第 2 版")
        self.assertEqual(PurchaseReceipt.objects.count(), 0)
        ids = list(OrderAttachment.objects.order_by("step_id").values_list("step_id", flat=True))
        self.assertEqual(len(ids), 2)
        for pk, photo in zip(ids, photos):
            response = self.client.get(url+f"&original={pk}")
            self.assertTrue({"private", "no-store"}.issubset(response["Cache-Control"].split(", ")))
            self.assertEqual(b"".join(response.streaming_content), photo)
        for include in (False, True):
            response = self.client.post(url, dict(action="evidence", revision=2, originals="on" if include else ""))
            with ZipFile(BytesIO(b"".join(response.streaming_content))) as z:
                self.assertIn("未归档类别", z.read("01-先看这里.txt").decode("utf-8-sig"))
                for pk, photo in zip(ids, photos):
                    key = f"其他原件/记录-{pk}.png"
                    if include:
                        self.assertEqual(z.read(key), photo)
                    else:
                        self.assertNotIn(key, z.namelist())
        self.client.force_login(User.objects.create_superuser("other-files", email="other-files@example.test"))
        self.assertEqual(self.client.get(url+f"&original={ids[0]}").status_code, 404)
        self.assertEqual(post(photos[0], 2).status_code, 404)

    def test_archive_is_scoped_and_original_is_locked(self):
        day = today()-timedelta(days=3)
        self.client.post(self.create, dict(self.data, confirmed=day))
        p = PurchaseReturn.objects.get(order=self.order)
        self.assertEqual(p.due, workday(day, 1))
        edit = self.url+"?contract="+str(p.pk)
        download = self.url+"?file="+str(p.pk)
        self.assertEqual(summary(self.owner)["follow"], 1)
        stream = BytesIO()
        Image.new("RGB", (30, 20)).save(stream, "PNG")
        raw = stream.getvalue()

        def post(content, received=day):
            return self.client.post(edit, dict(action="file", revision=1, verified="on",
                received=f"{received}T10:20", attachment=SimpleUploadedFile("qa.png", content)))
        self.assertContains(post(b"no"), "无法识别")
        self.assertContains(post(raw, day-timedelta(days=1)), "不能晚于现在")
        self.assertFalse(PurchaseReceipt.objects.exists())
        self.assertEqual(post(raw).status_code, 302)
        self.assertEqual(summary(self.owner)["follow"], 0)
        self.assertEqual(post(raw).status_code, 409)
        self.assertEqual(self.client.post(edit, dict(action="file", revision=2)).status_code, 400)
        self.assertContains(self.client.get(edit), "下载 qa.png")
        reply = self.client.get(download)
        self.assertIn("attachment", reply["Content-Disposition"])
        self.assertEqual(b"".join(reply.streaming_content), raw)
        from zipfile import ZipFile
        bundle = reverse("enterprise-trade-operations")+f"?order={self.order.pk}&tab=documents"
        fields = dict(action="evidence", revision=self.order.revision)
        self.assertContains(self.client.post(bundle, dict(fields, revision=-1)), "请刷新后重新导出")
        self.assertEqual(self.client.post(bundle, fields, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        for include in (False, True):
            response = self.client.post(bundle, dict(fields, originals="on" if include else ""))
            self.assertEqual(response["Content-Type"], "application/zip")
            self.assertIn("no-store", response["Cache-Control"])
            with ZipFile(BytesIO(b"".join(response.streaming_content))) as z:
                self.assertEqual(len(z.namelist()), 4 if include else 3)
                self.assertIn("qa.png", z.read("01-先看这里.txt").decode())
                self.assertIn("PO-22", z.read("02-操作与凭据.txt").decode())
                if include:
                    self.assertEqual(z.read("采购签章/采购-0001.png"), raw)
        self.client.force_login(User.objects.create_superuser("other", email="other@example.test"))
        self.assertEqual(self.client.post(bundle, fields).status_code, 404)
        for url in (edit, download, self.lines, self.create):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(self.url), "甲厂")

    def test_only_verified_owner_and_same_site_form(self):
        self.assertEqual(Client().get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.create, self.data, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        csrf = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(self.create, self.data).status_code, 403)
        self.client.force_login(User.objects.create_user("staff", email="staff@example.test"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.create, self.data).status_code, 403)
