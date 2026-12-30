"""Read-only account and effective-access overview for enterprise owners."""
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from .policy import is_enterprise_owner, permission_rows, group_permission_projection
from .registrar_setup import can_manage_registrars
from .local_owner import LOCAL_OWNER
from .operations import can_use_server_operations, execute


PANE_PERMISSIONS = {
    "overview": "console",
    "members": "owner",
    "accounts": "accounts",
    "groups": "owner",
    "permissions": "accounts",
    "database": "operations",
    "operations": "operations",
    "connections": "operations",
    "credentials": "owner",
    "assistant": "operations",
}

# Presentation labels only. These describe the existing policy rows; they do not
# grant permissions or change the policy payload's stable keys and meanings.
PERMISSION_UI = {
    "records": ("登记记录与工厂范围", "查看获准范围内的登记记录", "新增登记记录"),
    "factories": ("登记记录与工厂范围", "查看其他工厂的登记记录", "向任意合法工厂新增记录"),
    "business": ("商品、批次与生产", "查看企业数据库中的固定字段", None),
    "batch_confirmation": ("商品、批次与生产", "查看批次详情、商品版本和已确认批次 CSV", "确认待确认批次"),
    "batch_product_facts": ("商品、批次与生产", "查看同批商品及现有图片", "修改六个商品字段；保存后批次重新待确认"),
    "workbook_requirement_edit": ("商品、批次与生产", "查看本人工作簿候选", "编辑生产要求、修订和文字依据"),
    "workbook_requirement_confirm": ("商品、批次与生产", "查看本人工作簿候选", "确认已补齐出处的当前生产要求版本"),
    "workbook_execution_plans": ("商品、批次与生产", "查看本人已确认的生产要求", "编辑物料与工序计划草稿"),
    "customer_directory": ("客户与商业资料", "查看当前客户名称和时间", None),
    "customer_aliases": ("客户与商业资料", "查询已确认的客户别名", None),
    "customer_insights": ("客户与商业资料", "查看已登记事件摘要与跟进状态", None),
    "customer_event_create": ("客户与商业资料", "查看客户洞察", "登记当前有效商业候选事件"),
    "customer_alias_create": ("客户与商业资料", "查看客户洞察", "根据商业候选生成待确认别名"),
    "customer_alias_decide": ("客户与商业资料", "查看待确认别名", "确认或拒绝待确认别名"),
    "customer_alias_reassign": ("客户与商业资料", "查看已确认别名", "改派当前客户下的已确认别名"),
    "customer_merge": ("客户与商业资料", "查看所选客户", "将所选客户合并到当前客户并保留原始记录"),
    "customer_create_from_alias": ("客户与商业资料", "查看待确认别名", "确认别名并新建客户"),
    "customer_action_decide": ("客户与商业资料", "查看当前客户的跟进建议", "生成规则建议或处理跟进状态"),
    "quotation_records": ("客户与商业资料", "查看已确认商业来源的报价数值", None),
    "order_followup": ("客户与商业资料", "按完整订单编号精确查询跟进信息", None),
    "registrar_assistant": ("人员与授权", "查询普通登记员状态并准备启停提案", "确认登记员启用或停用提案"),
    "accounts": ("人员与授权", "查看企业控制台账号摘要；Django admin 列表按 view_user 或 change_user 授权", "修改账号（Django admin change_user 单项授权）"),
    "groups": ("人员与授权", "查看组权限预览；Django admin 列表按 view_group 或 change_group 授权", "修改用户组（Django admin change_group 单项授权）"),
    "operations": ("连接与系统维护", "检查服务、网站和凭据配置状态", None),
    "erpnext_status": ("连接与系统维护", "检查已配置的 ERPNext 连接状态", None),
    "credentials": ("连接与系统维护", "查看固定凭据槽配置状态，不读取密钥", "录入或删除固定凭据槽"),
    "website_notice": ("连接与系统维护", "查看当前企业网站公告", "确认发布、替换或撤下公告"),
    "cloudflare": ("连接与系统维护", "查询已配置 Zone 与网站状态", "确认清除该域名下的一个公开资源缓存"),
    "assistants": ("连接与系统维护", "运行固定服务诊断；登记员管理仅显示在专用权限中", None),
    "ssh": ("Windows 与外部系统", "只读检查 sshd 状态和默认配置声明", None),
    "windows_login": ("Windows 与外部系统", "由 Windows、ACL 与 OpenSSH 执行", "由本机管理员通过 Windows 组管理工具维护"),
    "workbench": ("Windows 与外部系统", "使用离线本地文件工作台", None),
    "erp_customer_prices": ("未接入能力", "未提供完整 ERP 或商品价目查询", "未接入"),
    "business_agents": ("未接入能力", "未提供企业业务 AI agent", "未接入"),
}


def permission_table_sections(rows):
    """Build human-readable table groups without changing authorization data."""
    sections = []
    by_label = {}
    for row in rows:
        label, read_action, write_action = PERMISSION_UI.get(
            row["key"], ("其他权限", "查看服务端策略说明", None),
        )
        section = by_label.get(label)
        if section is None:
            section = {"label": label, "rows": []}
            by_label[label] = section
            sections.append(section)
        section["rows"].append({**row, "read_action": read_action, "write_action": write_action})
    return sections


def _owner_monitor_suggestions(dns_monitor, dns_events, sitemap_monitor, sitemap_events,
                               sitemap_tasks, mailbox_monitor):
    """Project small, private next steps from the current persisted monitor state."""
    suggestions = []

    def count(summary, key):
        value = summary.get(key, 0) if isinstance(summary, dict) else 0
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    def has_changes(summary):
        return any(count(summary, key) > 0 for key in ("added", "removed", "modified"))

    if dns_monitor and dns_monitor.status == "ready":
        event = next((item for item in dns_events
                      if item.revision == dns_monitor.revision
                      and (count(item.summary, "added") > 0 or count(item.summary, "removed") > 0)), None)
        if event:
            summary = event.summary
            suggestions.append({
                "title": "复核当前 DNS 变更",
                "text": f"当前检查发现新增 {count(summary, 'added')} 条、移除 {count(summary, 'removed')} 条。",
                "href": "#dns-monitor-title",
            })
    if sitemap_monitor and sitemap_monitor.status == "ready":
        pending_count = sitemap_tasks.get("pending_count", 0) if sitemap_tasks else 0
        if isinstance(pending_count, int) and pending_count > 0:
            suggestions.append({
                "title": "继续站点地图手动复核",
                "text": f"现有复核队列有 {pending_count} 项待处理。",
                "href": "#sitemap-monitor-title",
            })
        else:
            event = next((item for item in sitemap_events
                          if item.revision == sitemap_monitor.revision
                          and has_changes(item.summary)
                          and not item.review_disposition and not item.review_task_state), None)
            if event:
                suggestions.append({
                    "title": "复核当前站点地图变化",
                    "text": "当前修订有尚未记录处理状态的页面变化，请查看现有复核区。",
                    "href": "#sitemap-monitor-title",
                })
    if mailbox_monitor and mailbox_monitor.binding_id:
        if (mailbox_monitor.status == "new_messages"
                and isinstance(mailbox_monitor.new_message_count, int)
                and mailbox_monitor.new_message_count > 0):
            suggestions.append({
                "title": "查看新邮件",
                "text": f"最近一次手动检查发现 {mailbox_monitor.new_message_count} 封新邮件。",
                "href": "#mailbox-monitor-title",
            })
        elif mailbox_monitor.status == "unavailable":
            suggestions.append({
                "title": "检查邮箱连接",
                "text": "邮箱监控当前暂不可用，可在邮箱检查区查看状态并重试。",
                "href": "#mailbox-monitor-title",
            })
    if dns_monitor and dns_monitor.status == "unavailable":
        suggestions.append({"title": "检查 DNS 连接", "text": "DNS 监控当前暂不可用，可查看状态并重试。",
                            "href": "#dns-monitor-title"})
    elif dns_monitor and dns_monitor.status == "zone_changed":
        suggestions.append({"title": "核对 DNS Zone", "text": "固定 Zone 配置已变化，需在 DNS 区明确核对后再重绑。",
                            "href": "#dns-monitor-title"})
    if sitemap_monitor and sitemap_monitor.status == "unavailable":
        suggestions.append({"title": "检查站点地图连接", "text": "站点地图监控当前暂不可用，可查看状态并重试。",
                            "href": "#sitemap-monitor-title"})
    return suggestions


def _erp_configuration_label():
    """Validate server-side configuration without making an ERP request."""
    from django.conf import settings
    from workbench.erpnext.api import _client_from_settings
    from workbench.erpnext.client import ErpNextError
    if getattr(settings, "TRADELOOM_PACKAGED_ERPNEXT_CONFIG_STATUS", "") == "invalid_configuration":
        return "配置无效"
    try:
        return "已配置，尚未检查连接" if _client_from_settings() is not None else "尚未配置"
    except ErpNextError:
        return "配置无效"


@login_required
@require_GET
def console(request, component=None):
    from .login_security import can_maintain
    if request.user.groups.filter(name="工厂登记员").exists():
        raise PermissionDenied
    owner = is_enterprise_owner(request.user)
    can_view_accounts = owner or (request.user.is_staff and request.user.has_perm("auth.view_user"))
    can_operate = can_use_server_operations(request.user)
    if not can_view_accounts and not can_operate:
        raise PermissionDenied
    if component is not None:
        required = PANE_PERMISSIONS.get(component)
        if required is None:
            raise Http404
        if not {"console": True, "owner": owner, "accounts": can_view_accounts, "operations": can_operate}[required]:
            raise PermissionDenied
    if "group" in request.GET and not owner:
        raise PermissionDenied
    show_accounts = can_view_accounts and component in (None, "accounts", "permissions", "members")
    show_groups = owner and component in (None, "accounts", "groups", "members")
    show_permissions = can_view_accounts and component in (None, "permissions")
    User = get_user_model()
    users = User.objects.prefetch_related("groups").order_by("username") if show_accounts else User.objects.none()
    account_search = request.GET.get("q", "").strip()[:150] if show_accounts else ""
    groups = Group.objects.prefetch_related("user_set", "permissions__content_type").order_by("name") if show_groups else Group.objects.none()
    if component == "members":
        groups = Group.objects.annotate(member_count=Count("user")).order_by("name")
    selected_group = groups.first() if component in (None, "accounts", "groups", "members") and owner else None
    if owner and component in (None, "accounts", "groups", "members") and "group" in request.GET:
        try:
            selected_group = groups.get(pk=int(request.GET["group"]))
        except (ValueError, OverflowError, Group.DoesNotExist):
            raise Http404("用户组不存在")
    all_members = component == "members" and (request.GET.get("all") == "1" or not selected_group)
    member_group = selected_group if component == "members" and not all_members else None
    account_queryset = users.filter(groups=member_group) if member_group else users
    if account_search:
        account_queryset = account_queryset.filter(
            Q(username__icontains=account_search) | Q(groups__name__icontains=account_search),
        ).distinct()
    accounts_page = Paginator(account_queryset, 25).get_page(request.GET.get("page", 1)) if show_accounts else None
    selected = request.user
    selected_id = request.GET.get("user")
    if selected_id and show_accounts:
        try:
            selected = users.get(pk=int(selected_id))
        except (ValueError, User.DoesNotExist):
            raise Http404("账号不存在")
    from .people_forms import can_manage_account, can_manage_group
    directory = component in ("members", "accounts")
    if directory:
        for account in accounts_page.object_list:
            account.people_editable = can_manage_account(request, account)
    sources = []
    if owner and show_permissions:
        sources = [{"name": group.name, "permissions": sorted(
            f"{p.content_type.app_label}.{p.codename}" for p in group.permissions.select_related("content_type").all())}
            for group in selected.groups.all()]
    selected_permission_rows = permission_rows(selected) if show_permissions else []
    selected_group_projection = group_permission_projection(selected_group) if selected_group and component != "members" else None
    dns_monitor = None
    dns_monitor_events = []
    dns_monitor_result = ""
    dns_monitor_label = ""
    sitemap_monitor = None
    sitemap_monitor_events = []
    sitemap_review_tasks = {"pending": [], "completed": [], "pending_count": 0,
                            "completed_count": 0, "pending_more": 0, "completed_more": 0}
    sitemap_monitor_result = ""
    sitemap_monitor_label = ""
    mailbox_monitor = None
    mailbox_monitor_result = ""
    mailbox_monitor_label = ""
    can_manage_dns_monitor = False
    if owner and component in (None, "operations"):
        from .email_login import is_verified_enterprise_session
        from .owner_dns_monitor import display_status as dns_display_status, owner_projection
        dns_monitor, dns_monitor_events = owner_projection(request.user)
        can_manage_dns_monitor = is_verified_enterprise_session(request)
        result_code = request.GET.get("dns_monitor_result", "")[:64]
        dns_monitor_result = {
            "registered": "已启用手动监控；请点击“立即检查”建立基线。",
            "cloudflare_not_configured": "服务器 Cloudflare 固定凭据槽尚未配置。",
            "cloudflare_configuration_invalid": "服务器 Cloudflare 固定配置不可用。",
            "vault_unavailable": "受保护的服务器凭据库暂不可用，可稍后重试。",
            "cloudflare_zone_unverified": "配置的 Cloudflare Zone 未能核实。",
            "cloudflare_zone_changed_rebind_required": "配置的 Zone 已变化；当前监控未重绑，需明确重新建立基线。",
            "provider_http_error": "Cloudflare 未接受读取请求，请核对读取权限或稍后重试。",
            "provider_invalid_response": "Cloudflare 返回的内容无法识别，本次无法比较。",
            "stored_snapshot_invalid": "上次保留的对照记录不完整，请联系管理员核对。",
            "provider_unavailable": "Cloudflare 读取暂不可用，可稍后重试。",
            "provider_redirect_refused": "Cloudflare 请求未按固定 HTTPS 地址返回，已拒绝。",
            "provider_response_too_large": "Cloudflare 响应超过安全上限，未保存快照。",
            "cloudflare_pagination_missing": "Cloudflare 未返回完整分页信息，未保存快照。",
            "cloudflare_pagination_invalid": "Cloudflare 分页信息无效，未保存快照。",
            "cloudflare_pagination_changed": "读取期间分页总量变化，未保存快照，请重试。",
            "cloudflare_pagination_incomplete": "未能确认所有 DNS 分页完整，未保存快照。",
            "cloudflare_duplicate_record": "分页中出现重复记录标识，未保存快照。",
            "cloudflare_record_limit": "DNS 记录超过本地比较上限，未保存快照。",
            "cloudflare_record_invalid": "Cloudflare DNS 记录响应无效，未保存快照。",
            "cloudflare_invalid_response": "Cloudflare 响应格式无效，未保存快照。",
            "stale_observation": "检查结果已过期；请重新执行一次显式检查。",
            "monitor_not_found": "未找到此账号的监控记录。",
            "provider_timeout": "Cloudflare 完整读取超过本地时间上限，未保存快照。",
            "rebound": "当前 Zone 锚点已清除；请明确执行检查以核实新 Zone 并建立新基线。",
            "rebind_not_required": "只有检测到 Zone 已变化时才可重新绑定。",
        }.get(result_code, "")
        dns_monitor_label = dns_display_status(dns_monitor, dns_monitor_events)
        from .owner_sitemap_monitor import projection as sitemap_projection, review_task_projection
        sitemap_monitor, sitemap_monitor_events = sitemap_projection(request.user)
        if can_manage_dns_monitor:
            sitemap_review_tasks = review_task_projection(request.user)
        sitemap_code = request.GET.get("sitemap_result", "")[:64]
        # A previous check URL can be revisited after a failure or site rebind.
        if sitemap_code == "checked" and not (
            sitemap_monitor and sitemap_monitor.status == "ready"
            and sitemap_monitor.baseline_fingerprint and sitemap_monitor.last_checked_at
        ):
            sitemap_code = ""
        sitemap_monitor_result = {
            "registered": "已登记站点；点击“立即检查”建立站点地图基线。",
            "checked": "检查已完成；请查看站点状态和变更摘要。",
            "review_recorded": "站点地图变更复核状态已记录。",
            "task_accepted": "已接受变更建议，并加入你的手动复核队列。",
            "task_acceptance_replayed": "该变更已在你的手动复核队列中。",
            "task_completed": "手动复核结果已保存。",
            "task_completion_replayed": "该任务已完成；首次保存的记录保持不变。",
            "sitemap_review_already_recorded": "此变更此前已复核或忽略；未创建任务。",
            "sitemap_event_not_actionable": "此变更没有可复核的页面变化计数。",
            "sitemap_task_note_invalid": "复核记录不符合长度限制。",
            "sitemap_task_not_found": "未找到此账号的站点地图复核任务。",
            "sitemap_owner_forbidden": "站点地图复核任务仅供企业老板使用。",
            "rebound": "新站点已绑定；请明确检查并建立新基线。",
            "automatic_checks_enabled": "已启用每小时站点地图检查。",
            "automatic_checks_disabled": "已关闭自动检查；仍可手动检查。",
            "sitemap_settings_stale": "检查设置已更新，请刷新后重试。",
            "site_origin_invalid": "请输入仅含主机名的公开 HTTPS 站点源，且使用默认 HTTPS 端口。",
            "sitemap_site_changed_rebind_required": "要监控其他站点，请明确重新绑定。",
            "sitemap_monitor_not_found": "未找到此账号的站点地图监控。",
            "site_dns_timeout": "站点 DNS 检查超时，未保存快照。",
            "site_dns_unavailable": "站点 DNS 暂不可用，未保存快照。",
            "site_dns_invalid": "站点 DNS 返回无效地址，未保存快照。",
            "site_not_public": "站点解析到非公网地址，已拒绝读取。",
            "site_check_timeout": "站点完整读取超出时间上限，未保存快照。",
            "site_fetch_unavailable": "站点文档暂不可读，未保存快照，可稍后重试。",
            "site_response_invalid": "站点响应无效，未保存快照。",
            "site_redirect_refused": "站点返回重定向，已拒绝读取。",
            "sitemap_response_too_large": "站点文档超过读取上限，未保存快照。",
            "robots_http_error": "robots.txt 暂不可读，未保存快照。",
            "robots_encoding_invalid": "robots.txt 编码无效，未保存快照。",
            "sitemap_http_error": "站点地图文档暂不可读，未保存快照。",
            "sitemap_encoding_unsupported": "站点地图使用了不支持的压缩，未保存快照。",
            "sitemap_decompression_limit": "站点地图解压超过上限，未保存快照。",
            "sitemap_gzip_invalid": "站点地图 gzip 数据无效，未保存快照。",
            "sitemap_count_limit": "站点地图数量超过上限，未保存快照。",
            "sitemap_entry_limit": "站点地图超过 5000 个页面条目的支持上限，未保存快照。",
            "sitemap_xml_entities_refused": "站点地图包含拒绝处理的 XML 实体声明。",
            "sitemap_xml_invalid": "站点地图 XML 无效，未保存快照。",
            "sitemap_root_invalid": "站点地图根元素无效，未保存快照。",
            "sitemap_url_invalid": "站点地图位置无效，未保存快照。",
            "sitemap_cross_origin_refused": "站点地图指向其他来源，已拒绝读取。",
            "sitemap_nested_index_refused": "拒绝递归处理多层站点地图索引。",
            "sitemap_loc_invalid": "站点地图中存在无效页面位置。",
            "sitemap_lastmod_invalid": "站点地图更新时间无效。",
            "sitemap_duplicate_entry_conflict": "站点地图包含相互冲突的重复条目。",
            "stored_snapshot_invalid": "本地快照格式无效，未写入新结果。",
            "stale_observation": "检查结果已过期；请重新执行一次显式检查。",
            "site_check_failed": "站点地图检查失败，未保存快照，可稍后重试。",
        }.get(sitemap_code, "")
        sitemap_monitor_label = {
            "registered": "尚未检查",
            "ready": "正常",
            "unavailable": "暂不可用，可重试",
        }.get(sitemap_monitor.status if sitemap_monitor else "", "")
        from .owner_mailbox_monitor import projection as mailbox_projection
        mailbox_monitor = mailbox_projection(request.user)
        mailbox_code = request.GET.get("mailbox_result", "")[:64]
        mailbox_monitor_result = {
            "baseline_created": "邮箱连接已核验并保存；本次只建立既有邮件基线。",
            "checked": "邮箱检查已完成；新邮件数量为本次显式检查以来的变化。",
            "disconnected": "邮箱连接已断开并清除；断开时未连接邮箱服务器。",
            "already_disconnected": "邮箱连接已处于断开状态。",
            "disconnect_cleanup_pending": "邮箱绑定已清除；保护文件清理状态请查看当前邮箱状态。",
            "disconnect_cleanup_unverified": "邮箱绑定已清除，但保护文件清理未能确认；请查看当前状态。",
            "disconnect_confirmation_required": "断开连接需要明确确认；当前设置未更改。",
            "mailbox_disconnect_request_invalid": "断开请求已过期或无效；刷新状态后重试。",
            "mailbox_disconnect_outcome_unknown": "断开保存状态尚待复核；请刷新状态确认。",
            "mailbox_configuration_invalid": "邮箱配置无效；请核对主机、端口和登录字段。",
            "mailbox_dns_unavailable": "邮箱主机暂时无法解析；未保存新配置。",
            "mailbox_dns_timeout": "邮箱主机解析超时；未保存新配置。",
            "mailbox_dns_invalid": "邮箱主机解析结果无效；未保存新配置。",
            "mailbox_host_not_public": "邮箱主机解析到非公网地址；已拒绝连接。",
            "mailbox_timeout": "邮箱检查超过本地时间上限；未保存检查结果。",
            "mailbox_connection_failed": "安全邮箱连接失败；检查 TLS、端口或登录信息后重试。",
            "mailbox_message_limit": "邮箱邮件数量超过本地比较上限；未保存检查结果。",
            "mailbox_response_limit": "邮箱 UIDL 索引超过本地响应上限；未保存检查结果。",
            "mailbox_response_invalid": "邮箱返回的数据无效；未保存检查结果。",
            "mailbox_snapshot_incomplete": "邮箱 UIDL 快照不完整；未保存检查结果。",
            "mailbox_snapshot_unavailable": "邮箱只读快照暂不可用；可稍后重试。",
            "mailbox_credentials_unavailable": "受保护的邮箱配置暂不可用；未更改现有绑定。",
            "mailbox_not_configured": "请先配置并验证只读邮箱连接。",
            "rebind_confirmation_required": "更换邮箱必须明确确认；现有绑定和基线保持不变。",
            "monitor_not_found": "未找到此账号的邮箱监控记录。",
            "stale_observation": "邮箱绑定或检查期间发生变化；本次旧结果未写入，请重新检查。",
            "vault_unavailable": "受保护的服务器凭据库暂不可用；未更改现有绑定。",
            "stored_snapshot_invalid": "本地邮箱快照格式无效；未覆盖旧结果。",
            "mailbox_save_outcome_unknown": "邮箱保存状态尚待复核；请先刷新状态，避免重复重绑。",
        }.get(mailbox_code, "")
        mailbox_monitor_label = {
            "unconfigured": "尚未配置",
            "disconnect_pending": "连接已断开；保护文件清理状态待复核",
            "cleanup_failed": "连接已断开，但保护文件清理未确认",
            "ready": "正常",
            "new_messages": "发现新邮件",
            "unavailable": "暂不可用，可重试",
        }.get(mailbox_monitor.status if mailbox_monitor else "", "")
    owner_monitor_suggestions = (_owner_monitor_suggestions(
        dns_monitor, dns_monitor_events, sitemap_monitor, sitemap_monitor_events,
        sitemap_review_tasks, mailbox_monitor,
    ) if can_manage_dns_monitor else [])
    return render(request, "enterprise_portal/console.html", {
        "component": component,
        "windows_owner_session": LOCAL_OWNER in request.session,
        "all_members": all_members,
        "total_accounts": users.count() if component == "members" else None,
        "member_return": f"?from_group={member_group.pk}" if member_group else "",
        "people_add_account": can_view_accounts and can_manage_account(request),
        "people_add_group": owner and can_manage_group(request),
        "people_edit_group": bool(member_group and can_manage_group(request, member_group)),
        "personal_client_origin": request.build_absolute_uri("/").rstrip("/") if component in (None, "overview") else None,
        "database_health": execute("health", request.user)["database"] if can_operate and component in ("database", "overview") else None,
        "erp_configuration": _erp_configuration_label() if component == "credentials" else None,
        "database_type": connection.vendor if component == "database" else None,
        "can_maintain_login_security": can_maintain(request),
        "can_manage_registrars": can_manage_registrars(request.user),
        "accounts": users,
        "can_view_accounts": can_view_accounts,
        "can_admin_users_view": bool(request.user.is_staff and request.user.has_perm("auth.view_user")),
        "can_admin_users_list": bool(request.user.is_staff and (request.user.has_perm("auth.view_user") or request.user.has_perm("auth.change_user"))),
        "can_admin_users_add": bool(request.user.is_staff and request.user.has_perm("auth.add_user")),
        "can_admin_users_change": bool(request.user.is_staff and request.user.has_perm("auth.change_user")),
        "can_admin_groups_view": bool(request.user.is_staff and request.user.has_perm("auth.view_group")),
        "can_admin_groups_list": bool(request.user.is_staff and (request.user.has_perm("auth.view_group") or request.user.has_perm("auth.change_group"))),
        "can_admin_groups_add": bool(request.user.is_staff and request.user.has_perm("auth.add_group")),
        "can_admin_groups_change": bool(request.user.is_staff and request.user.has_perm("auth.change_group")),
        "can_admin_auth_any": bool(request.user.is_staff and request.user.get_all_permissions().intersection({
            "auth.view_user", "auth.add_user", "auth.change_user", "auth.view_group", "auth.add_group", "auth.change_group",
        })),
        "can_manage_credentials": owner,
        "can_operate": can_operate,
        "owner_dns_monitor": dns_monitor,
        "owner_dns_monitor_events": dns_monitor_events,
        "owner_dns_monitor_result": dns_monitor_result,
        "owner_dns_monitor_label": dns_monitor_label,
        "can_manage_dns_monitor": can_manage_dns_monitor,
        "owner_sitemap_monitor": sitemap_monitor,
        "owner_sitemap_monitor_events": sitemap_monitor_events,
        "owner_sitemap_review_tasks": sitemap_review_tasks,
        "owner_sitemap_monitor_result": sitemap_monitor_result,
        "owner_sitemap_monitor_label": sitemap_monitor_label,
        "owner_mailbox_monitor": mailbox_monitor,
        "owner_mailbox_monitor_result": mailbox_monitor_result,
        "owner_mailbox_monitor_label": mailbox_monitor_label,
        "owner_monitor_suggestions": owner_monitor_suggestions,
        "selected_account": selected,
        "permission_rows": selected_permission_rows,
        "permission_sections": permission_table_sections(selected_permission_rows),
        "accounts_page": accounts_page,
        "account_search": account_search,
        "account_query_count": accounts_page.paginator.count if accounts_page else 0,
        "account_groups": groups,
        "can_view_groups": owner,
        "group_projection": selected_group_projection,
        "group_permission_sections": permission_table_sections(selected_group_projection["rows"]) if selected_group_projection else [],
        "selected_group": selected_group,
        "permission_sources": sources,
        "direct_permissions": sorted(f"{p.content_type.app_label}.{p.codename}"
            for p in selected.user_permissions.select_related("content_type").all()) if owner and show_permissions else [],
    })
