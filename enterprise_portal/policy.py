"""Application authorization; never represents PostgreSQL table grants or OS ACLs."""
from django.db.models import Q
from .models import EnterpriseEntry


_FIXED_ROLES = frozenset(("企业老板", "工厂登记员", "服务运维员"))


def _role_names(user):
    if not user.is_authenticated or not user.is_active:
        return set()
    return set(user.groups.filter(name__in=_FIXED_ROLES).values_list("name", flat=True))


def _owner(user, names):
    return bool(user.is_authenticated and user.is_active and "工厂登记员" not in names and (
        user.is_superuser or ("企业老板" in names
        and user.has_perm("enterprise_portal.view_business_data")
        and user.has_perm("enterprise_portal.view_all_enterpriseentry"))))


def is_enterprise_owner(user):
    return _owner(user, _role_names(user))


def _workflows(owner, names):
    return owner and "服务运维员" not in names


def can_view_business_workflows(user):
    names = _role_names(user)
    return _workflows(_owner(user, names), names)


def capability_policy(user):
    return _capabilities(user, _role_names(user))


def _capabilities(user, names):
    active = bool(user.is_authenticated and user.is_active)
    owner = _owner(user, names)
    owner_workflows = _workflows(owner, names)
    registrar = active and "工厂登记员" in names
    ops = active and not registrar and (owner or user.has_perm("enterprise_portal.use_server_operations"))
    diagnostic_role = "服务运维员" in names or (
        not owner and user.has_perm("enterprise_portal.use_server_operations"))
    business_allowed = active and not registrar and not diagnostic_role
    capabilities = {
        "business_data": business_allowed and user.has_perm("enterprise_portal.view_business_data"),
        "customer_data": business_allowed and (owner or user.has_perm("workbench.view_customer")),
        "quotation_data": business_allowed and (owner or (
            user.has_perm("workbench.view_customer") and user.has_perm("workbench.view_customerevent"))),
        "records_read": active and user.has_perm("enterprise_portal.view_enterpriseentry"),
        "records_create": active and user.has_perm("enterprise_portal.add_enterpriseentry"),
        "records_all_factories": owner,
        "records_read_all_factories": owner and user.has_perm("enterprise_portal.view_enterpriseentry"),
        "records_create_all_factories": owner and user.has_perm("enterprise_portal.add_enterpriseentry"),
        "owner_tools": owner, "privileged_ai": ops, "local_workbench": owner, "erpnext_status": owner,
        "server_ops": ops,
    }
    capabilities["batch_detail"] = capabilities["business_data"] and owner_workflows
    capabilities["batch_confirm"] = capabilities["batch_detail"] and user.has_perm(
        "enterprise_portal.confirm_product_batch",
    )
    capabilities["batch_product_edit"] = capabilities["batch_detail"] and user.has_perm(
        "enterprise_portal.edit_batch_product_facts",
    )
    capabilities["workbook_requirement_read"] = owner_workflows
    capabilities["workbook_requirement_edit"] = owner_workflows and user.has_perm("enterprise_portal.edit_workbook_requirement")
    capabilities["workbook_requirement_confirm"] = owner_workflows and user.has_perm("enterprise_portal.confirm_workbook_requirement")
    capabilities["workbook_plan_edit"] = owner_workflows and user.has_perm("enterprise_portal.edit_workbook_execution_plan")
    capabilities["customer_insights"] = capabilities["customer_data"] and owner_workflows
    capabilities["customer_alias_data"] = capabilities["customer_data"] and (
        capabilities["customer_insights"] or user.has_perm("workbench.view_customeralias")
    )
    insights = capabilities["customer_insights"]
    capabilities["customer_event_create"] = insights and user.has_perm("workbench.add_customerevent")
    capabilities["customer_alias_create"] = capabilities["customer_event_create"] and user.has_perm("workbench.add_customeralias")
    capabilities["customer_alias_decide"] = insights and user.has_perm("workbench.change_customeralias")
    capabilities["customer_alias_reassign"] = insights and user.has_perm("workbench.change_customeralias")
    capabilities["customer_merge"] = insights and user.has_perm("workbench.change_customer")
    capabilities["customer_create_from_alias"] = capabilities["customer_alias_decide"] and user.has_perm("workbench.add_customer")
    capabilities["customer_action_decide"] = insights and user.has_perm("workbench.change_customeraction")
    # The existing API also returns source text, production instructions, payment
    # amounts and optional ERPNext data. Keep its accepted Owner-only boundary.
    capabilities["order_followup"] = owner_workflows and capabilities["business_data"]
    return capabilities


def visible_entries(user):
    qs = EnterpriseEntry.objects.select_related("task", "created_by", "factory_group")
    caps = capability_policy(user)
    if not caps["records_read"]:
        return qs.none()
    if caps["records_all_factories"]:
        return qs
    factories = user.groups.filter(name__startswith="工厂:")
    return qs.filter(Q(created_by=user, factory_group__isnull=True) | Q(factory_group__in=factories)).distinct()


def permission_rows(user):
    """Safe effective app policy metadata, without account inventories or secrets."""
    caps = capability_policy(user)
    owner = is_enterprise_owner(user)
    definitions = [
        ("records", "工厂登记记录", "records_read", "records_create", "全部工厂登记记录" if caps["records_all_factories"] else "本人私有记录及所属工厂组记录"),
        ("business", "服务端批次与商品资料", "business_data", None, "企业数据库 Task/Product 固定字段只读；不含商品价格或个人本地工作台数据"),
        ("batch_confirmation", "批次确认与商品版本", "batch_detail", "batch_confirm", "企业老板且有批次确认权限；可确认待确认批次并处理旗下商品版本，已确认批次可导出 CSV"),
        ("batch_product_facts", "批次商品资料", "batch_detail", "batch_product_edit", "企业老板可查看同批商品及其现有图片；修改六个商品字段需批次商品编辑权限，保存后批次重新待确认"),
        ("workbook_requirement_edit", "工作簿生产要求", "workbook_requirement_read", "workbook_requirement_edit", "仅本人工作簿候选的生产要求、修订和文字依据"),
        ("workbook_requirement_confirm", "工作簿生产要求确认", "workbook_requirement_read", "workbook_requirement_confirm", "仅本人已补齐出处的当前生产要求版本"),
        ("workbook_execution_plans", "工作簿物料与工序计划", "workbook_requirement_read", "workbook_plan_edit", "仅本人已确认的生产要求版本；计划始终为草稿"),
        ("order_followup", "订单与生产跟进", "order_followup", None, "完整订单编号精确查询；完整响应含客户来源原文、生产指令、回款及可选 ERPNext 记录，本轮仅具备业务数据和工作流权限的老板可读；只读，不写入订单或 ERP"),
        ("erpnext_status", "ERPNext 连接状态", "erpnext_status", None, "企业老板可检查服务端已配置的 ERPNext 连接并读取状态；不显示连接配置或凭据"),
        ("customer_directory", "服务端客户名录", "customer_data", None, "当前未合并客户名称与时间；不含联系方式、备注或原始来源"),
        ("customer_aliases", "已确认客户别名", "customer_alias_data", None, "个人端可查询已确认别名及其当前归并后的客户；需具备客户名录权限"),
        ("customer_insights", "客户洞察", "customer_insights", None, "企业老板只读已登记事件的类型、日期和数量、最近订单日期、已存跟进建议及状态；不含完整订单、金额、备注与原始来源"),
        ("customer_event_create", "商业候选事件登记", "customer_insights", "customer_event_create", "企业老板且有新增客户事件权限；仅当前有效商业候选"),
        ("customer_alias_create", "生成待确认客户别名", "customer_insights", "customer_alias_create", "在商业候选事件登记权限之外，另须新增客户别名权限"),
        ("customer_alias_decide", "商业候选别名确认与拒绝", "customer_insights", "customer_alias_decide", "企业老板且有修改客户别名权限；仅待确认别名"),
        ("customer_alias_reassign", "已确认客户别名改派", "customer_insights", "customer_alias_reassign", "企业老板且有修改客户别名权限；仅改派当前客户下的已确认别名，影响新登记事件"),
        ("customer_merge", "客户合并", "customer_insights", "customer_merge", "企业老板且有修改客户权限；所选客户合并入当前客户，保留原始记录"),
        ("customer_create_from_alias", "确认别名并新建客户", "customer_insights", "customer_create_from_alias", "另须新增客户权限"),
        ("customer_action_decide", "客户跟进建议与状态处理", "customer_insights", "customer_action_decide", "企业老板且有修改客户跟进权限；仅为当前客户生成规则建议或处理其状态"),
        ("quotation_records", "来源报价记录数值", "quotation_data", None, "确认客户关系及有效商业来源快照中的单价/金额/币种；非商品价目或ERP，不推算数量/价格"),
        ("factories", "其他工厂登记", "records_read_all_factories", "records_create_all_factories", "老板具备登记读取权限时可读全部工厂；具备创建权限时可向任意合法工厂新增；不代表可修改或删除现有记录"),
        ("operations", "服务状态、网站与凭据状态", "server_ops", None, "老板或显式授权技术员的只读安全诊断"),
        ("credentials", "固定凭据槽管理", "server_ops", "owner_tools", "老板可录入及删除；技术员仅看配置状态；均无秘密回读"),
        ("website_notice", "企业网站公告后台", "server_ops", "owner_tools", "老板可确认发布、替换或撤下；授权技术员仅查看；登记员只在登录网站阅读公告，无后台入口"),
        ("cloudflare", "Cloudflare 网站操作", "server_ops", "owner_tools", "仅已配置 Zone 状态；老板显式确认单资源清理，提交重新核权核站点；不含 DNS 或任意网站写入"),
        ("assistants", "服务端助手与 agent", "privileged_ai", None, "老板或显式授权技术员可用固定诊断；登记员账号状态管理仅限现有安装管理员，须提案后明确确认；无任意命令或凭据回读"),
        ("workbench", "完整本地工作台", "local_workbench", None, "离线本地文件系统；不下发服务数据库凭据或受限数据"),
    ]
    rows = [{"key": key, "label": label, "read": bool(caps.get(read)), "write": bool(caps.get(write)),
             "scope": scope, "status": "application_policy", "group_label": "有效应用权限"}
            for key, label, read, write, scope in definitions]
    from .registrar_setup import can_manage_registrars
    registrar_manager = can_manage_registrars(user)
    rows.append({"key": "registrar_assistant", "label": "助手内登记员账号状态管理", "read": registrar_manager,
                 "write": registrar_manager, "scope": "仅现有工厂与登记员设置权限的安装管理员；查询普通登记员并提案启停，确认时重验账号、工厂、权限和当前状态；不改密码、邮箱或工厂分配。普通老板、技术员和登记员无此权限。",
                 "status": "application_policy", "group_label": "管理权限"})
    rows.extend([
        {"key": "erp_customer_prices", "label": "完整 ERP 与商品价目", "read": False, "write": False, "scope": "未接外部ERP或商品价格表；本地来源报价不代表ERP/正式售价", "status": "not_connected", "group_label": "业务边界"},
        {"key": "business_agents", "label": "业务 AI agent", "read": False, "write": False, "scope": "未接入企业业务 agent；安装管理员的登记员账号启停属于本地确定的有限管理动作，不代表 ERP 或业务 agent 已接入", "status": "not_connected", "group_label": "业务边界"},
        {"key": "windows_login", "label": "Windows / SSH 登录授权", "read": False, "write": False, "scope": "由 Windows、ACL 和 OpenSSH 执行；网页不授系统登录。本机管理员可用 Manage-SshAccess.ps1 管理预配置专用组成员，成员身份不等于可登录", "status": "external_not_connected", "group_label": "外部权限边界"},
        {"key": "ssh", "label": "SSH 磁盘策略检查", "read": caps["server_ops"], "write": False, "scope": "仅查询 sshd 状态与默认配置声明；老板可显式查看声明名称，技术员仅摘要；不代表登录授权或运行时生效策略", "status": "read_only_policy", "group_label": "外部权限边界"},
        {"key": "accounts", "label": "用户账户", "read": bool(owner or (not user.groups.filter(name="工厂登记员").exists() and user.is_active and user.is_staff and user.has_perm("auth.view_user"))), "write": bool(not user.groups.filter(name="工厂登记员").exists() and user.is_active and user.is_staff and user.has_perm("auth.change_user")), "scope": "Django admin 原有逐项权限；老板角色不增加管理权限", "status": "django_admin", "group_label": "管理权限"},
        {"key": "groups", "label": "用户组", "read": bool(owner or (not user.groups.filter(name="工厂登记员").exists() and user.is_active and user.is_staff and user.has_perm("auth.view_group"))), "write": bool(not user.groups.filter(name="工厂登记员").exists() and user.is_active and user.is_staff and user.has_perm("auth.change_group")), "scope": "Django admin 原有用户组逐项权限", "status": "django_admin", "group_label": "管理权限"},
    ])
    return rows


def group_permission_projection(group):
    """Evaluate existing policy for one actual group on an ordinary active account.

    This is a contribution preview, not an authorization decision for any member.
    Staff, superuser, direct grants and other memberships are deliberately absent.
    """
    from django.contrib.auth.models import Group
    permissions = {f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.all()}

    class Principal:
        is_authenticated = True
        is_active = True
        is_staff = False
        is_superuser = False
        groups = Group.objects.filter(pk=group.pk)

        def has_perm(self, permission):
            return permission in permissions

    if group.name.startswith("工厂:"):
        meaning = "工厂范围组：工厂范围身份本身只扩展所属工厂共享记录范围；显式授予的 Permission 仍另行计算，仍须具备登记读取/创建授权。"
    elif group.name in {"企业老板", "工厂登记员", "服务运维员"}:
        meaning = "固定角色：按当前实际权限声明及既有角色规则计算，名称本身不补发缺失权限。"
    else:
        meaning = "自定义组：名称没有内置企业含义；只计算实际授予的权限，不推断额外能力。"
    return {"group": group, "meaning": meaning, "permissions": sorted(permissions),
            "rows": permission_rows(Principal())}


def policy_payload(user):
    caps = capability_policy(user)
    return {"configuration_conflict": user.groups.filter(name="工厂登记员").exists() and user.groups.filter(name="企业老板").exists(), "role": "owner" if is_enterprise_owner(user) else "registrar" if user.groups.filter(name="工厂登记员").exists() else "member",
            "permissions": sorted(user.get_all_permissions()),
            "direct_permissions": sorted(user.get_user_permissions()),
            "group_permissions": sorted(user.get_group_permissions()),
            "authorization_layer": "django_application_policy_not_database_grants", "capabilities": caps,
            "permission_rows": permission_rows(user)}


def can_use_server_operations(user):
    return capability_policy(user)["server_ops"]


def workbench_projection(caps, *, registrar, conflict, workflows, owner, console, can_view_accounts, can_maintain_login):
    """Fixed desktop surface identifiers, derived from the actual route capabilities."""
    if conflict:
        return {"personal": [], "server": [], "agents": []}
    personal = ["records"] if caps["records_read"] or caps["records_create"] else []
    if registrar:
        return {"personal": personal, "server": [], "agents": []}
    for allowed, surface in (
        (caps["business_data"], "products"),
        (caps["customer_data"], "customers"),
        (caps["quotation_data"], "quotations"),
        (caps["order_followup"] and caps["business_data"], "orders"),
        (workflows, "workflows"),
        (owner, "deliveries"),
        (owner and workflows, "trade-operations"),
        (caps.get("trade_tasks") and not owner, "trade-tasks"),
    ):
        if allowed:
            personal.append(surface)
    server = ["console"] if console else []
    for allowed, surface in (
        (can_view_accounts, "accounts"),
        (owner, "groups"),
        (can_view_accounts, "permissions"),
        (caps["server_ops"], "database"),
        (caps["server_ops"], "connections"),
        (caps["server_ops"], "operations"),
        (owner, "credentials"),
        (can_maintain_login, "login-security"),
    ):
        if console and allowed:
            server.append(surface)
    return {
        "personal": personal,
        "server": server,
        "agents": ["server-operations"] if caps["server_ops"] and caps["privileged_ai"] else [],
    }


def trade_member(user):
    return _eligible_member(user) and not user.groups.filter(name__in=_FIXED_ROLES).exists()


def _eligible_member(user):
    return (user.is_authenticated and user.is_active and not user.is_staff
            and not user.is_superuser and not user.has_perm("enterprise_portal.use_server_operations"))


def ui_policy_snapshot(user):
    """Authorization metadata only: no business rows, credentials or providers."""
    import hashlib
    import json
    # Use the same fresh group rows for this decision and its revision only.
    groups = list(user.groups.order_by("pk").values_list("pk", "name"))
    names = {name for _, name in groups}
    caps = _capabilities(user, names)
    from .trade_domains import active_assignments, for_owner
    assignments = list(active_assignments(user).order_by("pk").values_list(
        "pk", "order_id", "duty")) if _eligible_member(user) and names.isdisjoint(_FIXED_ROLES) else []
    caps["trade_tasks"] = bool(assignments)
    # Match the account lifetime used for assistant storage, even if an ID is reused.
    state = {"duties": [(pk, str(order), duty) for pk, order, duty in assignments],
             "user": user.pk, "joined": user.date_joined.isoformat(),
             "active": user.is_active, "staff": user.is_staff,
             "superuser": user.is_superuser, "groups": groups,
             "permissions": sorted(user.get_all_permissions()), "capabilities": caps}
    if _workflows(caps["owner_tools"], names):
        phase = for_owner(user.pk)
        if phase.revision:
            state["trade_phase"] = (phase.mode, phase.revision)
    revision = hashlib.sha256(json.dumps(state, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    registrar = "工厂登记员" in names
    owner = caps["owner_tools"]
    conflict = registrar and "企业老板" in names
    can_view_accounts = owner or (user.is_active and user.is_staff and user.has_perm("auth.view_user"))
    console = user.is_active and not registrar and bool(caps["server_ops"] or can_view_accounts)
    return {
        "ui_revision": revision,
        "capabilities": caps,
        "console_access": console,
        "role": "owner" if owner else "registrar" if registrar else "member",
        "configuration_conflict": conflict,
        "workbench": workbench_projection(
            caps, registrar=registrar, conflict=conflict, workflows=_workflows(owner, names),
            owner=owner, console=console, can_view_accounts=can_view_accounts,
            can_maintain_login=user.is_active and user.is_superuser,
        ),
    }


def live_policy_context(request):
    if not request.user.is_authenticated or request.session.get("_tradeloom_local_console") is not None:
        return {}
    revision = getattr(request, "enterprise_policy_revision", None)
    return {"enterprise_policy_revision": revision or ui_policy_snapshot(request.user)["ui_revision"]}
