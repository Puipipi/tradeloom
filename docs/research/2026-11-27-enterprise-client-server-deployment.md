# 企业个人端、服务端与运维部署对照

初始基线为 TradeLoom `3599d4f`，本轮补充当前维护工作树的实现与隔离验收状态。产品对照依据固定提交源码与官方文档。上游产品行为来自文档和源码查阅。

## 本轮交付状态

- **公网个人端**：现有公网 HTTPS、公司身份和 PostgreSQL 健康已核对。d140303 QA Personal 复用既有公网会话时，记录到老板可见七个场景和 35 个助手席位，登记员只显示总览及 A 厂选项；这是界面与权限投影观察，不代表 d140303 的业务读写已重新验收。较早的 d2de5b9 公网实测确认老板可读取 A/B 合成记录，登记员可读取 A、看不到 B，受限 GET 被拒；另有登记员 A 厂实际写入成功、跨厂 POST 返回 HTTP 403 的回执。这些结果来自既有公网角色会话。
- **Windows 服务端**：隔离首装实例已完成邮箱登录和八个管理场景检查，但不能替代公网服务端验收。当前公网主机名仍归原安装使用；新隔离安装因无法证明该主机名归属而被发布器拒绝。尚未完成正式 Windows Server 在该现有主机名上的原包一键发布，也未在正式 Server 内登录当前公网公司并核验管理场景。
- **尚待验收**：异机完整恢复，以及全部真实聊天和工作簿输入材料的覆盖情况仍未确认。未以 DNS 覆盖、隔离实例回执或四份工作簿的有限完整性核对替代这些验收。首装、角色连接与 Cloudflare 操作步骤见[双端快速开始](../windows-two-role-quickstart.md)。
- **部署入口**：Windows 服务端已验证邮箱的超级管理员从「工作台工具 → 个人端连接地址 → 通过 Cloudflare 发布」启动配置。发布实现创建专用远程管理隧道和代理 DNS 记录，连接器从服务器向 Cloudflare 发起连接。发布后检查外部 HTTP 响应和公司身份，个人端再核对管理员发来的地址和公司。维护人员也可预先配置 HTTPS 反向代理。 [织贸双端快速开始](../windows-two-role-quickstart.md) · [发布实现](../../apps/tradeloom-enterprise-server/cloudflare-publish.cjs) · [连接验证实现](../../apps/tradeloom-enterprise-server/client-endpoint.cjs) · [Cloudflare Tunnel 官方流程](https://developers.cloudflare.com/tunnel/get-started/)
- **账号入口**：管理员在服务端「用户与用户组」下建立账号、配置用户组，并从「登录安全」绑定邮箱。新人使用管理员给出的公司连接，核对公司后用已有账号和邮箱验证码登录。GitLab 可以按用户名添加成员，也能通过邮箱邀请新人，并在邀请时指定角色和可选到期日。Nextcloud 可在管理页建号、分组、停用账号并委派组管理，桌面端先收集服务器 URL 再打开浏览器登录并授权。织贸当前交接采用「公司连接 + 管理员已创建的账号」，自助邀请注册与邀请到期属于后续设计选项。 [织贸账号与角色步骤](../windows-two-role-quickstart.md#2-配置公司和业务角色) · [织贸角色与行范围策略](../../enterprise_portal/policy.py) · [GitLab 项目成员](https://docs.gitlab.com/user/project/members/) · [GitLab 角色](https://docs.gitlab.com/user/permissions/) · [Nextcloud 用户管理](https://docs.nextcloud.com/server/latest/admin_manual/configuration_user/user_configuration.html) · [Nextcloud 桌面设置](https://docs.nextcloud.com/server/stable/user_manual/en/desktop/installation.html#initial-setup)
- **恢复边界**：织贸在线数据库备份与异机完整恢复需要各自的证据。Nextcloud 将配置、数据库、数据目录和自定义内容列入备份，GitLab 要求恢复到匹配版本并单独恢复配置和秘密。织贸异机演练需核对业务附件、公司身份、重录凭据后的 SMTP 与真实登录。 [织贸服务端运维](../enterprise-server-operations.md) · [Nextcloud 备份清单](https://docs.nextcloud.com/server/latest/admin_manual/maintenance/backup.html) · [GitLab 恢复条件](https://docs.gitlab.com/administration/backup_restore/restore_gitlab/)

## 个人端如何知道连到哪家公司

| 维度 | 成熟产品的实际行为 | 对 Windows 织贸的适用判断 |
| --- | --- | --- |
| 首次连接 | Mattermost 桌面端要求服务器链接和显示名。验证时使用非持久的 `server-validation` Electron partition，先 ping 再查询公开客户端配置。服务器报告不同的 SiteURL 时，客户端检查是否重复及能否访问，随后给出规范地址。添加框只提交地址和名称，服务器登录验证通过后才签发会话。 | 维持「粘贴整条公司连接 → 检查 → 核对名称与地址 → 确认 → 密码和邮箱验证码」。可预填或在列表中选择已登记公司。选择动作不能代替 TLS、地址和公司标识的复核。 |
| 多公司切换 | Mattermost 按完整 URL 去重并持久保存显示名、URL、排序和当前索引。运行期 UUID 在构造时生成。业务 WebContents 共享 Electron 默认会话，原生权限按 origin 存取。切换通过挂载目标服务器已有视图完成。 | 织贸以规范 origin 加服务端数据库中的持久公司 ID 作为隔离键。同 origin 换公司时隔离旧会话。同公司更换 origin 时要重新确认该地址并建立该 origin 的会话。需要同时保留多家公司时，可以加显式最近列表，此处未证明织贸已提供多公司并行管理。 |
| 公司界限 | GitLab 自托管可将一个实例部署到一个 external URL，并用组、项目、实例权限区分访问。同一服务内的组选择与切换独立实例是两种操作。 | 目前小企业按一个安装、一套私有 PostgreSQL、一个持久公司 ID 运维。增加公司时应区分部署边界与同一企业内的工厂权限，不能把 UI 选项当作租户隔离。 |

来源：[Mattermost 桌面安装](https://docs.mattermost.com/install/desktop-app-install)、[SiteURL 校验](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/app/serverHub.ts#L414-L449)、[隔离探测](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/app/serverHub.ts#L472-L481)、[服务器登录和签发会话](https://github.com/mattermost/mattermost/blob/fa151da3c64c912da505decef87a07a2be6ee3b9/server/channels/api4/user.go#L2227-L2281)、[服务器记录和恢复索引](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/common/servers/serverManager.ts#L345-L383)、[视图默认会话](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/app/views/webContentsManager.ts#L110-L123)、[按 origin 保存授权](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/main/security/permissionsManager.ts#L104-L115)、[切换视图](https://github.com/mattermost/desktop/blob/702348aca11ed5b13cf29d725cd5354743cd9a66/src/app/tabs/tabManager.ts#L337-L404)、[GitLab external URL](https://docs.gitlab.com/omnibus/settings/configuration/)、[GitLab 组与项目权限](https://docs.gitlab.com/user/permissions/)。织贸实现见 `apps/tradeloom-enterprise-client/main.cjs:263,528–596`、`enterprise_portal/migrations/0010_company_identity.py:7–19`、`docs/windows-two-role-quickstart.md`，关联提交 `83b4242`、`dcec64a`、`7537ce6`。

## 权限、系统运维和秘密

- Mattermost 公开客户端配置与管理员配置分别注册。管理员写入先要求会话，再检查服务端的系统控制台写权限。GitLab 的项目策略进一步拆开项目、流水线、构建结果等读取能力。织贸同样应在服务器逐类检查业务数据。产品、客户名录和别名、报价与行动、工作流与交付、个人登记与同厂共享分别沿用现有能力和行范围。Personal 菜单可随策略重建，直接 URL 和 API 仍须独立拒绝越权。日常老板、工厂登记员、首管和本机只读运维身份分别验收。 [Mattermost 配置路由及写权限](https://github.com/mattermost/mattermost/blob/fa151da3c64c912da505decef87a07a2be6ee3b9/server/channels/api4/config.go#L125-L145) · [GitLab 项目权限](https://github.com/gitlabhq/gitlabhq/blob/d7b9a6176ab4e279465ba3ee09922cde2b74de47/app/policies/project_policy.rb#L850-L872)
- Windows 服务账户、服务器超级管理员和业务账号属于不同权限层。数据库和部署密钥归服务器维护，SMTP 和运营凭据沿用服务器当前 Windows 用户的 DPAPI 库。界面展示配置状态，日志保存操作人、动作、时间与结果，禁止返回原始值。GitLab Shell 通过用户公钥识别身份，将连接限制在预定义的 Git 命令。若未来确需远程系统维护，走独立授权与审计，通过管理员控制的专用管理入口访问。不能用企业登录共享 SSH 系统权限，也不能把 CI/CD 变量的遮蔽当作秘密隔离。 [GitLab 管理区](https://docs.gitlab.com/administration/admin_area/) · [GitLab Shell 命令边界](https://docs.gitlab.com/development/gitlab_shell/features/) · [变量可见性和使用边界](https://docs.gitlab.com/ci/variables/)
- 织贸现行源码证据在 `enterprise_portal/policy.py:17,188`、`docs/enterprise-local-console.md`、`docs/enterprise-email-login.md`、`docs/enterprise-server-operations.md`。应检查首管创建八位验证码、正式登录六位验证码、撤权后的下次请求和打开的工作台，以及工厂 A/B 的读写矩阵。用隔离邮件接收器能验证程序路径，实际企业收件及人工可发现性需要单独实测。

## 部署与恢复

| 阶段 | 上游依据 | 织贸当前实现和验收 |
| --- | --- | --- |
| 安装和日常启动 | GitLab Linux 包把所需组件随包交付，默认可用随包 PostgreSQL，也文档化外部 PostgreSQL；生产部署具备独立服务身份与数据目录。 | Windows 小企业保留 Server 单包、运行账号、独立 DataRoot、回环 Waitress/WhiteNoise 与随包 PostgreSQL。Personal 只装桌面客户端和其用户配置。验同目录重开复用已安装服务、停启按归属、端口冲突拒绝，安装后用隔离 SMTP 完成首管和角色登录。 |
| 更新与迁移 | GitLab 要求核升级路径的必经版本，等待后台迁移完成，并在前后做健康检查。PostgreSQL 大版本更新有自己的兼容矩阵和步骤。 | 提前核源/目标应用与数据库版本、可用磁盘、待迁移项。用同一 DataRoot 的受支持升级流程，保留冷应用与数据库配对恢复点。迁移失败先报失败状态和证据，禁止仅退应用。对现有织贸数据库实际完成升级、重开及数据抽检；若跨 PostgreSQL 大版本，单独验证兼容和恢复。 |
| 在线备份和完整恢复 | GitLab 的恢复要求同版本和同类型，推荐新装的空目标，配置及秘密需单独恢复。源码把归档版本校验与实际恢复分开，并明确提醒配置与秘密不在归档内。Mattermost 备份另考虑数据库、服务配置和上传文件。 | 当前在线归档覆盖数据库，签名恢复验证启动独立回环 PostgreSQL，对公司 ID 和关键表进行核验，完成后清理。独立新机器投入使用仍需验证业务附件、配置、原公司 ID、TLS、账号和 SMTP。更换 Windows 运行身份时，DPAPI 项按现有方案重新录入。另记录可接受的数据丢失窗口和恢复耗时，并保护归档副本。 |
| 运维观测 | GitLab 将组件健康、数据库迁移和恢复检查分别呈现。 | 对一线用户显示服务状态、数据库状态、最近成功备份及恢复验证状态。维护人员再看受限日志。把主机健康、公开 HTTPS、应用登录和业务读写分开验收，避免用单个健康接口代替所有检查。 |

来源：[GitLab 安装](https://docs.gitlab.com/install/package/)、[数据库配置](https://docs.gitlab.com/omnibus/settings/database/)、[升级路径](https://docs.gitlab.com/update/upgrade_paths/)、[升级前后检查](https://docs.gitlab.com/update/plan_your_upgrade/)、[恢复前提](https://docs.gitlab.com/administration/backup_restore/restore_gitlab/)、[归档兼容验证与实际恢复源码](https://github.com/gitlabhq/gitlabhq/blob/d7b9a6176ab4e279465ba3ee09922cde2b74de47/lib/backup/manager.rb#L66-L101)、[Mattermost 备份运维](https://docs.mattermost.com/deployment-guide/backup-disaster-recovery)。织贸实现见 `scripts/Start-EnterpriseServer.ps1:151–164`、`scripts/Update-EnterpriseServer.ps1`、`scripts/server_database_backup.py`、`docs/enterprise-service.md`、`docs/enterprise-server-gui.md`，关联提交 `7e83f6f`、`11eb20b`、`dfaa957`。

## 没有公网 IP 时的历史接入选型

**优先评估现有域名下的子域名加 Cloudflare Tunnel。** 服务器上的 `cloudflared` 主动向 Cloudflare 建连，源站无需公网 IP 或入站端口。若获准使用一个新子域名，例如 `workbench.xmasmore.com`，可复用已购域名，在同一 Cloudflare 账号加一条指向 Tunnel 的 DNS CNAME，并新增该主机名到织贸回环 HTTP 服务的映射。不同主机名可以指向各自的本地服务，官网继续走现有主机名和路由。Personal 只需填写固定 HTTPS 地址并按企业流程登录。初始选型阶段的示例子域名仅用于说明。 [Tunnel 原理](https://developers.cloudflare.com/tunnel/concepts/) · [主机名与本地服务](https://developers.cloudflare.com/tunnel/concepts/routing/#published-applications) · [Tunnel DNS 记录](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/dns/)

| 其他做法 | 适用边界 |
| --- | --- |
| Tailscale Serve | 适合可统一管理的员工设备。源机和直接访问的设备通常都要安装并认证 Tailscale，访问受私网策略约束。Serve 的 HTTPS 名称取自私网 `*.ts.net`。 [Serve](https://tailscale.com/docs/features/tailscale-serve) · [客户端入网](https://tailscale.com/docs/how-to/quickstart) |
| Tailscale Funnel | 源机运行 Tailscale，公网访客可直接走 HTTPS，无需安装或登录 Tailscale。官方公开入口限私网的 `*.ts.net` 域名、443/8443/10000 端口，并受固定带宽限制。 [Funnel](https://tailscale.com/docs/features/tailscale-funnel#requirements-and-limitations) |
| frp | 内网服务器运行 `frpc`，访问者连接具有公网 IP 的 `frps` 中继。若需租公网 VPS，租的是中继；运维方负责其 HTTPS 入口和可用性。 [frp 官方原理](https://gofrp.org/en/docs/concepts/#how-it-works) |
| Mattermost 的桌面接入做法 | 用户填服务器链接和显示名，反向代理对外提供固定 HTTPS，应用后端使用内部监听。部署方负责让公开 Site URL 与实际入口（含明确使用的非默认端口）一致。 [桌面端安装](https://docs.mattermost.com/install/desktop-app-install) · [官方 NGINX 反代](https://docs.mattermost.com/deployment-guide/server/setup-nginx-proxy) |

### 如选同域 8443

- **已有公网读回。** 默认 UA 的实际 Electron 45.4.1 探针观察到 `https://xmasmore.com/` 为 200 HTML，而 `https://xmasmore.com:8443/api/connection-info/` 为 404 HTML。两次均无 `cf-mitigated` 网页挑战标记。该次 8443 探针未取得织贸公司连接信息。
- **隔离验证。** 可选方案让边缘按真实入口端口写入内部标记，经现有 Tunnel 交给本机 Caddy。回环夹具中，8443 到织贸，443 及伪造标记请求到官网，原 URI 和查询、方法与正文保留。采用该方案后 443 官网额外依赖 Caddy 这一跳。生产 Cloudflare、真实织贸服务及登录仍待验证。Cloudflare 支持代理 8443，Tunnel ingress 按主机名和路径匹配，Cloudflare Access 会移除 URL 端口。 [Cloudflare 端口](https://developers.cloudflare.com/fundamentals/reference/network-ports/) · [Tunnel ingress](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/configuration-file/) · [Cloudflare 规则执行顺序](https://developers.cloudflare.com/ruleset-engine/reference/phases-list/)

### 变更前的证据门槛

先选定入口和批准的暴露范围，再准备同版本的隔离环境和可执行回滚。记录 443 官网路径、状态码、正文和 TLS 基线。对目标入口核对 TLS 和 `/api/connection-info/` 的产品标识、协议版本、公司 ID，走通健康、登录与退出、CSRF、业务页面和静态资源的实际请求。应用角色和本机管理边界继续生效，PostgreSQL 保持回环。变更前确认 Server 本机登录、Personal 在另一台设备的老板与登记员登录和权限验收路径。若选择子域，回滚仅涉及新增 DNS 与该主机名的 Tunnel 映射；选择同域 8443，先还原原 Tunnel 官网指向、验证 443，再撤销新增端口规则及共享代理。隔离结果可用于决策，生产切换和跨设备登录需在配置变更获准后逐项验收。 [织贸代理与可信 Host](../enterprise-service.md#启用受信任-https-反向代理) · [Tunnel 源站诊断](https://developers.cloudflare.com/tunnel/troubleshooting/https-origins/)

## 可执行验收顺序

1. 用同一冻结提交的 Server 和 Personal 包，在两个专用目录启动。按已批准地址配置 SMTP、完成八位首管验证后再完成六位登录。保留包哈希、应用版本和脱敏步骤。
2. 用两套合成公司验证地址提示与企业 ID。确认错误匹配先于凭据提交被阻断，高权限 A 和普通 B 的会话不会混用。分别确认老板、登记员及异厂隔离，对隐藏权限直达 URL 重测。
3. 用有效客户、商品和登记数据备份。验证恢复到全新临时 PostgreSQL、公司标识与关键表一致、临时实例正常退出且正式业务不中断。再单列异机完整恢复，包含附件、配置、凭据重录、正常登录和业务抽检。
4. 最后在原有 443 网站继续工作的前提下，用授权的第二台设备验证选定入口的连通、TLS、企业检查和登录。未执行跨设备测试前，报告停留在源码、隔离设施或同机证据。相关历史验证记录见 [Windows 双端技术边界](../server-personal-windows.md)。
