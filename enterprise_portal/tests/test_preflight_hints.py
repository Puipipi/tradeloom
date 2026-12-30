"""Destination and process hints are prompts for review only."""
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_preflight import finish_hints


class PreflightHintTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("preflight-hints")
        self.client.force_login(self.owner)
        self.order = TradeOrder.objects.create(owner=self.owner, number="PF-01", customer="样例",
                                               currency="USD", market="UK", due=timezone.localdate())
        self.url = reverse("enterprise-trade-operations") + f"?order={self.order.pk}&tab=contract"

    def design(self, **changes):
        fields = dict(item="R1", name="样带", request="样例", spec="按卷包装", color="粉色",
                      qty=10, per_box=5, sample="样", revision=self.order.revision)
        response = self.client.post(self.url.replace("tab=contract", "tab=design"), {**fields, **changes})
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()

    def review(self, region, destination, wood="待确认"):
        response = self.client.post(self.url, dict(action="precheck", region=region, destination=destination,
                                                   wood=wood, revision=self.order.revision))
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        return self.client.get(self.url)

    def test_precheck_composite_materials_and_processed_packaging_stay_independent(self):
        self.design(name="wire-edged ribbon", critical_process="GLITTER + water-based ink",
                    paper="plywood crate with wooden pallet")
        page = self.client.get(self.url)
        self.assertContains(page, "铁丝边、亮片或闪粉、油墨、印花或烫金")
        self.assertContains(page, "区分散装闪粉和已固定在成品上的装饰")
        self.assertContains(page, "R1 · 包装文字涉及木材")
        self.assertContains(page, "是否另有实木部件")
        self.assertContains(page, "订单目的市场")
        self.assertFalse(page.context["precheck_form"]["region"].value())
        self.assertFalse(page.context["precheck_form"]["wood"].value())
        self.assertFalse(self.order.steps.filter(kind="precheck").exists())
        page = self.review("欧盟", "德国", "只用加工木材")
        self.assertContains(page, "请核实是否全部为加工木材")
        self.assertNotContains(page, "必须熏蒸")
        self.assertEqual(self.order.steps.last().details["missing"],
                         ["材质与化学品", "包装责任", "原产地与清关单证", "木质包装"])

    def test_precheck_english_boundaries_and_punctuation(self):
        def hints(**details):
            return dict(finish_hints({"R": SimpleNamespace(details=details)}))["R"]
        self.assertEqual(hints(name="pink shrink wrap, blueprint"), [])
        self.assertEqual(hints(spec="WIRED–EDGE sequins, inks / flocked"),
                         ["铁丝边", "亮片或闪粉", "油墨、印花或烫金", "植绒或贴合"])
        self.assertEqual(hints(paper="包装印花", critical_process="闪光粉、裱合"),
                         ["亮片或闪粉", "油墨、印花或烫金", "植绒或贴合"])

    def test_precheck_saved_market_distinguishes_northern_ireland_and_great_britain(self):
        self.design(paper="实木托盘和垫木")
        for region, destination, regime in (
            ("英国大不列颠", "England, UK", "UK"), ("英国大不列颠", "苏格兰", "UK"),
            ("英国大不列颠", "Wales", "UK"), ("欧盟", "EU / France", "EU"),
            ("欧盟", "Ireland", "EU"), ("北爱尔兰", "Northern Ireland, UK", "EU"),
            ("北爱尔兰", "英国北爱尔兰", "EU"), ("北爱尔兰", "Belfast", "EU"),
        ):
            with self.subTest(destination=destination):
                page = self.review(region, destination, "有实木")
                self.assertContains(page, "材质依据请核对 " + regime + " REACH")
                self.assertContains(page, "实木部件的处理与标识")
                self.assertNotContains(page, "核对地区与目的地可能不一致")
        self.assertFalse(self.order.steps.filter(kind="contract").exists())

    def test_precheck_ambiguous_mismatched_and_other_destinations_have_no_specific_verdict(self):
        self.design()
        for region, name, message in (
            ("英国大不列颠", "Northern Ireland", "核对地区与目的地可能不一致"),
            ("欧盟", "英国威尔士", "核对地区与目的地可能不一致"),
            ("北爱尔兰", "Republic of Ireland", "核对地区与目的地可能不一致"),
            ("英国大不列颠", "UK", "请区分大不列颠与北爱尔兰"),
            ("英国大不列颠", "United Kingdom", "请区分大不列颠与北爱尔兰"),
            ("英国大不列颠", "英国", "请区分大不列颠与北爱尔兰"),
            ("欧盟", "Germany / Scotland", "核对地区与目的地可能不一致"),
            ("其他", "United States", "本地区未内置规则"),
            ("其他", "日本", "本地区未内置规则"),
        ):
            with self.subTest(name=name):
                page = self.review(region, name)
                self.assertContains(page, message)
                self.assertNotContains(page, "材质依据请核对")
                self.assertEqual(self.order.steps.last().details["destination"], name)
        other = get_user_model().objects.create_superuser("preflight-stranger")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(self.url), "United States", status_code=404)
