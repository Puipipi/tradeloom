from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import MachineOutage, MachineService, MachineSpare, TradeStep, WorkshopMachine
from enterprise_portal.testing import EmailVerifiedTestCase


class EquipmentTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry")))
        self.owner, self.peer, self.registrar = [User.objects.create_user(username="shop-" + name)
                                                 for name in ("owner", "peer", "registrar")]
        for person in (self.owner, self.peer, self.registrar):
            person.groups.add(owners)
        self.registrar.groups.add(Group.objects.create(name="工厂登记员"))
        self.client.force_login(self.owner)
        self.ops = reverse("enterprise-trade-operations")
        self.url = self.ops + "?report=equipment"
        self.today = timezone.localdate()
        self.fields = dict(code=" mx-01 ", name="整卷机", station="后道一组", keeper="模拟负责人",
                           interval=14, next_service=self.today.isoformat())
        self.service = dict(action="service", operator="模拟技师", note="更换易损件并检查运行情况",
                            day=self.today.isoformat(), revision="1")

    def machine(self, **changes):
        result = self.client.post(self.url, {**self.fields, **changes, "action": "create"})
        self.assertEqual(result.status_code, 302)
        return result.url

    def test_next_date_uses_actual_service_day_and_blocks_stale_forms(self):
        self.assertContains(self.client.get(self.ops), "?report=equipment")
        self.assertContains(self.client.get(self.ops + "?report=readiness"), "?report=equipment")
        self.assertContains(self.client.get(self.url), "保存设备")
        overdue = self.today - timedelta(days=5)
        url = self.machine(next_service=overdue.isoformat())
        self.assertContains(self.client.get(url), "保养已逾期")
        self.assertContains(self.client.get(self.ops), "1 台到期")
        self.assertContains(self.client.post(url, {**self.service, "day": self.today + timedelta(days=1)}),
                            "请填已完成的日期")
        self.assertFalse(MachineService.objects.exists())
        self.assertRedirects(self.client.post(url, self.service), url)
        item = WorkshopMachine.objects.get()
        self.assertEqual(item.next_service, self.today + timedelta(days=14))
        self.assertEqual(item.services.get().planned, overdue)
        self.assertContains(self.client.get(url), self.service["note"])
        self.assertNotContains(self.client.get(self.ops), "1 台到期")
        self.assertContains(self.client.post(url, self.service), "设备记录已更新")
        self.assertContains(self.client.post(url, {**self.service, "revision": 2}), "同一天")
        self.assertEqual(item.services.count(), 1)
        edit = {**self.fields, "action": "edit", "revision": 2, "keeper": "新负责人"}
        self.assertContains(self.client.post(url, edit), "晚于最近一次")
        edit.update(next_service=self.today + timedelta(days=7))
        self.assertRedirects(self.client.post(url, edit), url)
        self.assertContains(self.client.get(url), "新负责人")
        self.assertEqual(MachineService.objects.get().next_service, self.today + timedelta(days=14))

    def test_individual_machines_privacy_and_invalid_actions(self):
        url = self.machine()
        self.assertContains(self.client.get(url), "今天保养到期")
        self.assertContains(self.client.post(self.url, {**self.fields, "code": "MX-01", "action": "create"}),
                            "已有这个设备编号")
        self.machine(code="MX-02")
        self.assertContains(self.client.get(self.ops), "2 台到期")
        self.assertEqual(self.client.post(url, {**self.service, "action": ["edit", "service"]}).status_code, 400)
        self.assertEqual(self.client.post(url + "&machine=2", self.service).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.service).status_code, 400)
        self.assertEqual(self.client.get(reverse("enterprise-trade-shipping") + "?report=equipment").status_code, 403)
        self.client.force_login(self.peer)
        self.assertNotContains(self.client.get(self.url), "MX-01")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, self.service).status_code, 404)
        self.machine()
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(url, self.service).status_code, 403)
        self.assertFalse(MachineService.objects.exists())

    def test_early_service_and_duplicate_code_edit_leave_machine_identity_intact(self):
        planned = self.today + timedelta(days=4)
        url = self.machine(next_service=planned.isoformat())
        self.machine(code="MX-02")
        self.assertContains(self.client.post(url, {**self.fields, "code": "mx-02", "action": "edit", "revision": 1}),
                            "已有这个设备编号")
        self.assertRedirects(self.client.post(url, self.service), url)
        record = MachineService.objects.select_related("machine").get()
        self.assertEqual(record.machine.code, "MX-01")
        self.assertEqual(record.planned, planned)
        self.assertEqual(record.next_service, self.today + timedelta(days=14))
        self.assertEqual(WorkshopMachine.objects.get(code="MX-02").revision, 1)

    def test_spares_show_only_actual_deficit_and_reject_stale_or_foreign_adjustments(self):
        url = self.machine()
        other = self.machine(code="MX-02")
        data = dict(action="spare", name="胶辊 R1", unit="件", count=1, minimum=4, location="一号架", revision=1)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        part = MachineSpare.objects.get()
        edit = url + f"&spare={part.pk}"
        self.assertContains(self.client.get(self.url), "1 种备件不足", count=1)
        self.assertContains(self.client.get(edit), "还缺 3 件")
        self.assertContains(self.client.post(url, {**data, "revision": 2, "name": "胶辊 r1"}), "同名备件")
        self.assertContains(self.client.post(edit, data), "设备记录已更新")
        self.assertContains(self.client.post(edit, {**data, "revision": 2, "count": -1}), "errorlist")
        self.assertEqual(self.client.post(other + f"&spare={part.pk}", data).status_code, 404)
        self.assertEqual(self.client.post(other, {**data, "count": 7}).status_code, 302)
        self.assertNotContains(self.client.get(other), "还缺")
        self.assertEqual(self.client.post(edit, {**data, "revision": 2, "count": 4}).status_code, 302)
        self.assertNotContains(self.client.get(self.url), "种备件不足")
        self.assertEqual(MachineSpare.objects.count(), 2)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.post(edit, {**data, "revision": 3}).status_code, 404)
        part.refresh_from_db()
        self.assertEqual(part.count, 4)

    def test_fault_and_recovery_preserve_real_minutes_and_cannot_duplicate_or_change_payroll(self):
        url = self.machine()
        start = timezone.localtime().replace(second=0, microsecond=0) - timedelta(hours=30)
        def event(action, minutes, revision):
            at = (start + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")
            return self.client.post(url, dict(action=action, at=at, result="处理报告", revision=revision))

        self.assertContains(event("stop", 1900, 1), "已经发生")
        self.assertContains(event("resume", 1, 1), "停机状态已变化")
        self.assertFalse(MachineOutage.objects.exists())
        self.assertRedirects(event("stop", 0, 1), url)
        self.assertContains(self.client.get(self.url), "停机中")
        self.assertContains(event("stop", 10, 2), "停机状态已变化")
        self.assertContains(event("resume", -1, 2), "晚于停机时间")
        self.assertContains(self.client.post(url, {**self.fields, "station": "临时工位", "revision": 2, "action": "edit"}),
                            "停机中不能更换工位")
        self.client.force_login(self.peer)
        self.assertEqual(event("resume", 60, 2).status_code, 404)
        self.client.force_login(self.owner)
        self.assertRedirects(event("resume", 1535, 2), url)
        self.assertContains(self.client.get(url), "停机 1535 分钟")
        self.assertNotContains(self.client.get(self.url), "停机中")
        self.assertContains(event("stop", 1411, 3), "核对上次复工时间")
        self.assertRedirects(event("stop", 1535, 3), url)
        self.assertEqual(MachineOutage.objects.filter(resumed=None).count(), 1)
        self.assertEqual(MachineOutage.objects.count(), 2)
        self.assertFalse(TradeStep.objects.exists())
        self.assertFalse(MachineService.objects.exists())
