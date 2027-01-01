"""Follow actual order links and submit native forms with verified, CSRF-checked sessions."""
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state

from . import test_trade_handoff as fixtures
from .test_trade_handoff import day


class Links(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.hrefs = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        if tag == "a" and "href" in dict(attrs):
            self.hrefs.append(dict(attrs)["href"])


class ErpContextTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.TradeHandoffTests.setUpTestData.__func__)
    verified_client = fixtures.TradeHandoffTests.verified_client
    step = fixtures.TradeHandoffTests.step
    step_url = fixtures.TradeHandoffTests.step_url
    prepare_reports = fixtures.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.tasks = reverse("enterprise-trade-tasks")
        self.order = TradeOrder.objects.create(owner=self.owner, number="ERP-02", customer="PRIVATE-NAME",
                                               currency="CNY", due=day(12))
        self.search = "织带 A&B + / #1"
        self.suffix = "&" + urlencode(dict(erp_return=1, list_q=self.search, list_page=3))
        self.design = dict(item="A", qty=100, name="丝带", request="合成", color="白", spec="25mm", sample="样", per_box=50)
        self.buy = dict(item="A", material="M", name="带", usage=1, unit="码", category="标准件", spare=0,
                        vendor="PRIVATE-MILL", purchase="PO-A", tax="含税", unit_price=2, arrival=day(),
                        sequence=1, checks="对样")
        self.arrival = dict(material="M", movement="到货验收", day=day(), amount=100, bad=0, location="仓", note="合成")

    def action(self, response, source, tab):
        self.assertEqual(response.status_code, 200)
        matches = []
        for href in Links(response).hrefs:
            url = urlsplit(href)
            args = parse_qs(url.query)
            if args.get("erp_ref") == [str(source.pk)] and args.get("tab") == [tab] and url.fragment == "erp-context":
                matches.append(href.split("#")[0])
        self.assertEqual(len(matches), 1)
        return matches[0]

    def post(self, url, **values):
        response = self.client.post(url, dict(csrfmiddlewaretoken=self.csrf, revision=self.order.revision, **values))
        self.order.refresh_from_db()
        return response

    def member(self, *duties):
        user = get_user_model().objects.create_user(username="erp-member")
        for duty in duties:
            self.step("assign", member=user.username, duty=duty, method="分配")
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        return user, client

    def test_related_purchase_receipt_refresh_and_exact_return(self):
        source = self.step("design", **self.design)
        self.step("design", **dict(self.design, item="B"))
        url = self.step_url("design") + self.suffix
        page = self.client.get(url)
        queue = self.ops + "?" + urlencode(dict(workspace="erp", q=self.search, page=3))
        self.assertIn(queue, Links(page).hrefs)
        self.assertNotContains(page, "返回搜索结果")
        target = self.action(page, source, "material")
        before = self.order.revision
        opened = self.client.get(target)
        self.assertEqual(opened.context["form"]["item"].value(), "A")
        back = url + f"#order-entry-{source.pk}"
        self.assertIn(back, Links(opened).hrefs)
        self.assertIn(queue, Links(opened).hrefs)
        self.assertEqual(self.order.steps.filter(kind="material").count(), 0)
        saved = self.post(target, **self.buy)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.order.revision, before + 1)
        purchase = self.order.steps.get(kind="material")
        self.assertEqual((purchase.actor, purchase.details["erp_source_step"]), (self.owner, source.pk))
        self.assertEqual(state(self.order)["materials"]["M"].pk, purchase.pk)
        result = self.client.get(saved.url)
        self.assertTrue(result.context["saved"])
        self.assertIn(queue, Links(result).hrefs)
        self.assertIn(back, Links(result).hrefs)
        self.assertIn(target, Links(result).hrefs)
        self.assertFalse(self.client.get(saved.url).context["saved"])
        self.assertIn(back, Links(self.client.get(self.step_url("material") + self.suffix)).hrefs)
        self.assertContains(self.client.get(back), f'id="order-entry-{source.pk}"')
        stale = self.client.post(target, dict(self.buy, csrfmiddlewaretoken=self.csrf, revision=before))
        self.assertContains(stale, "本单已更新")
        self.assertEqual(self.order.steps.filter(kind="material").count(), 1)

    def test_wrong_changed_duplicate_and_foreign_source_cannot_write(self):
        source = self.step("design", **self.design)
        self.step("design", **dict(self.design, item="B"))
        target = self.action(self.client.get(self.step_url("design")), source, "material")
        before = self.order.revision
        self.assertContains(self.post(target, **dict(self.buy, item="B")), "关联记录与所选内容不一致")
        self.assertContains(self.post(target, **dict(self.buy, item=["B", "A"])), "此项重复提交")
        self.assertEqual(self.client.post(target, dict(self.buy, revision=before)).status_code, 403)
        for extra in ("&erp_ref=1", "&order=" + str(self.order.pk), "&tab=material", "&erp_ref=bad",
                      "&copy=1", "&report=display", "&erp_return=2", "&erp_return=1&erp_return=1"):
            self.assertEqual(self.post(target + extra, **self.buy).status_code, 403)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(target).status_code, 404)
        alternate = TradeOrder.objects.create(owner=self.owner, number="OTHER", currency="CNY", due=day(8))
        swapped = target.replace(str(self.order.pk), str(alternate.pk))
        self.assertEqual(self.post(swapped, **self.buy).status_code, 404)
        self.assertFalse(alternate.steps.exists())
        self.assertEqual(self.order.revision, before)
        self.step("design", **dict(self.design, qty=150))
        self.assertEqual(self.client.get(target).status_code, 404)
        self.assertEqual(self.post(target, **self.buy).status_code, 404)
        self.assertFalse(self.order.steps.filter(kind="material").exists())

    def test_receipt_and_production_report_use_current_material_and_plan(self):
        self.step("design", **self.design)
        material = self.step("material", **self.buy)
        self.step("review", decision="核对通过", note="合成", sample="样")
        target = self.action(self.client.get(self.step_url("material") + self.suffix), material, "stock")
        self.assertEqual(self.client.get(target).context["form"]["material"].value(), "M")
        self.assertEqual(self.post(target, **self.arrival).status_code, 302)
        self.assertEqual(self.order.steps.get(kind="stock").details["erp_source_step"], material.pk)
        self.assertEqual(state(self.order)["materials"]["M"].free, 100)
        plan, = self.prepare_reports()
        target = self.action(self.client.get(self.step_url("plan")), plan, "report")
        self.assertEqual(self.client.get(target).context["form"]["plan"].value(), str(plan.pk))
        saved = self.post(target, plan=plan.pk, day=day(), operator="一班", good=100, bad=0, hours=2, used=100, waste=0)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.order.steps.get(kind="report").details["erp_source_step"], plan.pk)
        self.assertIn(self.step_url("plan") + f"#order-entry-{plan.pk}", Links(self.client.get(saved.url)).hrefs)

    def test_contract_to_receipt_and_cross_pane_return_no_automatic_collection(self):
        design = self.step("design", **self.design)
        contract = self.step("contract", contract="C1", amount=200, deposit=0, balance_date=day(4), terms="合成")
        pack = self.action(self.client.get(self.step_url("design") + self.suffix), design, "pack")
        self.assertTrue(pack.startswith(self.shipping + "?"))
        self.assertEqual(self.client.get(pack).context["form"]["item"].value(), "A")
        target = self.action(self.client.get(self.step_url("contract") + self.suffix), contract, "payment")
        opened = self.client.get(target)
        self.assertEqual(opened.status_code, 200)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
        self.assertEqual(state(self.order)["balance"], 200)
        result = self.post(target, direction="客户到账", day=day(), amount=60, ref="SYN-01", note="合成")
        self.assertEqual(result.status_code, 302)
        self.assertEqual(state(self.order)["balance"], 140)
        self.assertEqual(self.order.steps.get(kind="payment").details["erp_source_step"], contract.pk)
        back = self.step_url("contract") + self.suffix + f"#order-entry-{contract.pk}"
        self.assertIn(back, Links(self.client.get(result.url)).hrefs)
        self.assertEqual(self.client.get(back).context["balance"], 140)
        self.assertFalse(self.order.steps.filter(kind__in=["release", "erp_reconcile"]).exists())

    def test_member_requires_live_both_duties_and_own_source(self):
        user, client = self.member("design", "material")
        source_url = self.tasks + f"?order={self.order.pk}&tab=design" + self.suffix
        page = client.get(source_url)
        queue = self.tasks + "?" + urlencode(dict(workspace="erp", q=self.search, page=3))
        self.assertIn(queue, Links(page).hrefs)
        self.assertNotContains(page, "PRIVATE-NAME")
        token = client.cookies["csrftoken"].value
        sent = client.post(source_url, dict(self.design, revision=self.order.revision, csrfmiddlewaretoken=token))
        self.assertEqual(sent.status_code, 302)
        self.order.refresh_from_db()
        own = self.order.steps.get(kind="design")
        self.assertEqual(own.actor, user)
        target = self.action(client.get(sent.url), own, "material")
        self.assertTrue(target.startswith(self.tasks + "?"))
        self.assertIn(queue, Links(client.get(target)).hrefs)
        self.assertEqual(client.get(target.replace(self.tasks, self.ops)).status_code, 403)
        other = self.step("design", **dict(self.design, item="B"))
        self.assertEqual(client.get(target.replace(f"erp_ref={own.pk}", f"erp_ref={other.pk}")).status_code, 403)
        self.step("assign", member=user.username, duty="design", method="撤回")
        data = dict(self.buy, revision=self.order.revision, csrfmiddlewaretoken=token)
        self.assertEqual(client.get(target).status_code, 403)
        self.assertEqual(client.post(target, data).status_code, 403)
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        self.assertEqual(client.get(self.url_for_member("material")).status_code, 200)
        self.step("assign", member=user.username, duty="material", method="撤回")
        self.assertEqual(client.get(self.url_for_member("material")).status_code, 403)

    def url_for_member(self, tab):
        return self.tasks + f"?order={self.order.pk}&tab={tab}&erp_return=1"

    def test_native_erp_action_preserves_task_owner_return_and_one_use_feedback(self):
        user, _ = self.member("report")
        url = self.step_url("assign") + self.suffix
        data = dict(action="erp_bom", confirmed="on", item="A", components="M|红带|码|1.5", producer=user.username)
        self.assertContains(self.client.get(url), "tab=assign&amp;erp_return=1")
        saved = self.post(url, **data)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.order.steps.get(kind="erp_bom").actor, self.owner)
        self.assertContains(self.client.get(saved.url), "已保存本单协作记录")
        self.assertNotContains(self.client.get(saved.url), "已保存本单协作记录")
        self.assertContains(self.client.get(url), user.username)
        self.assertNotContains(self.client.get(url + "&erp_recorded=1"), "已保存本单协作记录")

    def test_queue_return_is_local_and_never_uses_caller_destination(self):
        query = urlencode(dict(erp_return=1, list_q="//example.invalid/?a=1&next=b", list_page="-9",
                               next="https://example.invalid/", return_to="//example.invalid/"))
        page = self.client.get(self.step_url("design") + "&" + query)
        destination = urlsplit(page.context["erp_queue"])
        self.assertEqual((destination.scheme, destination.netloc, destination.path), ("", "", self.ops))
        self.assertEqual(parse_qs(destination.query), {"workspace": ["erp"], "q": ["//example.invalid/?a=1&next=b"]})
        self.assertEqual(self.client.get(self.step_url("design") + self.suffix + "&list_page=1").status_code, 403)
        self.assertNotContains(self.client.get(self.step_url("design")), "返回 ERP 工作台")
        self.assertFalse(self.order.steps.exists())


    def test_pmc_assigned_review_and_bom_selection_keep_the_design_source(self):
        from .test_erp_roles import sheet

        user, client = self.member("report", "review")
        self.step("assign", action="erp_bom", item="A", components="M|带|码|1", producer=user.username, confirmed="on")
        design = self.step("design", **self.design, production_confirm="on", production_sheet=sheet())
        review = self.tasks + f"?order={self.order.pk}&tab=review" + self.suffix
        page = client.get(review)
        sheet_url, = [u for u in Links(page).hrefs if "erp_sheet=" in u]
        self.assertEqual(set(parse_qs(urlsplit(sheet_url).query)), {"order", "tab", "erp_sheet"})
        result = client.post(review, dict(revision=self.order.revision, csrfmiddlewaretoken=client.cookies["csrftoken"].value,
                                          confirmed="on", action="erp_pmc", decision="核对通过", note="核验完成"))
        self.assertEqual(result.status_code, 302)
        self.assertContains(client.get(result.url), "已保存本单协作记录")
        self.assertNotContains(client.get(result.url), "已保存本单协作记录")
        self.order.refresh_from_db()
        pmc = self.order.steps.get(kind="erp_pmc")
        self.assertEqual(pmc.actor, user)
        source_url = self.step_url("design") + self.suffix
        target = self.action(self.client.get(source_url), design, "material")
        link, = [u for u in Links(self.client.get(target)).hrefs if "erp_line=" in u]
        url = self.ops + link.split("#")[0]
        self.assertEqual(parse_qs(urlsplit(url).query)["erp_ref"], [str(design.pk)])
        self.assertEqual(self.client.get(url).context["form"]["material"].value(), "M")
        self.assertEqual(self.client.get(url.replace("erp_line=M", "erp_line=N")).status_code, 404)
        self.assertEqual(self.client.get(url + "&erp_pmc=1").status_code, 404)
        self.assertContains(self.post(url, **dict(self.buy, material="N")), "物料与带入的审核配置不一致")
        self.assertFalse(self.order.steps.filter(kind="material").exists())
        saved = self.post(url, **self.buy)
        self.assertEqual(saved.status_code, 302)
        details = self.order.steps.get(kind="material").details
        self.assertEqual((details["erp_pmc"], details["erp_source_step"]), (pmc.pk, design.pk))
        self.assertIn(source_url + f"#order-entry-{design.pk}", Links(self.client.get(saved.url)).hrefs)

        self.step("review", decision="核对通过", sample="样", note="合成")
        contract = self.step("contract", contract="C1", amount=200, deposit=0, balance_date=day(4), terms="合成")
        self.step("stock", **self.arrival)
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=day(),
                         machines=1, workers=1, rate=100, sequence=1, task_sample="样")
        self.step("stock", **dict(self.arrival, movement="生产领料"))
        self.step("report", plan=plan.pk, day=day(), operator="班", good=100, bad=0, hours=2, used=100, waste=0)
        self.step("quality", item="A", day=day(), checked=10, defects=0, decision="通过", note="合成")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=10, gross=12,
                  marks="确认", confirmed_marks="on")
        for stage in ("已订舱", "已报关", "已出运"):
            self.step("ship", stage=stage, ref="S", day=day(), note="合成")
        contract_url = self.step_url("contract") + self.suffix
        payment = self.action(self.client.get(contract_url), contract, "payment")
        received = self.post(payment, direction="客户到账", day=day(), amount=60, ref="SYN-01", note="合成")
        self.assertContains(self.client.get(received.url), "记录整单对账结果")
        reconcile = self.post(received.url, action="erp_reconcile", confirmed="on", note="核对部分回款")
        self.assertEqual(reconcile.status_code, 302)
        result = self.client.get(reconcile.url)
        self.assertEqual(parse_qs(urlsplit(reconcile.url).query).get("erp_ref"), [str(contract.pk)])
        self.assertEqual(result.context["erp_origin"]["url"], contract_url + f"#order-entry-{contract.pk}")
        self.assertIn(contract_url + f"#order-entry-{contract.pk}", Links(result).hrefs)
        self.assertContains(result, "已保存本单协作记录")
        self.assertContains(result, "差异待核对")
        basis = self.order.steps.get(kind="erp_reconcile").details["basis"]
        self.assertEqual((basis["contract"], basis["payments"]), (contract.pk, [self.order.steps.get(kind="payment").pk]))
        self.assertEqual(state(self.order)["balance"], 140)
        self.assertFalse(self.order.steps.filter(kind="release").exists())

        self.step("payment", direction="客户到账", day=day(), amount=140, ref="SYN-02", note="合成")
        pending = self.client.get(received.url)
        self.assertFalse(pending.context["erp_done"])
        self.assertNotContains(pending, "登记金额相符")
        saved = self.post(received.url, action="erp_reconcile", confirmed="on", note="整单金额核对")
        self.assertEqual(saved.status_code, 302)
        for url in (saved.url, self.step_url("assign")):
            page = self.client.get(url)
            self.assertTrue(page.context["erp_done"])
            self.assertEqual(page.context["erp_balance"]["result"], "已核销")  # Keep the stored comparison key.
            self.assertContains(page, "登记金额相符", count=2)  # Current and history.
            self.assertContains(page, "差异待核对", count=1)
            self.assertContains(page, "逐笔核销和放单以各自记录为准。")
            self.assertNotContains(page, " · 已核销")
            self.assertNotContains(page, 'value="erp_reconcile"')
        self.assertFalse(self.order.steps.filter(kind__in=("finance_review", "release")).exists())

    def test_related_member_write_and_revoked_origin_hidden_from_history(self):
        user, client = self.member("design", "material")
        start = self.url_for_member("design")
        client.get(start)
        token = client.cookies["csrftoken"].value
        sent = client.post(start, dict(self.design, revision=self.order.revision, csrfmiddlewaretoken=token))
        self.order.refresh_from_db()
        source = self.order.steps.get(kind="design")
        url = self.action(client.get(sent.url), source, "material")
        result = client.post(url, dict(self.buy, revision=self.order.revision, csrfmiddlewaretoken=token))
        self.assertEqual(result.status_code, 302)
        self.order.refresh_from_db()
        material = self.order.steps.get(kind="material")
        self.assertEqual((material.actor, material.details["erp_source_step"]), (user, source.pk))
        back = start + f"#order-entry-{source.pk}"
        self.assertIn(back, Links(client.get(result.url)).hrefs)
        self.step("assign", member=user.username, duty="design", method="撤回")
        self.assertEqual(client.get(back).status_code, 403)
        current = client.get(self.url_for_member("material"))
        self.assertEqual(current.status_code, 200)
        self.assertNotIn(back, Links(current).hrefs)
