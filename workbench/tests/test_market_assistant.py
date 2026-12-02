from unittest.mock import patch
from django.test import TestCase, override_settings
from django.urls import include, path
from django.utils import timezone
from workbench.models import Customer, Product, ProductRevision, Task
from workbench.market_assistant.models import MarketOutcome
from workbench.market_assistant.analysis import compare

urlpatterns = [path("market-assistant/", include("workbench.market_assistant.urls"))]


@override_settings(ROOT_URLCONF=__name__)
class MarketAssistantTest(TestCase):
    def setUp(self):
        self.actor = patch("workbench.market_assistant.views.actor",return_value="staff:A")
        self.actor_mock = self.actor.start()
        self.addCleanup(self.actor.stop)
        self.buyer = Customer.objects.create(display_name="Ribbon buyer")
        self.catalog = patch("workbench.market_assistant.analysis.catalog_rows",return_value=[])
        self.ledger = self.catalog.start()
        self.addCleanup(self.catalog.stop)
        self.url = "/market-assistant/api/"
        self.input = dict(country="US", skus=["ROLL","BOW"], cohort="Spring", mode="retailer")

    def create_trial(self):
        response = self.client.post(self.url,self.input,content_type="application/json")
        self.assertEqual(response.status_code,201,response.content)
        return response.json()

    def post_outcome(self, pk, **kw):
        data = dict(customer_id=self.buyer.pk,sku="BOW",stage="inquiry",occurred_on=timezone.localdate().isoformat(),
                    source_type="operator",evidence="客户确认邮件 47")
        return self.client.post(f"{self.url}{pk}/outcomes/",dict(data,**kw),content_type="application/json")

    def test_web_and_unknown_and_scope(self):
        trial = self.create_trial()
        self.assertIsNone(trial["analysis"]["selected"])
        pk = trial["id"]
        self.assertContains(self.client.get("/market-assistant/"),"生成试单建议")
        self.assertContains(self.client.get(f"/market-assistant/{pk}/"),"买家简报")
        self.assertEqual(self.post_outcome(pk).status_code,200)
        self.post_outcome(pk)
        self.assertEqual(MarketOutcome.objects.count(),1)
        payload = self.post_outcome(pk,evidence="询盘邮件 48").json()
        bow = payload["performance"][1]
        self.assertEqual(bow["buyers"],1)
        self.assertEqual(bow["stages"][0]["observed"],1)
        self.assertEqual(bow["stages"][3]["unknown"],1)
        self.assertEqual(self.post_outcome(pk, stage="abandoned").status_code,400)
        self.assertEqual(self.post_outcome(pk, stage="abandoned", reason="起订量过高").status_code,200)
        self.assertEqual(self.post_outcome(pk, sku="OTHER").status_code,400)
        self.assertEqual(self.post_outcome(pk, occurred_on="2000-01-01").status_code,400)
        self.assertEqual(self.post_outcome(pk, source_type="customer_event", evidence="missing").status_code,400)
        self.actor_mock.return_value="staff:B"
        self.assertEqual(self.client.get(self.url+pk+"/").status_code,404)
        self.assertEqual(self.client.get(self.url).json()["trials"],[])

    def test_comparison_with_real_local_cohort_evidence(self):
        trial = self.create_trial()
        self.post_outcome(trial["id"])
        now = timezone.now()
        task = Task.objects.create(title="本地目录",mode="csv",status="confirmed",created_at=now,updated_at=now)
        product = Product.objects.create(task=task,position=1,sku="BOW",name="成品蝴蝶结",created_at=now,updated_at=now)
        ProductRevision.objects.create(product=product,version=1,status="confirmed",snapshot={"moq":20,"moq_unit":"个"})
        self.ledger.return_value=[dict(sku="BOW",cost_cny=8,market="US",margin=.25,status="可算",hs_code="630790")]
        with patch("workbench.market_assistant.analysis.imports",return_value=[
            dict(year=2023,usd=100),dict(year=2024,usd=120)]):
            result = self.create_trial()["analysis"]
            self.assertEqual(result["selected"],"BOW")
            self.assertEqual(result["products"][1]["trend_pct"],20)
            self.assertEqual(result["products"][1]["buyers"],1)
            other = compare("GB",["BOW"],"Other","retailer","staff:A")
            self.assertIsNone(other["products"][0]["margin"])
            self.assertIsNone(other["selected"])

    def test_two_viable_products_and_new_market(self):
        now = timezone.now()
        task = Task.objects.create(title="目录",mode="csv",status="confirmed",created_at=now,updated_at=now)
        for sku in self.input["skus"]:
            product = Product.objects.create(task=task,position=1,sku=sku,name=sku,created_at=now,updated_at=now)
            ProductRevision.objects.create(product=product,version=1,status="confirmed",snapshot={"moq":50,"moq_unit":"件"})
        self.ledger.return_value = [
            dict(sku="ROLL",cost_cny=4,market="US",margin=.20,status="可算"),
            dict(sku="BOW",cost_cny=5,market="US",margin=.30,status="可算")]
        trial = self.create_trial()
        self.assertEqual(trial["analysis"]["selected"],"BOW")
        self.assertIn("尚无当地询盘",trial["analysis"]["reason"])
        self.post_outcome(trial["id"],sku="ROLL")
        self.post_outcome(trial["id"],sku="BOW")
        self.post_outcome(trial["id"],sku="BOW",customer_id=Customer.objects.create(display_name="Second buyer").pk)
        supported = self.create_trial()["analysis"]
        self.assertEqual(supported["selected"],"BOW")
        self.assertEqual([p["buyers"] for p in supported["products"]],[1,2])
        self.ledger.return_value[0]["margin"] = .40
        self.assertIsNone(self.create_trial()["analysis"]["selected"])
from importlib.util import find_spec
from unittest import skipUnless

if find_spec("workbench.quotation"):
    urlpatterns.append(path("quotes/", include("workbench.quotation.urls")))


@skipUnless(find_spec("workbench.quotation") and find_spec("workbench.prospecting"), "requires assembled quote and discovery domains")
@override_settings(ROOT_URLCONF=__name__)
class MarketLinkedPathTest(TestCase):
    def test_search_candidate_verified_quote_receipts_and_false_attribution(self):
        from workbench.models import CustomerAlias, CustomerEvent, ProspectCompany, ProspectSearch
        from workbench.quotation import service
        from workbench.tests.test_customer_knowledge import CustomerFixtureMixin
        from workbench.market_assistant.service import quote_context
        from urllib.parse import urlsplit, parse_qs
        buyer = Customer.objects.create(display_name="Real Buyer")
        key = "1" * 64
        from unittest.mock import patch
        from django.test import Client
        import os, hashlib, hmac
        client = Client(HTTP_X_TRADELOOM_COMMERCIAL_UI=hmac.new(key.encode(),b"commercial-workspace-ui-v1",hashlib.sha256).hexdigest())
        today = timezone.localdate()
        with patch.dict(os.environ, {"TRADELOOM_NATIVE_BRIDGE_KEY":key}):
            r = client.post("/market-assistant/api/",dict(country="US",cohort="Spring",skus=["ROLL","BOW"],mode="retailer",followup_days=15),
                            content_type="application/json")
            self.assertEqual(r.status_code,201,r.content)
            trial = r.json()["id"]
            for sku in ("ROLL","BOW"):
                r = client.post(f"/market-assistant/api/{trial}/discover/",dict(sku=sku),content_type="application/json")
                self.assertEqual(r.status_code,200,r.content)
            search = ProspectSearch.objects.get(site__market_sku="BOW")
            prospect = ProspectCompany.objects.create(search=search,identity="shop",name="Shop",evidence=[{"url":"https://shop.invalid/bows","kind":"product","quote":"Bows"}])
            with self.assertRaises(ValueError):
                quote_context("personal-workspace",trial,"ROLL",prospect.pk)
            url = client.get(f"/market-assistant/api/{trial}/").json()["candidates"][0]["quote_url"]
            prefill = client.get(url)
            self.assertEqual(prefill.status_code,302)
            context = {k:v[0] for k,v in parse_qs(urlsplit(prefill.url).query).items()}
            quote = dict(customer_id=buyer.pk,inquiry="25毫米红色缎带，3000码",product="BOW",specification="25毫米红色",mode="dye",color_code="P-1",**context)
            r = client.post("/quotes/api/",quote,content_type="application/json")
            self.assertEqual(r.status_code,201,r.content)
            from workbench.quotation.models import Quotation
            attached = Quotation.objects.get(customer=buyer)
            owner = attached.owner
            rev = attached.revisions.get()
            service.create(owner,{k:v for k,v in quote.items() if k not in context})
            def progress():
                payload = client.get(f"/market-assistant/api/{trial}/").json()["performance"]
                self.assertEqual(payload[0]["buyers"],0)
                return payload[1]
            def stages():
                return {s["stage"]:s["observed"] for s in progress()["stages"]}
            def change(action, **args):
                nonlocal rev
                rev = service.change(owner, attached.pk, dict(expected_revision=rev.number,action=action,reason="买方书面记录",**args))
            self.assertEqual(stages()["inquiry"],1)
            self.assertEqual(len(progress()["evidence"]),1)
            reply=dict(supplier="Vendor",source="回复001",mode="dye",currency="CNY",unit="yd",unit_price="2",min_quantity="10",
                       moq_per_color="10",sample_fee="0",freight="0",tax_basis="included",lead_time="15天",sample_terms="免样费")
            change("reply",reply=reply)
            with self.settings(TRADELOOM_QUOTE_RULES={"local":{"approved":True,"currency":"CNY","cny_per_currency":{},
                    "margin":"0.2","unit_precision":4,"sample_policy":"included"}}):
                change("price",rule_id="local",valid_until=today.isoformat(),reply_by_quantity={"3000":rev.snapshot["replies"][0]["id"]})
            change("confirm")
            self.assertEqual(stages()["quoted"],0)
            self.assertEqual(stages()["buyer_confirmed"],0)
            change("sent",sent_reference="Sent receipt 37")
            change("buyer_confirm",buyer_confirmation_reference="Buyer confirmation 20")
            change("sample",sample_reference="Sample tracking 12")
            alias = CustomerAlias.objects.create(customer=buyer,raw_text="Real Buyer",normalized_text=buyer.pk,decision="confirmed")
            candidate = CustomerFixtureMixin.create_candidate(self,buyer.display_name,"PO-TEST-BOW")
            event = CustomerEvent.objects.create(customer=buyer,alias=alias,source_candidate=candidate,
                event_type="order",occurred_on=today,payload=candidate.typed_payload,dedupe_key=candidate.pk)
            self.assertNotIn("country",event.payload)
            self.assertEqual(stages()["ordered"],0)
            change("order",order_event_id=event.pk,order_document_reference="PO-TEST-BOW",order_quantity="3000",
                   order_review_reference="客户对应订单邮件 7",order_review_reason="采购单的缎带规格及 3000 码与本版报价一致")
            self.assertEqual([stages()[s] for s in ("inquiry","quoted","sampled","ordered","buyer_confirmed")],[1]*5)
            self.assertEqual(progress()["buyers"],1)
            another = service.create(owner,quote)
            service.change(owner,another.quote_id,dict(expected_revision=1,action="abandon",reason="MOQ too high",abandon_reference="Buyer rejection 3"))
            self.assertEqual(stages()["abandoned"],1)
            fresh = CustomerFixtureMixin.create_candidate(self,buyer.display_name)
            inquiry = CustomerEvent.objects.create(customer=buyer,alias=alias,source_candidate=fresh,
                    event_type="inquiry",occurred_on=today,payload=fresh.typed_payload,dedupe_key=fresh.pk)
            report = dict(customer_id=buyer.pk,sku="ROLL",stage="inquiry",occurred_on=today.isoformat(),
                          source_type="customer_event",evidence=inquiry.pk)
            endpoint = f"/market-assistant/api/{trial}/outcomes/"
            self.assertEqual(client.post(endpoint,report,content_type="application/json").status_code,400)
            linked = client.post(endpoint,dict(report,reason="已复核原采购单，ROLL 属于本批次美国市场"),content_type="application/json")
            self.assertEqual(linked.status_code,200,linked.content)
            self.assertEqual(linked.json()["performance"][0]["buyers"],1)
            self.assertTrue(any(e["reason"] == "MOQ too high" for e in linked.json()["performance"][1]["evidence"]))
            bad = client.post("/market-assistant/api/",dict(country="US",skus=["BOW"],cohort="future",mode="retailer",
                evidence_start="2025-01-01",evidence_end="2099-01-01"),content_type="application/json")
            self.assertEqual(bad.status_code,400)
