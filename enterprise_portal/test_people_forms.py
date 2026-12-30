from secrets import token_urlsafe

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse

from .registrar_sessions import session_generation
from .testing import EmailVerifiedClient, EmailVerifiedTestCase

User = get_user_model()


@override_settings(ROOT_URLCONF="config.enterprise_urls", LOGIN_URL="/accounts/login/")
class PeopleFormsTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.actor = User.objects.create_superuser("people-admin", password=None)
        cls.member = User.objects.create_user("ordinary-member", email="test@example.invalid")
        cls.business = Group.objects.create(name="销售团队")
        cls.owner = Group.objects.get(name="企业老板")
        cls.registrar = Group.objects.get(name="工厂登记员")
        cls.grant = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_business_data")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.actor)

    def test_branded_pages_and_account_creation_from_group(self):
        path = reverse("enterprise-account-add") + f"?from_group={self.business.pk}"
        response = self.client.get(path)
        self.assertContains(response, "织贸工作台")
        self.assertContains(response, "enterprise_portal/console.css")
        self.assertContains(response, "enterprise_portal/people_form.css")
        self.assertContains(response, "请先保存账号")
        self.assertContains(response, "身份与登录")
        self.assertContains(response, 'href="' + reverse("enterprise-login-security") + '"')
        self.assertContains(response, 'name="password1"')
        self.assertContains(response, 'name="groups"')
        self.assertNotContains(response, 'name="email"')
        self.assertNotContains(response, "/admin/")
        self.assertEqual(response.context["form"].initial["groups"], [self.business.pk])
        password = token_urlsafe(24)
        response = self.client.post(path, {"username": "sales-user", "password1": password,
                                          "password2": password, "groups": [self.business.pk]})
        self.assertRedirects(response, f"/enterprise/console/panes/members/?group={self.business.pk}",
                             fetch_redirect_response=False)
        account = User.objects.get(username="sales-user")
        self.assertTrue(account.check_password(password))
        self.assertFalse(account.email or account.is_staff or account.is_superuser)
        self.assertEqual(list(account.groups.all()), [self.business])
        entry = LogEntry.objects.get(user=self.actor, object_id=str(account.pk), action_flag=ADDITION)
        self.assertNotIn(password, entry.change_message)
        edit = reverse("enterprise-account-edit", args=[account.pk])
        response = self.client.post(edit, {"username": account.username, "groups": self.owner.pk,
                                           "user_permissions": [self.grant.pk]})
        self.assertRedirects(response, f"/enterprise/console/panes/accounts/?user={account.pk}",
                             fetch_redirect_response=False)
        self.assertEqual(list(account.groups.all()), [self.owner])
        self.assertEqual(list(account.user_permissions.all()), [self.grant])
        self.assertTrue(LogEntry.objects.filter(object_id=str(account.pk), action_flag=CHANGE).exists())

    def test_group_source_is_navigation_only_for_protected_or_elevated_groups(self):
        add = reverse("enterprise-account-add")
        self.business.permissions.add(self.grant)
        for group in (self.registrar, self.owner, Group.objects.get(name="服务运维员"),
                      Group.objects.create(name="工厂:甲"), self.business):
            page = self.client.get(add + f"?from_group={group.pk}")
            self.assertFalse(page.context["form"].initial.get("groups"))
            self.assertContains(page, f'href="/enterprise/console/panes/members/?group={group.pk}"')
        self.assertEqual(self.client.post(add + "?from_group=1&from_group=2", {}).status_code, 400)
        self.assertEqual(self.client.post(add + "?from_group=99999999", {}).status_code, 404)

    def test_account_group_guidance_distinguishes_factory_scope_and_order_duties(self):
        from datetime import date
        from .models import TradeAssignment, TradeOrder

        scope = Group.objects.create(name="工厂:甲")
        self.business.permissions.add(Permission.objects.get(
            content_type__app_label="enterprise_portal", codename="add_enterpriseentry"))
        add = reverse("enterprise-account-add")
        for source in (scope, self.business, self.owner):
            page = self.client.get(add, {"from_group": source.pk})
            self.assertFalse(page.context["form"].initial.get("groups"))
            self.assertContains(page, "只有无权限或仅可查看登记的普通自定义组才会预选")
            self.assertNotContains(page, "未撤回的任务")
        edit = reverse("enterprise-account-edit", args=[self.member.pk])
        self.member.groups.add(self.business, scope)
        order = TradeOrder.objects.create(owner=self.actor, number="HIDDEN-ORDER-232",
                                          customer="HIDDEN-BUYER-232", currency="CNY", due=date(2031, 1, 1))
        before = self.client.get(edit)
        TradeAssignment.objects.create(order=order, member=self.member, duty="stock")
        for page in (before, self.client.get(edit)):
            self.assertContains(page, "有登记权限的组和“工厂:简称”组")
            self.assertContains(page, "工厂登记员的归属")
            self.assertContains(page, "换厂不会撤回订单分工")
            self.assertContains(page, "企业老板、服务运维员和工厂登记员")
            self.assertContains(page, "恢复为可接任务的普通账号后，未撤回的任务会重新出现在“工序待办”")
            self.assertContains(page, "订单的“分配工作”")
            self.assertNotContains(page, "才会预选")
            for private in (order.number, order.customer, str(order.pk), "仓库收发"):
                self.assertNotContains(page, private)

    def test_partial_edit_preserves_grants_and_rechecks_actor(self):
        self.member.groups.add(self.business)
        self.member.user_permissions.add(self.grant)
        self.member.first_name = "丽"
        self.member.save()
        path = reverse("enterprise-account-edit", args=[self.member.pk]) + f"?from_group={self.business.pk}"
        response = self.client.post(path, {"username": self.member.username, "last_name": "李"})
        self.assertRedirects(response, f"/enterprise/console/panes/members/?group={self.business.pk}",
                             fetch_redirect_response=False)
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual((self.member.first_name, self.member.last_name), ("丽", "李"))
        self.assertEqual(list(self.member.groups.all()), [self.business])
        self.assertEqual(list(self.member.user_permissions.all()), [self.grant])
        User.objects.filter(pk=self.actor.pk).update(is_staff=False)
        self.assertEqual(self.client.post(path, {"username": "unexpected"}).status_code, 403)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "ordinary-member")

    def test_group_editor_preserves_or_explicitly_clears_permissions(self):
        add = reverse("enterprise-group-add")
        self.assertContains(self.client.get(add), 'href="/enterprise/console/panes/members/"')
        result = self.client.post(add, {"name": "产品审核", "permissions": [self.grant.pk]})
        group = Group.objects.get(name="产品审核")
        back = f"/enterprise/console/panes/members/?group={group.pk}"
        self.assertRedirects(result, back, fetch_redirect_response=False)
        edit = reverse("enterprise-group-edit", args=[group.pk])
        self.assertContains(self.client.get(edit), f'href="{back}"')
        self.assertRedirects(self.client.post(edit, {"name": "商品审核"}), back, fetch_redirect_response=False)
        self.assertEqual(list(group.permissions.all()), [self.grant])
        self.assertRedirects(self.client.post(edit, {"name": "商品审核", "present_permissions": "1"}),
                             back, fetch_redirect_response=False)
        self.assertFalse(group.permissions.exists())

    def test_preserves_login_identity_and_rejects_role_tampering(self):
        path = reverse("enterprise-account-edit", args=[self.member.pk])
        for key in ("email", "password", "is_superuser", "is_staff", "next"):
            self.assertEqual(self.client.post(path, {"username": "unexpected", key: "x"}).status_code, 400)
        self.assertEqual(self.client.post(path, {"username": "unexpected", "groups": self.registrar.pk}).status_code, 200)
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "ordinary-member")
        self.assertEqual(self.member.email, "test@example.invalid")
        self.assertFalse(self.member.groups.exists())
        self.assertFalse(LogEntry.objects.exists())
        self.member.groups.add(self.registrar)
        self.assertEqual(self.client.get(path).status_code, 403)
        for group in (self.registrar, self.owner, Group.objects.create(name="工厂:甲")):
            self.assertEqual(self.client.get(reverse("enterprise-group-edit", args=[group.pk])).status_code, 403)
        edit = reverse("enterprise-group-edit", args=[self.business.pk])
        self.assertEqual(self.client.post(edit, {"name": "工厂:测试"}).status_code, 200)
        self.business.refresh_from_db()
        self.assertEqual(self.business.name, "销售团队")

    def test_requires_verified_staff_and_model_grants(self):
        add = reverse("enterprise-account-add")
        no_verification = Client()
        no_verification.force_login(self.actor)
        self.assertIn(no_verification.get(add).status_code, (302, 403))
        checked = EmailVerifiedClient(enforce_csrf_checks=True)
        checked.force_login(self.actor)
        self.assertEqual(checked.post(add, {"username": "missing-token"}).status_code, 403)
        staff = User.objects.create_user("limited-manager", is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="auth",
                                                              codename__in=["view_user", "add_user"]))
        self.client.force_login(staff)
        self.assertEqual(self.client.get(add).status_code, 403)
        staff.user_permissions.add(Permission.objects.get(codename="change_user"))
        response = self.client.get(add)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "请先保存账号")
        self.assertContains(response, "请联系服务器超级管理员")
        self.assertNotContains(response, 'href="' + reverse("enterprise-login-security") + '"')
        self.assertEqual(self.client.get(reverse("enterprise-account-edit", args=[self.actor.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("enterprise-group-add")).status_code, 403)
        self.assertEqual(self.client.get(add + f"?from_group={self.business.pk}").status_code, 403)
        edit = reverse("enterprise-account-edit", args=[self.member.pk])
        self.assertEqual(self.client.post(edit, {"username": "injected", "groups": self.owner.pk}).status_code, 400)
        self.assertFalse(self.member.groups.exists())
        staff.groups.add(self.registrar)
        self.assertEqual(self.client.get(add).status_code, 403)

    def test_account_status_revokes_existing_sessions_without_changing_email(self):
        path = reverse("enterprise-account-edit", args=[self.member.pk])
        for active in (False, True):
            before = session_generation(self.member.pk)
            payload = {"username": self.member.username, "present_is_active": "1"}
            if active:
                payload["is_active"] = "on"
            self.assertEqual(self.client.post(path, payload).status_code, 302)
            self.member.refresh_from_db()
            self.assertEqual(self.member.is_active, active)
            self.assertEqual(self.member.email, "test@example.invalid")
            self.assertNotEqual(before, session_generation(self.member.pk))
