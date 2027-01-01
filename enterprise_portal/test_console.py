from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import override_settings
from .testing import EmailVerifiedTestCase as TestCase


@override_settings(ROOT_URLCONF="config.enterprise_urls", LOGIN_URL="/accounts/login/")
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
            self.assertContains(response, "「公网发布」按钮或「设置 → 公网发布」页面")
            self.assertContains(response, "复制公司连接")
            self.assertContains(response, "包含公司标识的完整链接")
            self.assertNotContains(response, "将下列地址填入")

        self.assertContains(http_response, "发布并验证 HTTPS")

        for http_text in (
            "<p>其他设备无法通过当前 HTTP 地址连接。</p>",
            "填写维护人员已准备好的 HTTPS 地址",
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

    @override_settings(ALLOWED_HOSTS=["127.0.0.1", "trade.fixture.test"])
    def test_server_overview_separates_connection_status_from_publication_setup(self):
        self.client.force_login(self.owner)
        overview = "/enterprise/console/panes/overview/"
        local = self.client.get(overview, HTTP_HOST="127.0.0.1:27849")
        secure = self.client.get(overview, secure=True, HTTP_HOST="trade.fixture.test")
        self.assertContains(local, "此地址仅供本机使用")
        self.assertNotContains(local, "公网发布")
        self.assertContains(secure, "包含公司标识的完整链接")
        for response in (local, secure):
            self.assertNotContains(response, "Cloudflare 一键发布")
            self.assertNotContains(response, "填写令牌")
        base = "/enterprise/console/"
        self.assertContains(self.client.get(base, HTTP_HOST="127.0.0.1:27849"), '<details class="connection-guide">')
        self.assertNotContains(self.client.get(base, secure=True, HTTP_HOST="trade.fixture.test"), "connection-guide")
        staff = get_user_model().objects.create_user("synthetic-readonly", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_user"))
        self.client.force_login(staff)
        self.assertNotContains(self.client.get(base, HTTP_HOST="127.0.0.1:27849"), "connection-guide")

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

    def test_account_permission_scope_explains_order_duties_without_disclosing_them(self):
        from datetime import date
        from .models import TradeAssignment, TradeOrder

        member = get_user_model().objects.create_user("synthetic-order-worker")
        self.client.force_login(self.owner)
        base = "/enterprise/console/panes/"
        link = f"{base}permissions/?user={member.pk}#permissions"
        directory = self.client.get(base + "members/?all=1")
        self.assertContains(directory, f'href="{link}"')
        before = self.client.get(link)
        order = TradeOrder.objects.create(owner=self.owner, number="PRIVATE-ORDER-226",
                                          customer="PRIVATE-CUSTOMER-226", currency="CNY", due=date(2031, 1, 1))
        TradeAssignment.objects.create(member=member, order=order, duty="stock")
        after = self.client.get(link)
        self.assertEqual(before.context["permission_rows"], after.context["permission_rows"])
        for page in (before, after, self.client.get("/enterprise/console/", {"user": member.pk})):
            self.assertEqual(page.context["selected_account"], member)
            for private in (order.number, order.customer, str(order.pk)):
                self.assertNotContains(page, private)
            self.assertContains(page, "本表不列出按订单分配的工作", count=1)
            self.assertContains(page, "“当前分工”")
            self.assertContains(page, "“工序待办”")
        self.assertNotContains(self.client.get(base + "groups/"), "本表不列出按订单分配的工作")
        self.client.force_login(member)
        self.assertContains(self.client.get("/enterprise/workbench/panes/trade-tasks/"), order.number)
        self.assertEqual(self.client.get(link).status_code, 403)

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
        self.assertEqual(len(response.context["permission_rows"]), 34)
        self.assertEqual(sum(len(section["rows"]) for section in response.context["permission_sections"]), 34)
        self.assertNotContains(response, "其他权限")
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
        response = self.client.get("/enterprise/console/")
        self.assertNotContains(response, 'href="/admin/auth/user/"')
        self.assertNotContains(response, 'href="/admin/auth/group/"')

    def test_permissions_are_grouped_searchable_and_describe_existing_actions(self):
        self.client.force_login(self.owner)
        response = self.client.get("/enterprise/console/", {"user": self.registrar.pk})
        for text in (
            'id="effective-permission-filter"', "登记记录与工厂范围", "商品、批次与生产",
            "客户与商业资料", "人员与授权", "连接与系统维护", "未接入能力",
            "查看批次详情、商品版本和已确认批次 CSV", "确认待确认批次",
            "数据范围见各权限项说明", "实际授权记录与组合限制", "用户组权限预览",
            "清空搜索可恢复全部权限", "data-permission-row",
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "新增或修改账号（按 Django admin 单项授权）")

    def test_account_lookup_paginates_and_preserves_selection_without_extra_admin_actions(self):
        users = [get_user_model().objects.create_user(f"synthetic-account-{index:02d}") for index in range(27)]
        self.client.force_login(self.owner)
        owner_group = Group.objects.get(name="企业老板")
        response = self.client.get("/enterprise/console/panes/accounts/", {
            "q": "synthetic-account", "page": "2", "user": self.registrar.pk, "group": owner_group.pk,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["accounts_page"].number, 2)
        self.assertEqual(response.context["account_query_count"], 27)
        self.assertContains(response, f'name="user" value="{self.registrar.pk}"')
        selected_group_id = response.context["group_projection"]["group"].pk
        self.assertContains(response, "第 2 / 2 页")
        self.assertContains(response, f'href="?q=synthetic-account&amp;page=1&amp;user={self.registrar.pk}&amp;group={selected_group_id}#accounts"')
        self.assertContains(response, f'href="/enterprise/console/panes/permissions/?user={users[25].pk}&amp;q=synthetic-account&amp;group={selected_group_id}#permissions"')
        self.assertContains(response, self.registrar.username)
        self.assertNotContains(response, 'href="/admin/auth/user/add/"')
        self.assertNotContains(response, 'href="/admin/auth/group/add/"')
        self.assertNotContains(response, 'href="/admin/auth/group/"')

    def test_view_only_staff_gets_only_existing_view_links_and_console_anchors_exist(self):
        staff = get_user_model().objects.create_user("synthetic-view-only", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_user"))
        self.client.force_login(staff)
        response = self.client.get("/enterprise/console/")
        self.assertContains(response, 'href="/enterprise/console/panes/accounts/">查看账号</a>')
        self.assertNotContains(response, 'href="/admin/')
        self.assertNotContains(response, 'href="/enterprise/console/people/accounts/new/')
        self.assertNotContains(response, 'href="/admin/auth/user/add/"')
        self.assertNotContains(response, 'href="/admin/auth/user/">查看和修改账号</a>')
        self.assertNotContains(response, 'href="/admin/auth/user/">修改账号</a>')
        self.assertNotContains(response, 'href="/admin/auth/group/">')
        self.assertNotContains(response, 'href="/admin/auth/user/add/"')
        self.assertNotContains(response, 'id="operations"')
        self.assertNotContains(response, 'src="/static/enterprise_portal/console.js"')
        links = response.content.decode()
        for anchor in ("accounts", "permissions", "personal-client-address-title"):
            self.assertIn(f'href="#{anchor}"', links)
            self.assertIn(f'id="{anchor}"', links)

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
        self.assertContains(response, "用户组权限预览")
        self.assertContains(response, "工厂范围组")
        self.assertContains(response, "查看实际授权记录与组合限制")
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

    def test_people_directory_filters_members_and_preserves_role_boundaries(self):
        member = get_user_model().objects.create_user("member-example")
        group = Group.objects.create(name="sales-test")
        member.groups.add(group)
        base = "/enterprise/console/panes/"
        self.client.force_login(self.owner)
        response = self.client.get(base + "members/", {"group": group.pk})
        self.assertContains(response, member.username)
        self.assertNotContains(response, self.registrar.username)
        self.assertContains(response, f'permissions/?user={member.pk}')
        self.assertNotContains(response, '/admin/auth/')
        self.assertNotContains(response, 'people/accounts/new/')
        self.assertContains(self.client.get(base + "members/?all=1"), self.registrar.username)
        self.assertContains(self.client.get(base + "overview/"), 'id="personal-client-address"')
        self.assertNotContains(self.client.get(base + "overview/"), 'id="accounts"')
        self.client.force_login(self.registrar)
        for pane in ("members", "overview"):
            self.assertEqual(self.client.get(f"{base}{pane}/").status_code, 403)
