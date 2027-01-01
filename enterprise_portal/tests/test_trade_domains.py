"""Synthetic owner and member journeys across persisted trade phases."""
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, TradeOrder
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class DomainTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step
    post = staticmethod(flow.TradeHandoffTests.post)
    create_sourcing = flow.TradeHandoffTests.create_sourcing
    reply_fields = flow.TradeHandoffTests.reply_fields
    add_reply = flow.TradeHandoffTests.add_reply
    quote_fields = flow.TradeHandoffTests.quote_fields
    quote = flow.TradeHandoffTests.quote

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.tasks = reverse("enterprise-trade-tasks")
        self.settings_url = self.ops + "?report=domains"
        self.quote_url = reverse("enterprise-owner-quote-drafts")
        self.member = get_user_model().objects.create_user("factory-synthetic")
        self.worker = EmailVerifiedClient(enforce_csrf_checks=True)
        self.worker.force_login(self.member)

    def test_entry(self):
        page = self.client.get(self.ops)
        self.assertContains(page, 'href="?report=domains"', msg_prefix="Owner phase entry missing")
        self.assertContains(page, "客户报价")
        self.assertContains(page, "设备保养")
        settings = self.client.get(self.settings_url)
        self.assertContains(settings, "业务启用")
        self.assertEqual(settings.context["domains"].mode, "both")


    def settings_data(self, url, mode):
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="scope_version"')
        return dict(mode=mode, csrfmiddlewaretoken=self.csrf, confirm_phase="on",
                    scope_version=page.context["scope_version"])

    def choose(self, mode, order=None):
        url = self.settings_url + (f"&order={order.pk}" if order else "")
        response = self.client.post(url, self.settings_data(url, mode))
        self.assertRedirects(response, self.ops + (f"?order={order.pk}&tab=design" if order else ""),
                             fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.settings_url).context["domains"].mode, mode)

    def new_order(self, number="MADE-HERE"):
        form = dict(number=number, customer="模拟工厂", currency="CNY", due=flow.day(15),
                    csrfmiddlewaretoken=self.csrf)
        response = self.client.post(self.ops, form)
        self.order = TradeOrder.objects.get(owner=self.owner, number=number)
        self.assertRedirects(response, self.step_url("design"), fetch_redirect_response=False)
        self.assertContains(self.client.post(self.ops, form), "单号已使用")
        self.assertEqual(TradeOrder.objects.filter(owner=self.owner, number=number).count(), 1)

    def style(self, item="A"):
        return self.step("design", item=item, name="丝带", request="模拟", spec="卷带", color="红",
                         qty=100, per_box=50, sample="样")

    def produce(self, item="A"):
        day = flow.day()
        self.step("material", item=item, material="M", category="标准件", spare=0, vendor="模拟", name="带",
                  purchase="P", tax="含税", arrival=day, sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, day=day, amount=100, bad=0, location="仓", note="模拟")
        return self.step("plan", item=item, process="卷带", station="机", operator="班", start=day,
                         machines=1, workers=1, rate=100, sequence=1)

    def assign(self, duty, method="分配"):
        return self.step("assign", member=self.member.username, duty=duty, method=method)

    def worker_report(self, plan):
        from .test_report_retry_review import ReportEditor
        url = self.tasks + f"?order={self.order.pk}&tab=report"
        page = self.worker.get(url)
        self.assertContains(page, self.order.number)
        self.assertNotContains(page, self.order.customer)
        editor = ReportEditor(page).values
        return url, dict(plan=plan.pk, day=flow.day(), operator="甲班", hours=3, good=17, bad=0,
                         waste=0, used=17, revision=editor["revision"], csrfmiddlewaretoken=editor["csrfmiddlewaretoken"])

    def test_sales_first_quote_to_exact_order_and_factory(self):
        self.choose("sales")
        home = self.client.get(self.ops)
        self.assertContains(home, "客户报价")
        self.assertNotContains(home, "设备保养")
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        reply, response = self.quote(sample_status="passed", delivery_status="possible")
        self.assertEqual(response.status_code, 302)
        draft = BusinessQuoteDraft.objects.get()
        link = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertContains(self.client.get(response.url), f"quote={draft.pk}&amp;version=1&amp;tier=1")
        new = dict(number="SYN-1", due=flow.day(14), csrfmiddlewaretoken=self.csrf)
        self.client.post(link, new)
        self.assertFalse(TradeOrder.objects.exists())
        self.assertEqual(self.client.post(link, dict(new, confirm_quote="on")).status_code, 302)
        self.order = TradeOrder.objects.get()
        self.assertEqual((self.order.quote_revision.draft_id, self.order.quote_tier), (draft.pk, 1))
        self.step("lead", channel="展会", segment="零售商", source="模拟", stage="等回复",
                  next_date=flow.day(1), action="跟进")
        design = self.style("S-10")
        other = self.style("S-20")
        page = self.client.get(self.step_url("design"))
        self.assertContains(page, "沿用本单启用另一项")
        self.assertNotContains(page, "按本单款号备料")
        self.assertEqual(self.client.get(self.step_url("material")).status_code, 403)
        original = (self.order.pk, self.order.quote_revision_id, self.order.revision)
        self.choose("both", self.order)
        self.order.refresh_from_db()
        self.assertEqual((self.order.pk, self.order.quote_revision_id, self.order.revision), original)
        self.assertContains(self.client.get(self.step_url("design")),
                            f'?order={self.order.pk}&amp;tab=material')
        self.assertEqual(TradeOrder.objects.count(), 1)
        self.assertEqual({k: v.pk for k, v in state(self.order)["items"].items()},
                         {"S-10": design.pk, "S-20": other.pk})
        self.step("material", item="S-20", material="M", category="标准件", spare=0, vendor="模拟", name="带",
                  purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.assertEqual(state(self.order)["materials"]["M"].details["item"], "S-20")
        self.step("review", "请给每一款补齐物料", decision="核对通过", sample="样", note="模拟")
        self.step("material", item="S-10", material="L", category="标准件", spare=0, vendor="模拟", name="带",
                  purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="模拟")
        self.step("stock", material="M", movement="到货验收", day=flow.day(), amount=100, bad=0, location="仓", note="模拟")
        self.step("stock", material="M", movement="生产领料", day=flow.day(), amount=100, bad=0, location="仓", note="模拟")
        plan = self.step("plan", item="S-20", process="卷带", station="机", operator="班", start=flow.day(),
                         machines=1, workers=1, rate=100, sequence=1)
        self.assign("report")
        url, data = self.worker_report(plan)
        self.assertEqual(self.worker.post(url, data).status_code, 302)
        self.assertContains(self.worker.post(url, data), "本单已更新")
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
        final = state(self.order)["plans"][str(plan.pk)]
        self.assertEqual((final.details["item"], final.done, final.left), ("S-20", 17, 83))

    def test_production_first_no_quote_then_sales(self):
        self.choose("production")
        home = self.client.get(self.ops)
        self.assertContains(home, "设备保养")
        self.assertNotContains(home, "客户报价")
        self.assertEqual(self.client.get(self.ops + "?report=equipment").status_code, 200)
        self.new_order()
        design = self.style()
        self.step("labor", item="A", process="卷带", seconds=36, pieces=1, wage=10, factor=100)
        plan = self.produce()
        self.assign("report")
        url, data = self.worker_report(plan)
        self.assertEqual(self.worker.post(url, data).status_code, 302)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertFalse(self.order.quote_revision_id)
        bare = self.ops + f"?order={self.order.pk}"
        self.assertRedirects(self.client.get(bare), self.step_url("design"))
        self.assertEqual(self.client.post(bare, dict(csrfmiddlewaretoken=self.csrf)).status_code, 403)
        for link in (self.quote_url, reverse("enterprise-owner-quote-sourcing"),
                     self.ops + "?new=1&quote=1", self.ops + "?report=channels", self.ops + "?directory=buyers",
                     *(self.step_url(tab) for tab in ("lead", "cost", "draft", "offer", "contract"))):
            self.assertEqual(self.client.get(link).status_code, 403, link)
            self.assertEqual(self.client.post(link, dict(csrfmiddlewaretoken=self.csrf)).status_code, 403, link)
        self.choose("both", self.order)
        self.order.refresh_from_db()
        self.step("lead", channel="展会", segment="零售商", source="模拟", stage="等回复",
                  next_date=flow.day(1), action="跟进")
        self.assertEqual(TradeOrder.objects.count(), 1)
        s = state(self.order)
        self.assertEqual((s["items"]["A"].pk, s["plans"][str(plan.pk)].done), (design.pk, 17))
        self.assertContains(self.client.get(self.quote_url), "报价")


    def test_owner_only_strict_confirmation_and_return(self):
        from enterprise_portal.models import TradeEnablement
        self.assertFalse(TradeEnablement.objects.exists())
        url = self.settings_url
        self.new_order()
        original = ui_policy_snapshot(self.owner)["ui_revision"]
        data = self.settings_data(url, "sales")
        page = self.client.post(url, {k: v for k, v in data.items() if k != "csrfmiddlewaretoken"})
        self.assertEqual(page.status_code, 403)
        peer, token = self.verified_client(self.other_owner)
        for bad in (dict(mode="none"), dict(mode=["production", "sales"]),
                    dict(confirm_phase=""), dict(owner=self.other_owner.pk), dict(next="//other.test")):
            self.assertEqual(self.client.post(url, dict(data, **bad)).status_code, 400)
        for extra in ("&report=equipment", "&next=//other.test", "&order=A&order=B"):
            self.assertEqual(self.client.get(url + extra).status_code, 400)
        scoped = url + f"&order={self.order.pk}"
        self.assertEqual(peer.get(scoped).status_code, 404)
        self.assertEqual(peer.post(url, dict(data, csrfmiddlewaretoken=token)).status_code, 409)
        self.assertEqual(self.client.post(scoped, data).status_code, 409)
        for user in (self.member, self.registrar):
            blocked = EmailVerifiedClient()
            blocked.force_login(user)
            self.assertEqual(blocked.get(url).status_code, 403)
            self.assertEqual(blocked.post(url, data).status_code, 403)
        self.assertEqual(self.worker.get(self.tasks + "?report=domains").status_code, 403)
        self.assertEqual(self.client.get(url, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertFalse(TradeEnablement.objects.exists())
        self.choose("sales")
        self.assertEqual(self.client.post(url, dict(data, mode="production")).status_code, 409)
        self.assertNotEqual(ui_policy_snapshot(self.owner)["ui_revision"], original)
        self.assertEqual(peer.get(url).context["domains"].mode, "both")
        fresh = EmailVerifiedClient()
        fresh.force_login(self.owner)
        self.assertEqual(fresh.get(url).context["domains"].mode, "sales")
        self.assertEqual(list(TradeEnablement.objects.values_list("owner_id", "revision")), [(self.owner.pk, 1)])

    def test_pause_denies_stale_worker_then_restore_only_existing_grants(self):
        self.new_order()
        self.style()
        plan = self.produce()
        self.assign("report")
        url, data = self.worker_report(plan)
        self.assertEqual(self.worker.post(url, data).status_code, 302)
        url, pending = self.worker_report(plan)
        self.order.refresh_from_db()
        rev = self.order.revision
        active = ui_policy_snapshot(self.member)
        self.assertIn("trade-tasks", active["workbench"]["personal"])
        self.choose("sales")
        self.assertEqual(self.worker.get(url).status_code, 403)
        denied = self.worker.post(url, pending)
        self.assertContains(denied, "返回工作总览", status_code=403)
        self.assertNotContains(denied, self.order.number, status_code=403)
        paused = ui_policy_snapshot(self.member)
        self.assertNotEqual(active["ui_revision"], paused["ui_revision"])
        self.assertNotIn("trade-tasks", paused["workbench"]["personal"])
        self.assertFalse(self.worker.get(reverse("enterprise-home")).context["can_view_trade_tasks"])
        for link in (self.ops + "?report=readiness", self.ops + "?report=equipment",
                     self.ops + "?step=stock", self.step_url("report") + "&inspection=1",
                     *(self.step_url(t) for t in ("material", "review", "stock", "plan", "report", "quality", "pack"))):
            self.assertEqual(self.client.get(link).status_code, 403, link)
            self.assertEqual(self.client.post(link, dict(pending, csrfmiddlewaretoken=self.csrf)).status_code, 403, link)
        self.assertEqual(self.client.post(self.step_url("assign"), dict(
            action="erp_bom", revision=rev, csrfmiddlewaretoken=self.csrf)).status_code, 403)
        self.step("assign", "该环节未启用", member=self.member.username, duty="stock", method="分配")
        self.assertContains(self.client.get(self.step_url("assign")), "已暂停")
        self.assertEqual((self.order.revision, self.order.assignments.count()), (rev, 1))
        self.choose("production")
        self.assertEqual(self.worker.get(url).status_code, 200)
        self.assertEqual(state(self.order)["plans"][str(plan.pk)].done, 17)
        self.choose("sales")
        self.assign("report", "撤回")
        self.choose("both")
        self.assertEqual(self.worker.post(url, pending).status_code, 403)
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)

    def test_mixed_duties_and_owners_remain_independent(self):
        from enterprise_portal.models import TradeAssignment
        self.new_order("SAME")
        self.assign("design")
        self.assign("report")
        self.assign("payment")
        other = TradeOrder.objects.create(owner=self.other_owner, number="SAME", customer="模拟同号",
                                          due=flow.day(8), currency="CNY")
        TradeAssignment.objects.create(order=other, member=self.member, duty="report")
        mine = self.tasks + f"?order={self.order.pk}"
        theirs = self.tasks + f"?order={other.pk}"
        self.choose("sales")
        page = self.worker.get(self.tasks)
        self.assertEqual({o.pk: o.work for o in page.context["page"]}, {
            self.order.pk: "录入款式、财务对账", other.pk: "生产日报"})
        self.assertRedirects(self.worker.get(mine), mine + "&tab=design")
        self.assertEqual(self.worker.get(mine + "&tab=payment").status_code, 200)
        self.assertEqual(self.worker.get(mine + "&tab=report").status_code, 403)
        self.assertEqual(self.worker.get(theirs + "&tab=report").status_code, 200)
        self.assertEqual(self.worker.get(theirs + "&tab=payment").status_code, 403)
        self.assertEqual(self.worker.get(self.ops + "?order=" + str(self.order.pk)).status_code, 403)
        self.assertEqual(self.client.get(self.ops + "?order=" + str(other.pk)).status_code, 404)
        self.assertEqual(self.worker.get(self.quote_url).status_code, 403)
        self.assertEqual(self.client.get(self.step_url("payment")).status_code, 200)
        self.assertEqual(self.client.get(self.step_url("payable")).status_code, 200)
        self.assertEqual(self.client.get(self.step_url("ship")).status_code, 200)
        self.assertEqual(self.worker.get(mine + "&tab=design&tab=report").status_code, 400)

    def test_stale_quote_and_direct_conversion_blocked_in_production(self):
        self.sourcing, self.url = self.create_sourcing(self.client, self.csrf)
        reply, response = self.quote(sample_status="passed", delivery_status="possible")
        draft = BusinessQuoteDraft.objects.get()
        self.assertEqual(response.status_code, 302)
        path = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertContains(self.client.get(path), 'name="confirm_quote"')
        self.choose("production")
        self.assertEqual(self.client.post(self.url, self.quote_fields(self.csrf, self.sourcing, reply)).status_code, 403)
        data = dict(number="PAUSED", confirm_quote="on", due=flow.day(14), csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(path, data).status_code, 403)
        self.assertEqual((BusinessQuoteDraft.objects.count(), TradeOrder.objects.count()), (1, 0))
        self.choose("sales")
        self.assertEqual(self.client.post(path, data).status_code, 302)
        self.assertContains(self.client.post(path, data), "另建")
        self.assertEqual((BusinessQuoteDraft.objects.count(), TradeOrder.objects.count()), (1, 1))


    def test_private_catalog_to_current_order_sku_and_material(self):
        from workbench.models import OwnerSku
        self.choose("sales")
        self.new_order("CAT-1")
        mine = OwnerSku.objects.create(owner=self.owner, sku="Q11", name="红丝带", size="15mm", material="涤纶")
        hidden = OwnerSku.objects.create(owner=self.owner, sku="Q12", name="停用款", active=False)
        foreign = OwnerSku.objects.create(owner=self.other_owner, sku="Q11", name="异户同码")
        url = self.step_url("design")
        for invalid in (hidden, foreign):
            page = self.client.get(url + f"&sku={invalid.pk}")
            self.assertNotContains(page, invalid.name)
            self.assertFalse(page.context["form"].initial.get("item"))
        prefill = self.client.get(url + f"&sku={mine.pk}").context["form"].initial
        self.assertEqual((prefill["item"], prefill["name"]), ("Q11", "红丝带"))
        row = self.step("design", **prefill, request="核对", spec="卷带", color="红", qty=40, per_box=20, sample="样")
        self.style("Q19")
        self.assertNotContains(self.client.get(url), "from_design=")
        self.choose("both", self.order)
        page = self.client.get(url)
        self.assertContains(page, f'&amp;tab=material&amp;from_design={row.pk}#step-form')
        path = self.step_url("material") + f"&from_design={row.pk}"
        picked = self.client.get(path)
        self.assertContains(picked, "已选择本单款号 Q11")
        self.assertEqual(picked.context["form"]["item"].value(), "Q11")
        self.assertEqual(self.client.get(path + f"&from_design={row.pk}").status_code, 403)
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(path).status_code, 404)
        self.assertEqual(self.worker.get(path).status_code, 403)
        data = dict(item="Q11", material="M", category="标准件", spare=0, vendor="模拟", name="带",
                    purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样", unit="码", unit_price=2,
                    usage=1, revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(path, dict(data, item="Q19")).status_code, 409)
        self.assertEqual(self.order.steps.filter(kind="material").count(), 0)
        updated = self.style("Q11")
        self.assertContains(self.client.get(path), "返回本单款式", status_code=409)
        self.assertEqual(self.client.post(path, data).status_code, 409)
        data.update(revision=self.order.revision)
        current = self.step_url("material") + f"&from_design={updated.pk}"
        self.assertEqual(self.client.post(current, data).status_code, 302)
        self.assertEqual(state(self.order)["materials"]["M"].details["item"], "Q11")
        previous = self.order
        self.new_order("CAT-2")
        self.style("Q11")
        self.assertEqual(self.client.get(self.step_url("material") + f"&from_design={updated.pk}").status_code, 409)
        self.assertEqual(self.order.steps.filter(kind="material").count(), 0)
        self.assertEqual(previous.steps.filter(kind="material").count(), 1)

    def test_model_matches_migration_and_rollback_guard(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps
        from django.db import connection
        from django.db.migrations.autodetector import MigrationAutodetector
        from django.db.migrations.exceptions import IrreversibleError
        from django.db.migrations.loader import MigrationLoader
        from django.db.migrations.state import ProjectState
        loader = MigrationLoader(connection)
        changes = MigrationAutodetector(loader.project_state(), ProjectState.from_apps(apps)).changes(graph=loader.graph)
        self.assertFalse([op for m in changes.get("enterprise_portal", []) for op in m.operations
                          if "tradeenablement" in str(op).lower()])
        migration = import_module("enterprise_portal.migrations.0075_x1236_m906")
        editor = SimpleNamespace(connection=connection)
        migration.protect_settings(apps, editor)
        self.choose("sales")
        with self.assertRaises(IrreversibleError):
            migration.protect_settings(apps, editor)
        self.assertEqual(self.client.get(self.settings_url).context["domains"].mode, "sales")



@skipUnlessDBFeature("has_select_for_update")
class PhaseRaceTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("phase-race")
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.ops + "?report=domains"

    def choose(self, mode):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        version = client.get(self.url).context["scope_version"]
        return client, dict(mode=mode, confirm_phase="on", scope_version=version,
                            csrfmiddlewaretoken=client.cookies["csrftoken"].value)

    def test_two_first_switches_cannot_overwrite_one_another(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections
        from enterprise_portal.models import TradeEnablement
        start = Barrier(2)
        forms = [self.choose(mode) for mode in ("sales", "production")]

        def post(pair):
            try:
                client, data = pair
                start.wait(timeout=15)
                return client.post(self.url, data).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, forms))
        self.assertEqual(sorted(results), [302, 409])
        row = TradeEnablement.objects.get()
        self.assertEqual((row.owner_id, row.mode, row.revision),
                         (self.owner.pk, forms[results.index(302)][1]["mode"], 1))

    def test_open_sales_post_rechecks_after_production_switch(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import connection, connections
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL shared row lock")
        editor, data = self.choose("production")
        order = TradeOrder.objects.create(owner=self.owner, number="RACE", customer="模拟", currency="CNY", due=flow.day(6))
        stale = EmailVerifiedClient(enforce_csrf_checks=True)
        stale.force_login(self.owner)
        url = self.ops + f"?order={order.pk}&tab=lead"
        self.assertEqual(stale.get(url).status_code, 200)
        post = dict(channel="展会", segment="零售商", source="模拟", stage="等回复", next_date=flow.day(1),
                    action="跟进", revision=0, csrfmiddlewaretoken=stale.cookies["csrftoken"].value)
        waiting, resume = Event(), Event()

        def wait_at_lock(execute, sql, params, many, context):
            if "FOR SHARE" in sql:
                waiting.set()
                self.assertTrue(resume.wait(20))
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.execute_wrapper(wait_at_lock):
                    return stale.post(url, post).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(submit)
            try:
                self.assertTrue(waiting.wait(20))
                self.assertEqual(editor.post(self.url, data).status_code, 302)
            finally:
                resume.set()
            self.assertEqual(pending.result(timeout=20), 403)
        order.refresh_from_db()
        self.assertEqual((order.revision, order.steps.count()), (0, 0))
