"""Cross-page checks for confirmed products, orders and packaging history."""
from datetime import timedelta
from html import unescape
import re
from urllib.parse import parse_qs,urlsplit,urljoin
from uuid import UUID

from django.urls import reverse
from django.utils import timezone
from enterprise_portal.models import OwnerCustomerProfile,TradeOrder,TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_recall import previous_packing
from workbench.models import Customer, Product, ProductRevision, Task


def ean(n):
    prefix=f"{n:012d}"
    return prefix+str((-sum((3 if i%2 else 1)*int(x) for i,x in enumerate(prefix)))%10)


class OlderOrder(EmailVerifiedTestCase):
    setUpTestData=classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client=workflow.TradeHandoffTests.verified_client
    step=workflow.TradeHandoffTests.step
    step_url=workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client,self.csrf=self.verified_client()
        self.ops=reverse("enterprise-trade-operations")
        self.shipping=reverse("enterprise-trade-shipping")
        self.list=reverse("enterprise-workbench-products")
        self.now=timezone.now()
        task=Task.objects.create(title="Fictitious batch",mode="test",status="completed",
                                 created_at=self.now,updated_at=self.now)
        self.filters={"batch":task.pk,"q":"仿真 R&D + #90%","state":"confirmed"}
        for n in range(26):
            self.product=Product.objects.create(task=task,position=n+1,sku=f"R-{n+1:03d}",name=self.filters["q"],
                    created_at=self.now,updated_at=self.now-timedelta(minutes=n))
            ProductRevision.objects.create(product=self.product,version=1,status="confirmed",
                                           snapshot={"sku":self.product.sku,"name":self.product.name})
        self.url=reverse("enterprise-workbench-product-detail",args=[self.product.pk])
        self.orders=[]
        for i in range(1,45):
            row=self.order_for(i,self.owner,"Buyer-A" if i==41 else "Buyer-B")
            self.orders.append(row)
            if i!=41:
                TradeStep.objects.create(order=row,actor=self.owner,kind="design",details=self.facts(i))
        self.order=self.orders[40]
        self.step("design",**self.facts(700))
        self.step("design",**self.facts(41))
        self.step("design",**dict(self.facts(800),item=self.product.sku+"-OTHER"))
        self.foreign=self.order_for(801,self.other_owner,"Buyer-A",number=self.order.number)
        TradeStep.objects.create(order=self.foreign,actor=self.other_owner,kind="design",details=self.facts(801))
        for n in range(3):
            TradeOrder.objects.filter(pk__in=[o.pk for o in self.orders[n*20:(n+1)*20]]).update(
                updated=self.now-timedelta(days=n+1))

    def order_for(self,i,user,customer,number=None):
        return TradeOrder.objects.create(id=UUID(int=i),owner=user,number=number or f"RNO-{i:03d}",customer=customer,
                  market="EU",currency="USD",due=timezone.localdate()+timedelta(days=21))

    def facts(self,i):
        return dict(item=self.product.sku,name="Synthetic ribbon",request="Change request",spec="Confirmed",
            customer_part=f"Part-{i:03d}",color="Blue",width="38mm",length="20m",qty=120,per_box=12,
            paper=f"Tube-{i:03d}",print_note=f"Mark-{i:03d}",code=ean(i),carton_code=ean(5000+i),
            sample="PrivateSample",file="PrivateFile")

    def link(self,page,label,base=None):
        self.assertEqual(page.status_code,200)
        matches=re.findall(r'href="([^"]+)">'+re.escape(label)+r'</a>',page.content.decode())
        self.assertEqual(len(matches),1,(label,matches))
        return urljoin(base or self.url,unescape(matches[0]))

    def order_options(self,page,index):
        self.assertEqual(page.status_code,200)
        rendered=page.content.decode()
        for hidden in ("Buyer-A","Buyer-B","Tube-","Part-","PrivateSample",str(self.foreign.pk),ean(41),ean(801)):
            self.assertNotIn(hidden,rendered)
        choices=re.findall(r'<option value="([^"]+)">(RNO-\d+)</option>',rendered)
        self.assertEqual(choices,[(str(x.pk),x.number) for x in self.orders[20*(index-1):20*index]])
        fields=rendered.split('action="#sku-orders">',1)[1].split('</form>',1)[0]
        hidden={k:unescape(v) for k,v in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"',fields)}
        expected={**self.filters,"page":"2"}
        expected.update({"sku_order_page":str(index)} if index>1 else {})
        self.assertEqual(hidden,expected)
        return hidden,{name:key for key,name in choices}

    def selected(self,page,index):
        self.assertEqual(page.status_code,200)
        html=page.content.decode()
        self.assertIn(self.orders[index-1].customer,html)
        self.assertIn("no-store",page["Cache-Control"])
        for i in (40,41,42,43,700,800,801):
            for key in ("customer_part","paper","code","carton_code"):
                token=self.facts(i)[key]
                self.assertEqual(token in html,i==index,(index,key,i))
        for hidden in ("PrivateSample","PrivateFile","Mark-","Buyer-B" if index==41 else "Buyer-A"):
            self.assertNotIn(hidden,html)

    def test_rendered_later_page_and_round_trip(self):
        before=list(TradeOrder.objects.values_list("pk","updated","revision"))
        count=TradeStep.objects.count()
        start=self.client.get(self.list,self.filters)
        self.assertEqual(start.context["product_page"].paginator.count,26)
        later=self.client.get(self.link(start,"下一页",self.list))
        self.assertEqual(later.context["product_page"].number,2)
        first=self.client.get(self.link(later,self.product.sku,self.list))
        self.order_options(first,1)
        second=self.client.get(self.link(first,"下一页"))
        self.order_options(second,2)
        third=self.client.get(self.link(second,"下一页"))
        fields,opts=self.order_options(third,3)
        self.assertEqual(len(opts),4)
        choice=self.client.get(self.url,dict(fields,sku_order=opts["RNO-041"]))
        self.selected(choice,41)
        for label,tab in (("本单款式历史","design"),("本单装箱记录","pack"),("本单成本与报价","cost"),("本单出货与发票","ship")):
            dest=self.client.get(self.link(choice,label))
            self.assertEqual(dest.status_code,200)
            self.assertEqual((dest.context["order"].pk,dest.context["tab"]),(self.order.pk,tab))
        back=self.client.get(self.link(choice,"重选订单"))
        self.order_options(back,3)
        self.order_options(self.client.get(self.link(back,"上一页")),2)
        alt=self.client.get(self.url,dict(fields,sku_order=opts["RNO-042"]))
        self.selected(alt,42)
        for response in (first,second,third,choice,back,alt):
            url=self.link(response,"← 返回产品资料")
            self.assertEqual(parse_qs(urlsplit(url).query),{k:[v] for k,v in dict(self.filters,page="2").items()})
        restored=self.client.get(self.link(alt,"← 返回产品资料"))
        self.assertEqual(restored.context["product_page"].number,2)
        self.assertEqual([p["sku"] for p in restored.context["products"]],[self.product.sku])
        self.assertEqual(restored.context["filters"],self.filters)
        self.assertEqual(before,list(TradeOrder.objects.values_list("pk","updated","revision")))
        self.assertEqual(count,TradeStep.objects.count())

    def test_reordered_results_do_not_change_explicit_selection_or_accept_foreign_uuid(self):
        page=self.client.get(self.url,dict(self.filters,page=2,sku_order_page=3))
        fields,opts=self.order_options(page,3)
        TradeOrder.objects.filter(pk=self.order.pk).update(updated=timezone.now())
        selected=self.client.get(self.url,dict(fields,sku_order=opts["RNO-041"]))
        self.selected(selected,41)
        foreign=self.client.get(self.url,dict(fields,sku_order=self.foreign.pk))
        self.assertEqual(foreign.status_code,404)
        peer,_=self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url,dict(fields,sku_order=self.order.pk)).status_code,404)
        for marker in (ean(41),ean(801),"Tube-","Buyer-"):
            self.assertNotIn(marker,foreign.content.decode())
        self.owner.groups.clear()
        revoked=self.client.get(self.url,dict(fields,sku_order=self.order.pk))
        self.assertEqual(revoked.status_code,403)
        self.assertNotIn(ean(41),revoked.content.decode())

    def test_blank_correction_never_recovers_another_buyers_packaging_or_barcodes(self):
        self.step("design",**dict(self.facts(41),paper="",customer_part="",code="",carton_code=""))
        result=self.client.get(self.url,dict(self.filters,page=2,sku_order_page=3,sku_order=self.order.pk))
        self.assertEqual(result.status_code,200)
        facts=dict(result.context["sku_lookup"]["facts"])
        for label in ("客户货号","纸管、圆片及包装","单件条码","外箱条码"):
            self.assertEqual(facts[label],"")
        for token in ("Tube-","Part-",ean(41),ean(42),ean(801),ean(5041),ean(5042),ean(5801)):
            self.assertNotIn(token,result.content.decode())

    def test_repeat_helper_separates_identical_labels_by_confirmed_customer_record(self):
        def bind(order,customer):
            order.steps.create(actor=order.owner,kind="lead",details={"buyer_record":customer.pk})
        def design(order,n):
            order.steps.create(actor=order.owner,kind="design",details=self.facts(n))
        def candidates():
            return previous_packing(self.owner,current)
        same=Customer.objects.create(display_name="Buyer-A")
        different=Customer.objects.create(display_name="Buyer-A")
        for customer in (same,different):
            OwnerCustomerProfile.objects.create(customer=customer,owner=self.owner)
        current=self.order_for(901,self.owner,"Buyer-A")
        bind(current,same)
        historical=self.order_for(902,self.owner,"Buyer-A")
        bind(historical,same)
        design(historical,902)
        other=self.order_for(903,self.owner,"Buyer-A")
        bind(other,different)
        design(other,903)
        design(self.foreign,904)
        self.assertEqual(candidates(),[{"number":historical.number,"item":self.product.sku,
                          "paper":"Tube-902","printing":"Mark-902","units":"12"}])
        # Rebinding must never make a previous identity's design eligible under a later binding.
        bind(other,same)
        self.assertEqual([item["number"] for item in candidates()],[historical.number])
        bind(historical,different)
        self.assertEqual(candidates(),[])
        self.assertEqual(previous_packing(self.other_owner,current),[])
