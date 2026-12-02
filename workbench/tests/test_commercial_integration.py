from datetime import timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from django.test import LiveServerTestCase, override_settings
from django.utils import timezone
from workbench.tests.test_erpnext_draft_api import DraftClient
from workbench.models import CustomerERPIdentity, Customer, Product, ProductRevision, ProspectSearch, SkuDutyRate, SkuTradeSnapshot, Task


@override_settings(TRADELOOM_ERPNEXT_INSTANCE_ID="test-instance", TRADELOOM_QUOTE_RULES={"synthetic":{
    "approved": True,"currency":"CNY","cny_per_currency":{},"margin":"0.2","unit_precision":4,
    "sample_policy":"included", "erp":{"company":"Example Company","item_code":"BOW","product":"BOW"}
}}, ALLOWED_HOSTS=["localhost", "127.0.0.1", "192.168.100.9", "testserver"])
class CommercialIntegrationTests(LiveServerTestCase):
    def test_rendered_assets_and_ledger_tab_controls(self):
        from html.parser import HTMLParser
        from urllib.parse import urlsplit
        from django.contrib.staticfiles import finders
        from django.test import Client

        class Markup(HTMLParser):
            def __init__(self):
                super().__init__()
                self.elements = []

            def handle_starttag(self, tag, attrs):
                self.elements.append((tag,dict(attrs)))

        key = "8" * 64
        self.enterContext(patch.dict(os.environ, TRADELOOM_NATIVE_BRIDGE_KEY=key))
        client = Client(HTTP_X_TRADELOOM_NATIVE_BRIDGE=key)
        buyer = Customer.objects.create(display_name="UI fixture")
        trial = client.post("/market-assistant/api/", {"country":"US","skus":["BOW"],"cohort":"UI","mode":"retailer"},content_type="application/json").json()["id"]
        quote = client.post("/quotes/api/", {"customer_id":buyer.pk,"product":"BOW","inquiry":"100 pieces","quantities":[100],"unit":"pc","mode":"stock"},content_type="application/json").json()["quote_id"]
        ledger = "/market-assistant/ledger/"
        for url in [ledger,"/market-assistant/",f"/market-assistant/{trial}/","/quotes/",f"/quotes/{quote}/"]:
            page = client.get(url)
            self.assertEqual(page.status_code,200,url)
            dom = Markup()
            dom.feed(page.content.decode())
            assets = [urlsplit(attrs[key]).path for tag,attrs in dom.elements
                      for key in ["href" if tag == "link" else "src"]
                      if tag in ("link","script") and key in attrs]
            self.assertTrue(assets,url)
            for asset in assets:
                self.assertTrue(asset.startswith("/static/"),asset)
                self.assertTrue(finders.find(asset.removeprefix("/static/")),f"{url} references {asset}")
            if url == ledger:
                ids = {attrs["id"]:attrs for _,attrs in dom.elements if "id" in attrs}
                tabs = [attrs for _,attrs in dom.elements if attrs.get("role") == "tab"]
                self.assertEqual([t["data-pd-tab"] for t in tabs],["sku","trade","advice"])
                for tab in tabs:
                    panel = ids[tab["aria-controls"]]
                    self.assertEqual((panel["role"],panel["aria-labelledby"]),("tabpanel",tab["id"]))
                script = Path(__file__).parent / "js" / "test_commercial_tabs.mjs"
                run = subprocess.run(["node",str(script)],input=json.dumps([a for _,a in dom.elements]),
                                     text=True,capture_output=True,timeout=15)
                self.assertEqual(run.returncode,0,run.stderr)

    def test_normal_roles_use_real_ledger_and_scoped_discovery(self):
        key = "7" * 64
        self.enterContext(patch.dict(os.environ, TRADELOOM_NATIVE_BRIDGE_KEY=key))
        ui = hmac.new(key.encode(), b"commercial-workspace-ui-v1", hashlib.sha256).hexdigest()
        headers = {"HTTP_X_TRADELOOM_COMMERCIAL_UI": ui}
        ledger = "/market-assistant/ledger/"
        self.assertEqual(self.client.get(ledger).status_code,403)
        self.assertContains(self.client.get(ledger, **headers), "SKU 成本台账")
        def write(path, payload):
            result = self.client.post(ledger + "api/sku/" + path, payload, content_type="application/json", **headers)
            self.assertEqual(result.status_code, 200, result.content[:500])
        write("catalog/push", {"items":[{"sku":"BOW","name":"Ribbon bow"}]})
        write("settings", {"settings":{"market":"US","fx_mode":"manual","fx":7}})
        write("rows", {"patch":{"BOW":{"price":10,"cost_cny":15,"freight_cny":2,"hs_code":"630790"}}})
        SkuDutyRate.objects.create(market="US",hs_prefix="630790",base_rate=0,extra_rate=0)
        now = timezone.now()
        task = Task.objects.create(title="Synthetic assortment",mode="csv",status="confirmed",created_at=now,updated_at=now)
        product = Product.objects.create(task=task,position=1,sku="BOW",name="Ribbon bow",created_at=now,updated_at=now)
        ProductRevision.objects.create(product=product,version=1,status="confirmed",snapshot={"moq":3000,"moq_unit":"pc"})
        for year, dollars in [(2023,100),(2024,120)]:
            SkuTradeSnapshot.objects.create(hs6="630790",reporter_code=842,period=year,primary_value=dollars)
        buyer = Customer.objects.create(display_name="Synthetic Ribbon Shop")
        root = Path(__file__).resolve().parents[2]
        env = dict(os.environ, TRADELOOM_DJANGO_PORT=str(self.server_thread.port), TRADELOOM_DSH_BIND_PORT="3088")
        run = subprocess.run(["node",str(root / "packages/tradeloom-shell/tests/commercial-django-fixture.mjs"),buyer.pk, str(timezone.localdate()+timedelta(days=30))],
                             cwd=root, env=env, capture_output=True, text=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)
        if env.get("TRADELOOM_TEST_DSH_MODULES"):
            packaged = subprocess.run(["node","--test","packages/tradeloom-shell/tests/commercial-packaged.test.mjs"],
                cwd=root,env=env,capture_output=True,text=True,encoding="utf8",timeout=40)
            self.assertEqual(packaged.returncode,0, packaged.stdout + packaged.stderr)
        receipt = json.loads(run.stdout)
        CustomerERPIdentity.objects.create(customer=buyer, instance="test-instance", name="CUST-001")
        confirm = self.client.post("/quotes/api/" + receipt["quote"] + "/", {
            "expected_revision":receipt["revision"],"reason":"Staff review","action":"confirm"
        }, content_type="application/json", **headers)
        self.assertEqual(confirm.status_code,201,confirm.content)
        erp = DraftClient()
        erp.on_create = lambda: erp.create_result["data"].update(erp.create_calls[-1])
        with patch("workbench.erpnext.api._client_from_settings",return_value=erp):
            issued = subprocess.run(["node",str(root / "packages/tradeloom-shell/tests/commercial-django-fixture.mjs"),
                "erp",receipt["quote"],str(confirm.json()["revision"])],cwd=root,env=env,capture_output=True,text=True,timeout=30)
        self.assertEqual(issued.returncode,0,issued.stderr)
        self.assertEqual(len(erp.create_calls),1)
        self.assertEqual(erp.create_calls[0]["items"][0]["item_code"],"BOW")
        original = json.loads(issued.stdout)
        quote_url = "/quotes/api/" + receipt["quote"] + "/"
        previous = confirm.json()
        initial_tier = previous["pricing"]["tiers"][0]
        def change(action, **data):
            nonlocal previous
            response = self.client.post(quote_url, {"action":action,"expected_revision":previous["revision"],
                "reason":"Written supplier discount for the larger tier",**data}, content_type="application/json", **headers)
            self.assertEqual(response.status_code,201,response.content)
            previous = response.json()
        change("reply", reply={**previous["replies"][0],"source":"Updated written price for 10000 pieces",
                               "unit_price":"10","applies_to":[10000]})
        change("price",rule_id="synthetic",valid_until=previous["pricing"]["valid_until"],
               reply_by_quantity={"3000":"retain","10000":previous["replies"][-1]["id"]})
        change("confirm")
        self.assertEqual(previous["pricing"]["tiers"][0],initial_tier)
        with patch("workbench.erpnext.api._client_from_settings",return_value=erp):
            updated = subprocess.run(["node",str(root / "packages/tradeloom-shell/tests/commercial-django-fixture.mjs"),
                "erp-update",receipt["quote"],str(previous["revision"]),original["operation_id"],original["remote_modified"]],
                cwd=root,env=env,capture_output=True,text=True,timeout=30)
        self.assertEqual(updated.returncode,0,updated.stderr)
        result = json.loads(updated.stdout)
        self.assertEqual(result["target_operation_id"],original["operation_id"])
        self.assertNotEqual(result["operation_id"],original["operation_id"])
        self.assertEqual(result["remote_name"],original["remote_name"])
        self.assertEqual(len(erp.update_calls),1)
        name, changed, expected_modified = erp.update_calls[0]
        self.assertEqual((name,expected_modified),(original["remote_name"],original["remote_modified"]))
        self.assertEqual(str(changed["items"][0]["qty"]),"10000")
        from decimal import Decimal
        self.assertEqual(Decimal(str(changed["items"][0]["rate"])),Decimal("12.5"))
        search = ProspectSearch.objects.get(criteria=receipt["search"])
        self.assertEqual(search.site["market_trial_id"], receipt["trial"])
        page = "/customers/discover?search=" + search.criteria
        self.assertEqual(self.client.get(page).status_code,403)
        self.assertEqual(self.client.get(page, **headers).status_code,200)
        with patch("workbench.prospecting.views.service.advance") as advance, patch("workbench.prospecting.views.service.start") as start:
            result = self.client.post(page, {"action":"continue"}, **headers)
            self.assertEqual(result.status_code,302)
            advance.assert_called_once_with(search.pk)
            start.assert_not_called()
