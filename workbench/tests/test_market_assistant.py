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
