"""Owner-defined process eligibility on real equipment and production forms."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import WorkshopMachine
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class MachineEligibilityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    prepare_reports = flow.TradeHandoffTests.prepare_reports

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.cards = self.ops + "?report=equipment"
        self.card = dict(code="QA-17", name="模拟设备", station="机", keeper="模拟", interval=30,
                         next_service=flow.day(5), csrfmiddlewaretoken=self.csrf)
        self.job = dict(item="A", process="贴标", station="机", operator="班", start=flow.day(),
                        machines=3, workers=2, rate=20, sequence=2)

    def create(self, **changes):
        fields = dict(self.card, **changes)
        self.assertEqual(self.client.post(self.cards, dict(fields, action="create")).status_code, 302)
        return WorkshopMachine.objects.get(owner=self.owner, code=fields["code"])

    def schedule(self, machine, reject="", **changes):
        return self.step("plan", reject=reject, machine=f"{machine.pk}.{machine.revision}", **dict(self.job, **changes))

    def test_excluded_machine_cannot_be_saved_even_when_another_in_group_can_run(self):
        blocked = self.create(excluded_processes="热切\r\n  贴标  ")
        self.create(code="QA-18", supported_processes="贴标")
        self.prepare_reports()
        self.schedule(blocked, "设备 QA-17（模拟设备）已登记不支持工序「贴标」")
        self.assertEqual(self.order.steps.filter(kind="plan").count(), 1)

    def test_card_rejects_conflicting_duplicates_and_preserves_omitted_rules(self):
        for support, exclude, msg in (
            ("Café", "cafe\u0301", "已登记，请勿重复"),
            ("", "贴标\n 贴标 ", "已登记，请勿重复"),
            ("X"*181, "", "最多 180"),
        ):
            page = self.client.post(self.cards, dict(self.card, action="create",
                                    supported_processes=support, excluded_processes=exclude))
            self.assertContains(page, msg)
            self.assertFalse(WorkshopMachine.objects.filter(owner=self.owner).exists())
        machine = self.create(supported_processes="  A  \r\n\r\nB", excluded_processes="贴标")
        target = self.cards + f"&machine={machine.pk}"
        self.assertEqual(self.client.get(target).context["card"]["supported_processes"].value(), "A\nB")
        old = dict(self.card, action="edit", revision=1, keeper="更新")
        self.assertEqual(self.client.post(target, old).status_code, 302)
        self.assertContains(self.client.post(target, dict(old, excluded_processes="")), "设备记录已更新")
        machine.refresh_from_db()
        self.assertEqual((machine.supported_processes, machine.excluded_processes), ("A\nB", "贴标"))
        self.assertEqual(self.client.post(target, dict(old, revision=2, excluded_processes="")).status_code, 302)
        machine.refresh_from_db()
        self.assertEqual((machine.supported_processes, machine.excluded_processes), ("A\nB", ""))

    def test_no_implicit_selection_exact_support_preserves_capacity_and_route(self):
        from enterprise_portal.trade_routes import capture
        machine = self.create(supported_processes="Café A")
        first, = self.prepare_reports()
        self.assertNotIn("machine", first.details)
        self.assertNotIn("machine_snapshot", first.details)
        page = self.client.get(self.step_url("plan"))
        self.assertIn("machine", page.context["form"].fields)
        selector = page.context["form"]["machine"]
        self.assertFalse(selector.value())
        self.assertFalse(selector.field.required)
        self.assertIn((f"{machine.pk}.1", "机 · QA-17 · 模拟设备"), list(selector.field.choices))
        result = self.schedule(machine, process=" CAFE\u0301 a ")
        self.assertEqual(result.details["machine_snapshot"], {
            "id": machine.pk, "revision": 1, "code": "QA-17", "name": "模拟设备", "fit": "supported"})
        self.assertNotIn("machine", result.details)
        self.assertEqual(result.details["machines"], 3)
        snapshot = flow.state(self.order)
        self.assertEqual(next(p for p in snapshot["plans"].values() if p.pk == result.pk).days, 2)
        self.assertNotIn("machine_snapshot", capture(snapshot, "A")[1])
        self.assertContains(self.client.get(self.step_url("plan")), "排期时指定 QA-17 · 模拟设备 · 已登记支持")

    def test_unknown_is_usable_without_partial_or_compatibility_character_matching(self):
        machine = self.create(supported_processes="裁切", excluded_processes="贴标\nA²\nAB-1")
        self.prepare_reports()
        self.schedule(machine, "已登记不支持工序", process=" ab-1 ")
        for n, name in enumerate(("贴标复检", "A2", "AB 1"), 2):
            result = self.schedule(machine, sequence=n, process=name)
            self.assertEqual(result.details["machine_snapshot"]["fit"], "unknown")
        self.assertContains(self.client.get(self.step_url("plan")), "适用性待核对", count=3)
        blank = self.create(code="QA-19")
        self.assertEqual(self.schedule(blank, sequence=5).details["machine_snapshot"]["fit"], "unknown")

    def test_owner_station_and_selector_integrity(self):
        machine = self.create()
        other = WorkshopMachine.objects.create(owner=self.registrar, code="NOT-MY-MACHINE", station="机",
                name="FOREIGN", keeper="模拟", interval=30, next_service=flow.day())
        self.prepare_reports()
        url = self.step_url("plan")
        self.assertNotContains(self.client.get(url), "NOT-MY-MACHINE")
        self.schedule(machine, "请核对工位或设备组", station="机二")
        self.schedule(machine, "只填写一个工序名称", process="贴标\n裁切")
        token = f"{machine.pk}.1"
        revision = self.order.revision
        data = dict(self.job, csrfmiddlewaretoken=self.csrf, revision=revision, machine=token)
        for value in (f"{other.pk}.1", "1.0", "0"+token, token+" ", "9"*30):
            response = self.client.post(url, dict(data, machine=value))
            self.assertContains(response, "设备记录已更新或不可用")
            self.assertNotContains(response, "NOT-MY-MACHINE")
        for field in ("machine", "process", "station", "machines"):
            self.assertEqual(self.client.post(url, dict(data, **{field: [data[field], ""]})).status_code, 403)
        for query in ("&machine="+token, "&tab=plan", "&order="+str(self.order.pk)):
            self.assertEqual(self.client.post(url+query, data).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertEqual(self.order.steps.filter(kind="plan").count(), 1)

    def test_rename_reused_code_and_changed_eligibility_do_not_retarget(self):
        machine = self.create(supported_processes="贴标")
        self.prepare_reports()
        target = self.cards + f"&machine={machine.pk}"
        changes = dict(self.card, action="edit", revision=1, code="RENAMED", name="新名称",
                       supported_processes="", excluded_processes="贴标")
        self.assertEqual(self.client.post(target, changes).status_code, 302)
        replacement = self.create(supported_processes="贴标")
        self.schedule(machine, "设备记录已更新或不可用")
        machine.refresh_from_db()
        self.schedule(machine, "设备 RENAMED（新名称）已登记不支持工序")
        plan = self.schedule(replacement)
        self.assertEqual(plan.details["machine_snapshot"]["id"], replacement.pk)
        edit = dict(self.card, action="edit", revision=1, code="NEW", name="改名后")
        self.assertEqual(self.client.post(self.cards + f"&machine={replacement.pk}", edit).status_code, 302)
        self.assertContains(self.client.get(self.step_url("plan")), "排期时指定 QA-17 · 模拟设备 · 已登记支持")

    def test_save_rechecks_latest_machine_after_choice_validation(self):
        from enterprise_portal import trade_views
        machine = self.create()
        self.prepare_reports()
        original = trade_views.validate

        def update_before_lock(*args):
            details = original(*args)
            WorkshopMachine.objects.filter(pk=machine.pk).update(revision=2, code="CHANGED")
            return details

        with patch.object(trade_views, "validate", side_effect=update_before_lock):
            self.schedule(machine, "设备记录已更新，请重新选择并核对")
        self.assertEqual(self.order.steps.filter(kind="plan").count(), 1)

    def test_report_member_never_gets_private_equipment_or_plan_access(self):
        machine = self.create(name="PRIVATE-MACHINE", supported_processes="贴标")
        self.prepare_reports()
        self.schedule(machine)
        self.assertContains(self.client.get(self.step_url("plan")), "排期时指定 QA-17 · PRIVATE-MACHINE")
        member = get_user_model().objects.create_user(username="report-only-machine")
        self.step("assign", member=member.username, duty="report", method="分配")
        staff = flow.fixtures.EmailVerifiedClient()
        staff.force_login(member)
        target = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab="
        page = staff.get(target + "report")
        self.assertNotContains(page, "PRIVATE-MACHINE")
        self.assertNotContains(page, "QA-17")
        self.assertEqual(staff.get(target + "plan").status_code, 403)
        self.assertEqual(staff.post(target + "plan", dict(self.job, machine=f"{machine.pk}.1",
                                                        revision=self.order.revision)).status_code, 403)
        self.assertEqual(staff.get(reverse("enterprise-trade-tasks") + "?report=equipment").status_code, 403)

    def test_legacy_group_stays_usable_but_forged_machine_metadata_cannot_replace_a_choice(self):
        machine = self.create(excluded_processes="贴标")
        self.prepare_reports()
        revision = self.order.revision
        fields = dict(self.job, csrfmiddlewaretoken=self.csrf, revision=revision)
        for forged in ({"machine_id": machine.pk}, {"machine_snapshot": "supported"},
                       {"machine_revision": 1, "machine": f"{machine.pk}.1"}):
            self.assertEqual(self.client.post(self.step_url("plan"), dict(fields, **forged)).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        group = self.step("plan", machine="", **self.job)
        self.assertNotIn("machine_snapshot", group.details)
        self.assertEqual(group.details["machines"], 3)
