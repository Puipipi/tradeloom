"""Follow the real owner forms from selected evidence to a measured sample."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import RetailObservation, TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixtures
from . import test_trade_handoff as flow


class SampleProposalTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixtures.OwnerSupplierQuoteTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.order = TradeOrder.objects.create(owner=self.owner, number="QA-83", customer="模拟",
                                               due=timezone.localdate(), currency="USD")
        self.design = TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
            details=dict(item="A", name="模拟带", color="蓝", qty=100, per_box=50, fabric="色丁",
                         width_mm="25", critical_process="需核实烫金"))
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.url = self.step_url("design")
        self.obs = self.observe()
        self.data = dict(action="sample_proposal", revision=self.order.revision, csrfmiddlewaretoken=self.csrf,
                         base_design=self.design.pk, observation=self.obs.pk)

    def observe(self, offset=0, **changes):
        row = dict(owner=self.owner, day=timezone.localdate() + timedelta(days=offset), store="示例店",
                   market="模拟市场", item="QA-R83", spec="双色带", amount=4, currency="GBP",
                   price=12, unit="卷", source="样张<em>一</em>")
        return RetailObservation.objects.create(**dict(row, **changes))

    def preview(self, **changes):
        return self.client.post(self.url, dict(self.data, **changes))

    def unchanged(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, 0)
        self.assertEqual(list(self.order.steps.values_list("kind", flat=True)), ["design"])

    def test_existing_views_offer_an_explicit_path(self):
        retail = self.client.get(reverse("enterprise-trade-operations") + f"?report=retail&series={self.obs.pk}")
        self.assertContains(retail, "QA-R83")
        design = self.client.get(self.url)
        self.assertContains(design, "新品试制")
        self.assertContains(design, "试样提案")
        chooser = self.client.get(self.url + "&idea_q=QA-R83")
        self.assertContains(chooser, 'name="observation"')
        self.assertContains(chooser, 'name="base_design"')
        self.assertContains(chooser, 'value="sample_proposal"')
        self.assertContains(chooser, "QA-R83")
        self.unchanged()

    def test_preview_pairs_current_sources_without_writing(self):
        self.observe(-3, price=10, amount=2, source="样张二")
        page = self.preview()
        self.assertEqual(page.status_code, 200)
        for label in ("试样提案", "QA-R83", "双色带", "色丁", "25", "需核实烫金", "样张二",
                      "样张&lt;em&gt;一&lt;/em&gt;", "GBP 3 / 卷", "GBP 5 / 卷", "未保存",
                      "机宽", "工时", "损耗", "后道", "无法判断走势", "每组 4 卷", 'href="#step-form"', 'href="#trial"'):
            self.assertContains(page, label)
        self.assertNotContains(page, "同款单位价较上次")
        self.assertNotContains(page, "<em>一</em>")
        self.unchanged()
        self.assertEqual(RetailObservation.objects.count(), 2)
        self.assertEqual(set(page.context["form"].initial), {"feasibility"})
        self.assertFalse(page.context["trial_form"].initial)
        self.assertFalse(page.context["trial_form"].is_bound)

    def test_reference_can_be_reviewed_then_saved_on_a_distinct_style_and_tested(self):
        page = self.preview()
        self.assertContains(page, "配色组样")
        note = page.context["form"]["feasibility"].value()
        self.assertIn(f"原款记录 #{self.design.pk}", note)
        self.assertIn(f"卖场记录 #{self.obs.pk}", note)
        self.assertNotIn("GBP", note)
        self.assertNotIn("样张", note)
        self.unchanged()
        form = dict(csrfmiddlewaretoken=self.csrf, revision=0, item="B", name="试色", spec="两种颜色",
                    request="模拟已核实", color="蓝白", sample="模拟二", per_box=5, qty=10,
                    feasibility=note + " 人工核对", critical_process="需核实烫金")
        self.assertEqual(self.client.post(self.url, form).status_code, 302)
        new = self.order.steps.last()
        self.assertEqual(new.details["feasibility"], note + " 人工核对")
        self.assertEqual(self.order.steps.filter(kind="design").count(), 2)
        self.assertFalse(self.order.steps.filter(kind="trial").exists())
        self.assertContains(self.client.get(self.url), "B · 试色")
        trial = dict(action="trial", csrfmiddlewaretoken=self.csrf, revision=1, item="B", route="打卷",
                     unit="米", input_qty=23, leftover=1, net=2, allowance=9, tested=10, passed=10,
                     downstream="通过", evidence="模拟实测")
        self.assertEqual(self.client.post(self.url, trial).status_code, 302)
        result = self.order.steps.get(kind="trial")
        self.assertEqual(result.details["design_id"], new.pk)
        self.assertContains(self.client.get(self.url), "另耗超过本次设定")
        self.assertEqual(self.order.steps.count(), 3)

    def test_mixed_series_single_point_and_uncertain_inputs(self):
        for field, value in dict(market="另一地", store="另一店", item="R84", spec="花", currency="USD",
                                 unit="米", owner=self.other_owner).items():
            self.observe(-1, source="错误比较", **{field: value})
        self.observe(1, source="未来记录")
        page = self.preview()
        self.assertContains(page, "无法判断走势")
        self.assertContains(page, "原款待补核")
        self.assertNotContains(page, "错误比较")
        self.assertNotContains(page, "未来记录")
        for field, value in dict(store="-", unit="无单位", spec="?", source="待核实", amount=0, price=0).items():
            broken = self.observe(item=field, **{field: value})
            result = self.preview(observation=broken.pk)
            self.assertContains(result, "请先补齐依据")
            self.assertNotIn("proposal", result.context)
        single = self.observe(item="S-1", unit="米", amount="0.5")
        edge = self.preview(observation=single.pk)
        self.assertContains(edge, "撞色边样")
        self.assertNotContains(edge, "配色组样")
        self.unchanged()

    def test_stale_duplicate_foreign_and_malformed_selection_cannot_seed_fields(self):
        stranger = self.observe(owner=self.other_owner, item="hidden-product", source="hidden-reference")
        other = TradeOrder.objects.create(owner=self.owner, number="QA-84", customer="模拟",
                                          due=timezone.localdate(), currency="GBP")
        unrelated = TradeStep.objects.create(order=other, actor=self.owner, kind="design", details=self.design.details)
        old = self.observe(-5, source="过期")
        for changes in (dict(observation=stranger.pk), dict(observation=old.pk), dict(base_design=unrelated.pk),
                        dict(revision=42), dict(observation="9" * 800), dict(observation=""),
                        dict(observation=[stranger.pk, self.obs.pk]), dict(base_design=[self.design.pk] * 2)):
            response = self.preview(**changes)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["idea_error"])
            self.assertNotIn("proposal", response.context)
            self.assertNotIn("feasibility", response.context["form"].initial)
            self.assertNotContains(response, "hidden-")
        self.unchanged()
        valid = self.observe(item="R85")
        self.obs.delete()
        self.assertContains(self.preview(), "请重新选择本单当前款式")
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
                                 details=dict(self.design.details, name="改版"))
        self.assertContains(self.preview(observation=valid.pk), "请重新选择本单当前款式")

    def test_search_reaches_older_series_and_ignores_forged_source_text(self):
        for n in range(31):
            self.observe(item=f"X-{n}")
        self.assertNotContains(self.client.get(self.url + "&idea_q="), "QA-R83")
        page = self.preview(idea_q="QA-R83", price=1000, spec="伪造", source="伪造", feasibility="伪造")
        self.assertContains(page, "GBP 3 / 卷")
        self.assertNotContains(page, "伪造")
        self.assertContains(self.preview(idea_q=["", "QA-R83"]), "请重新输入查找条件")
        self.assertContains(self.client.get(self.url + "&idea_q=%00"), "请重新输入查找条件")
        self.unchanged()

    def test_no_offer_on_unstarted_and_production_locked_orders(self):
        fresh = TradeOrder.objects.create(owner=self.owner, number="EMPTY", customer="模拟",
                                          due=timezone.localdate(), currency="USD")
        blank = self.ops + f"?order={fresh.pk}&tab=design"
        self.assertNotContains(self.client.get(blank + "&idea_q="), "试样提案")
        self.assertEqual(self.client.post(blank, self.data).status_code, 403)
        flow.TradeHandoffTests.prepare_reports(self)
        target = self.step_url("design")
        saved = self.order.revision
        data = dict(self.data, base_design=self.order.steps.get(kind="design").pk, revision=saved)
        self.assertNotContains(self.client.get(target + "&idea_q="), "试样提案")
        self.assertEqual(self.client.post(target, data).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, saved)

    def test_other_owner_newer_row_does_not_hide_own_current_or_supply_history(self):
        current = self.observe(-1, item="own", source="本店记录")
        self.observe(-2, item="own", source="?", price=90)
        self.observe(item="own", owner=self.other_owner, source="他店记录")
        page = self.preview(observation=current.pk)
        self.assertContains(page, "本店记录")
        self.assertContains(page, "无法判断走势")
        self.assertNotContains(page, "他店记录")
        self.assertNotContains(page, "GBP 22.5 / 卷")
        self.unchanged()

    def test_permission_and_form_boundaries(self):
        other, token = self.verified_client(self.other_owner)
        self.assertEqual(other.post(self.url, dict(self.data, csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(self.preview(csrfmiddlewaretoken="").status_code, 403)
        self.assertEqual(self.client.post(self.url, self.data, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(self.url + "&idea_q=").status_code, 403)
        self.assertEqual(self.client.post(self.url.replace("tab=design", "tab=cost"), self.data).status_code, 403)
        self.assertEqual(self.client.post(self.url + "&copy=" + str(self.design.pk), self.data).status_code, 403)
        member = get_user_model().objects.create_user(username="sample-assigned")
        TradeAssignment.objects.create(member=member, duty="design", order=self.order)
        client = EmailVerifiedClient()
        client.force_login(member)
        path = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=design&idea_q="
        self.assertNotContains(client.get(path), "试样提案")
        self.assertNotContains(client.get(path), "QA-R83")
        self.assertEqual(client.post(path, self.data).status_code, 403)
        self.unchanged()
