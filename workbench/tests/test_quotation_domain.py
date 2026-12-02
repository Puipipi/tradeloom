from datetime import timedelta
from types import ModuleType
from unittest.mock import Mock
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from workbench.models import Customer, CustomerERPIdentity, CustomerEvent, CustomerAlias
from workbench.tests.test_customer_knowledge import CustomerFixtureMixin
from workbench.quotation import service
from workbench.quotation.erp import handoff
from workbench.quotation.pricing import QuoteError, normalized_reply


RULE = {"approved": True, "currency":"CNY","cny_per_currency":{},"margin":"0.2",
        "unit_precision":4,"sample_policy":"included","erp":{"product":"缎带","company":"Example","item_code":"RIBBON"}}
REPLY = {"supplier":"Vendor A","source":"供应商书面回复，人民币每米2元","mode":"dye","currency":"CNY",
         "unit":"m","unit_price":"2","min_quantity":"0","moq_per_color":"1000","sample_fee":"0",
         "freight":"0","tax_basis":"included","lead_time":"15天","sample_terms":"免样费"}


@override_settings(TRADELOOM_QUOTE_RULES={"local":RULE},TRADELOOM_ERPNEXT_INSTANCE_ID="s1")
class QuotationTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(display_name="Buyer")
        self.rev = service.create("owner",{"customer_id":self.customer.pk,"product":"缎带","specification":"25毫米红色",
                "inquiry":"25毫米红色缎带，三千码和一万码各报一下，圣诞礼盒用，能不能按色号做？"})

    def change(self, action, **data):
        self.rev = service.change("owner",self.rev.quote_id,{"expected_revision":self.rev.number,"action":action,"reason":"书面核实",**data})
        return self.rev

    def calculate(self):
        reply_id = self.rev.snapshot["replies"][-1]["id"]
        return self.change("price",rule_id="local",valid_until=str(timezone.localdate()+timedelta(days=30)),
                reply_by_quantity={n:reply_id for n in self.rev.snapshot["quantities"]})

    def test_pricing_revision_and_external_allowlist(self):
        self.assertEqual(self.rev.snapshot["quantities"],["3000","10000"])
        self.assertIn("如需染色",service.rfq(self.rev.snapshot)["questions"][-1])
        self.change("revise",mode="dye",color_code="P-123")
        self.change("reply",reply=REPLY)
        self.assertEqual(self.rev.snapshot["replies"][0]["price_per_quote_unit"],"1.82880000")
        self.calculate()
        first = self.rev
        draft = service.customer_draft(first)
        self.assertEqual(draft["tiers"][0]["total"],"6858.0000")
        self.assertNotIn("Vendor",str(draft))
        self.assertNotIn("reply_id",str(draft))
        self.change("confirm")
        CustomerERPIdentity.objects.create(customer=self.customer,instance="s1",name="CUST-1")
        args = dict(revision=str(self.rev.number),quantity="3000",company="Example",item_code="RIBBON")
        payload = handoff(self.rev,args)
        self.assertEqual(payload,handoff(self.rev,args))
        self.assertEqual(payload["payload"]["items"],[{"item_code":"RIBBON","qty":"3000","rate":"2.2860","uom":"Yard"}])
        self.change("revise",quantities=[3000,8000])
        self.assertEqual([t["quantity"] for t in self.rev.snapshot["pricing"]["tiers"]],["3000"])
        with self.assertRaises(QuoteError):
            service.customer_draft(self.rev)
        self.change("reply",reply={**REPLY,"applies_to":[8000]})
        self.change("price",rule_id="local",valid_until=draft["valid_until"],
                    reply_by_quantity={"8000":self.rev.snapshot["replies"][-1]["id"]})
        self.assertEqual(self.rev.snapshot["pricing"]["tiers"][0],first.snapshot["pricing"]["tiers"][0])
        first.refresh_from_db()
        self.assertEqual(first.snapshot["quantities"],["3000","10000"])
        with self.assertRaises(QuoteError):
            service.change("owner",self.rev.quote_id,{"expected_revision":first.number})
        with self.assertRaises(QuoteError):
            service.latest("other",self.rev.quote_id)

    def test_shared_units_and_direct_stock(self):
        row = service.create("owner", {"customer_id":self.customer.pk,
            "inquiry":"25毫米红色缎带，三千和一万码各报一下，圣诞礼盒用，能不能按色号做？"})
        self.assertEqual(row.snapshot["quantities"], ["3000","10000"])
        self.assertEqual([row.snapshot[k] for k in ("product","specification","use")],["缎带","25毫米红色","圣诞礼盒"])
        self.assertEqual(service.inferred_quantities("门幅1米，采购200米"),[("200","米")])
        self.change("revise", mode="stock")
        config = {**RULE,"sku_floor":{"sku":"R","market":"US","product":"缎带","unit":"yd",
                  "specification":"25毫米红色","quote_units_per_sku":"100"},
                  "stock_terms":{**REPLY,"available":"10000","public_sample_terms":"可提供色卡"}}
        store = ModuleType("workbench.sku.store")
        store.snapshot = Mock(return_value={"rows":[{"sku":"R","market":"US","landed_cost":200,"status":"可算","active":True}]})
        with self.settings(TRADELOOM_QUOTE_RULES={"stock":config}), patch.dict("sys.modules",{"workbench.sku.store":store}):
            self.change("price",rule_id="stock",valid_until=str(timezone.localdate()),reply_by_quantity={"3000":"stock_sku","10000":"stock_sku"})
        self.assertFalse(self.rev.snapshot["replies"])
        tiers = service.customer_draft(self.rev)["tiers"]
        self.assertEqual(tiers[0]["unit_price"],"2.5000")
        self.assertEqual(tiers[0]["sample_terms"],"可提供色卡")
        self.assertNotIn("margin_percent",tiers[0])
        self.assertEqual(self.rev.snapshot["pricing"]["tiers"][0]["margin_percent"],"20.0000")

    def test_order_requires_matching_confirmed_customer_evidence(self):
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply=REPLY)
        self.calculate()
        self.change("confirm")
        def order(customer):
            alias = CustomerAlias.objects.create(customer=customer,raw_text=customer.display_name,
                       normalized_text=customer.pk,decision="confirmed")
            candidate = CustomerFixtureMixin.create_candidate(self,customer.display_name)
            return CustomerEvent.objects.create(customer=customer,alias=alias,source_candidate=candidate,
                       event_type="order",occurred_on=timezone.localdate(),dedupe_key=candidate.pk)
        other_order = order(Customer.objects.create(display_name="Other"))
        with self.assertRaises(QuoteError):
            self.change("order",order_event_id=other_order.pk)
        with self.assertRaises(QuoteError):
            self.change("buyer_confirm",buyer_confirmation_reference="未发送")
        self.change("sent",sent_reference="邮件 ID-1")
        self.change("buyer_confirm",buyer_confirmation_reference="买方邮件 ID-2")
        self.change("sample",sample_reference="样品快递回执 A123")
        actual = order(self.customer)
        document=actual.source_candidate.typed_payload["fields"]["document_reference"][0]["value"]
        with self.assertRaises(QuoteError):
            self.change("order",order_event_id=actual.pk,order_quantity="3000",order_document_reference=document)
        self.change("order",order_event_id=actual.pk,order_document_reference=document,order_quantity="3000",
                    order_review_reference="D1 手核",order_review_reason="已核实本报价缎带 3000 码与单据对应")
        self.assertEqual(self.rev.snapshot["order_event_id"],actual.pk)
        with self.assertRaises(QuoteError):
            self.change("revise",quantities=[8000])

    def test_line_attribution_mismatch_reuse_and_independent_lines(self):
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply=REPLY)
        self.calculate()
        self.change("confirm")
        quote1 = self.rev
        self.rev = service.create("owner",{"customer_id":self.customer.pk,"inquiry":"缎带3000码",
             "product":"缎带","specification":"25毫米红色","mode":"dye","color_code":"P-1"})
        self.change("reply",reply=REPLY)
        self.calculate()
        self.change("confirm")
        quote2 = self.rev
        candidate = CustomerFixtureMixin.create_candidate(self,self.customer.display_name,reference="SO-88")
        alias = CustomerAlias.objects.create(customer=self.customer,raw_text="Buyer",normalized_text="buyer",decision="confirmed")
        line = {"sku":"RIBBON","quantity":"3000","unit":"yd"}
        event = CustomerEvent.objects.create(customer=self.customer,alias=alias,source_candidate=candidate,event_type="order",
               occurred_on=timezone.localdate(),dedupe_key=candidate.pk,payload={"lines":[
               {**line,"line_id":"1"},{**line,"line_id":"2","quote_id":quote2.quote_id},
               {**line,"line_id":"3","sku":"WRONG"}]})
        args = dict(order_event_id=event.pk,order_document_reference="SO-88",order_quantity="3000",
                    order_review_reference="signed PO",order_review_reason="对照订单行和买方邮件")
        self.rev = quote1
        for incorrect in ("2","3","99"):
            with self.assertRaises(QuoteError):
                self.change("order",order_line_id=incorrect,**args)
        self.change("order",order_line_id="1",**args)
        self.rev = quote2
        with self.assertRaisesMessage(QuoteError,"已关联"):
            self.change("order",order_line_id="1",**args)
        self.change("order",order_line_id="2",**args)
        self.assertEqual(self.rev.snapshot["order_link"]["line_id"],"2")

    def test_trial_scope_and_abandonment(self):
        source = ModuleType("workbench.market_assistant.service")
        scope = {"market_trial_id":"t1","market_sku":"R","market_country":"FR",
                 "market_candidate_id":"c1","market_search_key":"s1"}
        source.quote_context = Mock(return_value=scope)
        data = {"customer_id":self.customer.pk,"inquiry":"25毫米缎带，3000码",
                "market_trial_id":"t1","market_sku":"R","market_candidate_id":"c1","market_country":"DE"}
        with patch.dict("sys.modules",{"workbench.market_assistant.service":source}):
            self.rev = service.create("owner",data)
        source.quote_context.assert_called_once_with("owner","t1","R","c1")
        self.change("revise",market_country="DE",quantities=[8000])
        self.assertEqual(self.rev.snapshot["market_context"],scope)
        self.assertEqual(self.rev.snapshot["market_country"],"FR")
        self.change("abandon",abandon_reference="买方书面取消")
        with self.assertRaises(QuoteError):
            self.change("revise",quantities=[10000])

    def test_erp_sample_charge_and_product_mapping(self):
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply={**REPLY,"sample_fee":"50"})
        rule = {**RULE,"sample_policy":"separate","erp":{"product":"缎带","company":"AC","item_code":"R","sample_item_code":"SAMPLE"}}
        with self.settings(TRADELOOM_QUOTE_RULES={"local":rule}):
            self.calculate()
        self.change("confirm")
        CustomerERPIdentity.objects.create(customer=self.customer,instance="s1",name="CUST")
        query=dict(revision=str(self.rev.number),quantity="3000",company="AC",item_code="R")
        self.assertEqual(handoff(self.rev,query)["payload"]["items"][1],
                         {"item_code":"SAMPLE","qty":"1","rate":"50.00","uom":"Nos"})
        for mismatch in ({"company":"Other"},{"item_code":"OTHER"},{"sample_item_code":"NOT-APPROVED"}):
            with self.assertRaises(QuoteError):
                handoff(self.rev,{**query,**mismatch})

    def test_partial_and_dated_basis(self):
        today = timezone.localdate()
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply={**REPLY,"valid_until":str(today)})
        pick = {"3000":self.rev.snapshot["replies"][-1]["id"]}
        with self.assertRaisesMessage(QuoteError,"成本依据"):
            self.change("price",rule_id="local",valid_until=str(today+timedelta(days=1)),reply_by_quantity=pick)
        self.change("price",rule_id="local",valid_until=str(today),reply_by_quantity=pick)
        self.assertEqual(service.public_data(self.rev)["pending_quantities"],["10000"])
        with self.assertRaises(QuoteError):
            self.change("confirm")
        with self.assertRaises(QuoteError):
            self.change("reply",reply={**REPLY,"valid_until":str(today),"extension_until":str(today+timedelta(days=4))})
        self.change("reply",reply={**REPLY,"valid_until":str(today),"extension_until":str(today+timedelta(days=4)),
                                   "extension_reference":"供应商确认 P1"})
        reply_id=self.rev.snapshot["replies"][-1]["id"]
        self.change("price",rule_id="local",valid_until=str(today+timedelta(days=3)),
                    reply_by_quantity={q:reply_id for q in ("3000","10000")})
        self.change("confirm")
        with patch("workbench.quotation.pricing.timezone.localdate",return_value=today+timedelta(days=5)):
            with self.assertRaises(QuoteError):
                self.change("sent",sent_reference="after expiration")

    def test_inferred_spec_requires_review(self):
        self.rev = service.create("owner",{"customer_id":self.customer.pk,"inquiry":"包装盒19毫米，不要20毫米，25毫米红色缎带，三千码"})
        self.assertEqual(self.rev.snapshot["specification"],"25毫米红色")
        self.assertFalse(self.rev.snapshot["specification_reviewed"])
        self.change("revise",mode="stock")
        with self.assertRaisesMessage(QuoteError,"先确认规格"):
            self.change("price",rule_id="local",valid_until=str(timezone.localdate()),reply_by_quantity={"3000":"stock_sku"})
        self.change("revise",specification="25毫米红色")
        self.assertTrue(self.rev.snapshot["specification_reviewed"])

    def test_sku_catalog_and_unreviewed_hs_blockers(self):
        from workbench.quotation.sku import cost_floor
        state = self.rev.snapshot
        config = {"sku":"R","market":"US","product":"缎带","unit":"yd",
                  "specification":"25毫米红色","quote_units_per_sku":"100"}
        row = {"sku":"R","market":"US","landed_cost":200,"status":"可算","active":True,
               "size":"19mm","duty_hs":"5806","duty_hs_from_suggest":True}
        store = ModuleType("workbench.sku.store")
        store.snapshot = Mock(return_value={"rows":[row]})
        with patch.dict("sys.modules",{"workbench.sku.store":store}):
            with self.assertRaisesMessage(QuoteError,"目录 SKU 尺寸"):
                cost_floor(state,config)
            row["size"]="25mm"
            with self.assertRaisesMessage(QuoteError,"建议编码"):
                cost_floor(state,config)
            _, evidence = cost_floor(state,{**config,"reviewed_duty_hs":"5806"})
            self.assertTrue(evidence["duty_hs_from_suggest"])
            self.assertEqual(evidence["duty_hs_reviewed"],"5806")

    def test_unknown_terms_and_moq(self):
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply={**REPLY,"tax_basis":"unknown"})
        with self.assertRaisesMessage(QuoteError,"尚未核实"):
            self.calculate()
        self.change("reply",reply={**REPLY,"moq_per_color":"3000"})
        with self.assertRaisesMessage(QuoteError,"低于"):
            self.calculate()
        with self.assertRaises(QuoteError):
            normalized_reply({**REPLY,"unit":"pc"},"yd")
        with self.assertRaises(QuoteError):
            self.change("order",order_event_id="never-bound")

    def test_different_tier_costs_fx_and_tax(self):
        self.change("revise",mode="dye",color_code="P-1")
        self.change("reply",reply={**REPLY,"unit":"yd","currency":"USD","tax_basis":"excluded","tax_rate":".10",
                                   "unit_price":"1","freight":"300","applies_to":[3000]})
        self.change("reply",reply={**REPLY,"unit":"yd","currency":"USD","unit_price":"0.8","applies_to":[10000]})
        with self.settings(TRADELOOM_QUOTE_RULES={"local":{**RULE,"margin":"0","cny_per_currency":{"USD":"7"}}}):
            result=self.change("price",rule_id="local",valid_until=str(timezone.localdate()),
                        reply_by_quantity=dict(zip(["3000","10000"],[r["id"] for r in self.rev.snapshot["replies"]])))
        self.assertEqual([t["unit_price"] for t in result.snapshot["pricing"]["tiers"]],["8.4000","5.6000"])

    @override_settings(ROOT_URLCONF="workbench.quotation.urls")
    def test_html_and_api(self):
        with patch("workbench.quotation.urls.actor",return_value="owner"):
            self.assertContains(self.client.get("/"),"建立报价")
            self.assertContains(self.client.get(f"/{self.rev.quote_id}/"),"供应商回复对比")
            self.assertEqual(self.client.get("/api/").json()["quotes"][0]["quote_id"],self.rev.quote_id)
            self.assertEqual(self.client.get(f"/api/{self.rev.quote_id}/customer/").status_code,409)
