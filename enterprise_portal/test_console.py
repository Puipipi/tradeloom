from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import override_settings
from .testing import EmailVerifiedTestCase as TestCase
from django.urls import include, path

urlpatterns = [path("enterprise/console/", include("enterprise_portal.console_urls"))]


@override_settings(ROOT_URLCONF=__name__, LOGIN_URL="/accounts/login/")
class EnterpriseConsoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        User = get_user_model()
        cls.owner = User.objects.create_user("synthetic-owner")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.registrar = User.objects.create_user("synthetic-factory")
        cls.registrar.groups.add(Group.objects.get(name="工厂登记员"))

    def test_console_requires_login_and_owner_policy(self):
        self.assertEqual(self.client.get("/enterprise/console/").status_code, 302)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/console/").status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post("/enterprise/console/").status_code, 405)

    def test_component_routes_render_only_relevant_controls(self):
        base = "/enterprise/console/panes/"
        components = {
            "accounts": 'id="accounts"', "groups": 'id="group-permissions"',
            "permissions": 'id="permissions"', "database": 'id="database"',
            "credentials": 'id="credential-form"', "assistant": 'id="assistant"',
        }
        self.assertEqual(self.client.get(f"{base}accounts/").status_code, 302)
        self.client.force_login(self.owner)
        for component, section in components.items():
            with self.subTest(component=component):
                response = self.client.get(f"{base}{component}/")
                self.assertContains(response, section)
                self.assertNotContains(response, 'class="sidebar"')
                self.assertNotContains(response, 'id="ssh-policy"')
                self.assertNotContains(response, 'id="personal-client-address-title"')
                for other_section in set(components.values()) - {section}:
                    self.assertNotContains(response, other_section)
        self.assertEqual(self.client.get(f"{base}website/").status_code, 404)
        self.assertEqual(self.client.post(f"{base}assistant/").status_code, 405)

    @override_settings(ALLOWED_HOSTS=["127.0.0.1", "trade.fixture.test"])
    def test_personal_client_address_uses_current_origin_and_connection_guidance(self):
        self.client.force_login(self.owner)
        http_response = self.client.get("/enterprise/console/?ignored=yes", HTTP_HOST="127.0.0.1:27849")
        https_response = self.client.get(
            "/enterprise/console/?ignored=yes", secure=True, HTTP_HOST="trade.fixture.test",
        )
        self.assertContains(http_response, 'value="http://127.0.0.1:27849" readonly')
        self.assertContains(https_response, 'value="https://trade.fixture.test" readonly')

        for response in (http_response, https_response):
            self.assertContains(response, "工作台工具 → 个人端连接地址")
            self.assertContains(response, "复制公司连接")
            self.assertContains(response, "包含公司标识的完整链接")
            self.assertNotContains(response, "将下列地址填入")

        for http_text in (
            "<p>其他设备无法通过当前 HTTP 地址连接。</p>",
            "填入公司已配置的 HTTPS 地址",
            "验证并启用 HTTPS",
            "本机 HTTP 地址（仅限同一台电脑）",
            "如果织贸个人端和服务端在同一台电脑上",
        ):
            self.assertContains(http_response, http_text)
            self.assertNotContains(https_response, http_text)
        self.assertContains(https_response, "当前控制台的 HTTPS 地址")
        self.assertContains(https_response, "如果公司已启用 HTTPS")
        self.assertNotContains(http_response, "当前控制台的 HTTPS 地址")
        self.assertNotContains(http_response, "如果公司已启用 HTTPS")

    def test_pane_navigation_preserves_account_selection_and_group_controls(self):
        base = "/enterprise/console/panes/"
        factory = Group.objects.create(name="工厂:组件合成")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f"{base}accounts/"), f'href="{base}permissions/?user={self.registrar.pk}#permissions"')
        self.assertContains(self.client.get(f"{base}permissions/", {"user": self.registrar.pk}), self.registrar.username)
        self.assertEqual(self.client.get(f"{base}permissions/", {"user": "invalid"}).status_code, 404)
        self.assertContains(self.client.get(f"{base}groups/", {"group": factory.pk}), factory.name)
        database = self.client.get(f"{base}database/")
        self.assertContains(database, "数据库类型")
        self.assertContains(database, "正常")
        self.assertContains(database, f'href="{base}database/"')

    def test_component_permissions_follow_account_and_operations_policy(self):
        base = "/enterprise/console/panes/"
        technician = get_user_model().objects.create_user("synthetic-pane-tech")
        technician.user_permissions.add(Permission.objects.get(codename="use_server_operations"))
        staff = get_user_model().objects.create_user("synthetic-pane-staff", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_user"))
        self.registrar.groups.add(Group.objects.get(name="企业老板"))
        all_components = {"accounts", "groups", "permissions", "database", "credentials", "assistant"}
        for user, allowed in ((technician, {"database", "assistant"}), (staff, {"accounts", "permissions"}), (self.registrar, set())):
            self.client.force_login(user)
            for component in all_components:
                with self.subTest(user=user.username, component=component):
                    self.assertEqual(self.client.get(f"{base}{component}/").status_code, 200 if component in allowed else 403)

    def test_owner_can_inspect_user_and_group_permissions_without_management_link(self):
        self.client.force_login(self.owner)
        response = self.client.get("/enterprise/console/", {"user": self.registrar.pk})
        self.assertContains(response, "synthetic-factory")
        self.assertContains(response, "Windows 与 SSH 权限")
        self.assertContains(response, "工厂登记员")
        self.assertNotContains(response, 'href="/admin/auth/user/"')
        self.assertNotContains(response, 'value="secret"')
        self.assertEqual(self.client.get("/enterprise/console/", {"user": "invalid"}).status_code, 404)
        self.assertEqual(self.client.get("/enterprise/console/", {"user": 999999}).status_code, 404)

    def test_staff_owner_retains_existing_admin_entry(self):
        self.owner.is_staff = True
        self.owner.save(update_fields=["is_staff"])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/enterprise/console/"), 'href="/admin/auth/user/"')

    def test_technician_gets_operations_without_account_inventory_or_credential_form(self):
        technician = get_user_model().objects.create_user("synthetic-technician")
        from enterprise_portal.models import EnterpriseEntry
        permission, _ = Permission.objects.get_or_create(
            codename="use_server_operations",
            content_type=ContentType.objects.get_for_model(EnterpriseEntry),
            defaults={"name": "Synthetic operations permission"},
        )
        technician.user_permissions.add(permission)
        self.client.force_login(technician)
        response = self.client.get("/enterprise/console/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "synthetic-owner")
        self.assertNotContains(response, 'id="accounts"')
        self.assertContains(response, 'data-can-manage="false"')

    def test_registrar_cannot_enter_even_with_staff_or_superuser_flag(self):
        self.registrar.is_staff = True
        self.registrar.is_superuser = True
        self.registrar.save(update_fields=["is_staff", "is_superuser"])
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/console/").status_code, 403)

    def test_owner_selects_group_matrix_and_sees_real_permission_sources(self):
        factory = Group.objects.create(name="工厂:矩阵合成")
        self.registrar.groups.add(factory)
        self.client.force_login(self.owner)
        response = self.client.get("/enterprise/console/", {"group": factory.pk, "user": self.registrar.pk})
        self.assertContains(response, "用户组权限矩阵")
        self.assertContains(response, "工厂范围组")
        self.assertContains(response, "所选账号的授权来源")
        self.assertContains(response, "enterprise_portal.add_enterpriseentry")
        rows = {row["key"]: row for row in response.context["group_projection"]["rows"]}
        self.assertFalse(rows["records"]["read"])
        self.assertFalse(rows["operations"]["read"])
        self.assertEqual(self.client.get("/enterprise/console/", {"group": "invalid"}).status_code, 404)

    def test_group_projection_reuses_actual_policy_not_group_name(self):
        from .policy import group_permission_projection, permission_rows
        group = Group.objects.create(name="自定义:合成")
        user = get_user_model().objects.create_user("synthetic-projection")
        user.groups.add(group)
        self.assertEqual(group_permission_projection(group)["rows"], permission_rows(user))
        group.permissions.add(Permission.objects.get(codename="use_server_operations"))
        fresh = get_user_model().objects.get(pk=user.pk)
        self.assertEqual(group_permission_projection(group)["rows"], permission_rows(fresh))
        self.assertTrue(next(row for row in permission_rows(fresh) if row["key"] == "operations")["read"])
        # A fixed role whose explicit grants were removed must not regain them by previewing it.
        owner_group = Group.objects.get(name="企业老板")
        owner_group.permissions.clear()
        self.assertFalse(next(row for row in group_permission_projection(owner_group)["rows"] if row["key"] == "operations")["read"])

    def test_owner_scope_does_not_imply_record_read_permission(self):
        from .policy import permission_rows, visible_entries
        group = Group.objects.get(name="企业老板")
        group.permissions.remove(Permission.objects.get(codename="view_enterpriseentry"))
        user = get_user_model().objects.get(pk=self.owner.pk)
        row = next(row for row in permission_rows(user) if row["key"] == "factories")
        self.assertFalse(row["read"])
        self.assertTrue(row["write"])
        self.assertFalse(visible_entries(user).exists())

    def test_technician_cannot_request_or_enumerate_group_projection(self):
        technician = get_user_model().objects.create_user("synthetic-group-tech")
        technician.user_permissions.add(Permission.objects.get(codename="use_server_operations"))
        self.client.force_login(technician)
        response = self.client.get("/enterprise/console/")
        self.assertNotContains(response, 'id="group-permissions"')
        self.assertNotContains(response, "查看用户组与成员")
        self.assertEqual(self.client.get("/enterprise/console/", {"group": Group.objects.first().pk}).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/console/", {"group": Group.objects.first().pk}).status_code, 403)
