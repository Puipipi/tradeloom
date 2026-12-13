# 企业服务（Django）

## 入口和边界

企业服务是显式启用的 Django 部署模式，固定客户端入口为 `/enterprise/`。未登录时重定向到同源 `/accounts/login/`，使用 Django 用户、密码哈希、session cookie 和 CSRF。`/admin/` 仅供获准的 staff 管理员维护账号、启用/禁用用户并分配组；老板业务权限由“企业老板”组授权。没有预置生产账号或密码。

企业模式使用 PostgreSQL 和独立 URLConf。它只挂载明确授权的企业入口、登录、管理与健康检查，不会将旧的无团队权限 `/products`、`/orders` 或 `/api/*` 业务入口开放给员工。老板及相应显式读授权可从同源只读业务页读取企业数据库的Task/Product固定字段、Customer名录和严格校验的CustomerEvent来源报价数值；工厂/运维身份拒绝优先，完整ERP与商品价目仍未接入；登记员的服务端查询只返回本人创建或共享给其工厂组的登记记录。每条登记可关联现有业务批次；工厂组由管理员创建，名称以 `工厂:` 开头。没有业务批次或产品时页面显示自然空状态。

## Windows 独立企业服务器包

本节适用于当前成对交付的完整 Windows Server ZIP。先将整个压缩包解压到 Windows 服务器上的新文件夹，再用运行服务的 Windows 账号双击 `Start-ServerGui.vbs`。若需使用命令行安装，以同一账号打开 PowerShell 并切换到解压后的文件夹。

首次安装运行：

```powershell
.\Install-EnterpriseServer.ps1
```

完整服务器包自带 Python、Django 和 PostgreSQL 运行环境，安装器会自动找到它们，不需要选择文件夹。仅在从源码目录运行且没有随包运行环境时，安装器才会询问位置。此时选择已验证 TradeLoom 程序的 `app\resources` 文件夹，或用 `-RuntimeSource` 指定运行环境目录。

安装器会创建独立数据库和随机服务密钥，将服务器文件、数据库及账号数据放在当前 Windows 账号的 `%LOCALAPPDATA%\TradeLoomEnterpriseServer` 下，并启动仅供本机访问的服务。按提示配置 SMTP，用邮箱收到的 8 位验证码验证首个 Django 超级管理员的邮箱后，服务器才会创建该账号。该账号用于服务器管理。

Windows 服务默认只监听本机回环 HTTP。默认安装和启动会保留现有网站、DNS、反向代理和隧道。同一台电脑上的个人端可填写「工作台工具 → 个人端连接地址」显示的本机地址。

其他设备通过受信任的 HTTPS 连接。已验证邮箱的超级管理员须在服务器电脑的本机 HTTP Electron 工作台发布。此说明对应的 DSH 版本可从窗口顶部「公网发布」按钮或「设置 → 公网发布」打开。较早版本可从「工作台工具 → 个人端连接地址」进入。页面中的「Cloudflare 一键发布」要求填写获准使用且未被占用的工作台域名和 Cloudflare API 令牌，随后点击「发布并验证 HTTPS」并在确认窗口继续。域名可填 `workbench.example.com` 或 `https://workbench.example.com`，不可带路径、端口或其他地址部分。程序根据域名查找唯一启用区域与账户，并分别校验令牌状态和所需权限。令牌须在目标账户具备 Cloudflare Tunnel Write，并在目标区域具备 Zone Read 和 DNS Write。仅当令牌读取到唯一启用区域时，域名才可留空，程序会选用该区域的 `workbench` 子域名；若区域不唯一或无法确认，程序会要求填写域名。只使用获准的子域名，保留 apex 域名、其他 DNS 记录和现有防护配置。首次发布成功时会为本安装创建专用隧道、连接器和代理 CNAME。已绑定的主机名仍由原安装维护。同一安装重试时只复用本机发布记录中可核实的资源。若无法确认现有 DNS 属于本安装，程序会保留该条目，不会接管。请回到保留原公司数据的服务端复用公司连接，或由域名维护人员核对。维护人员已配置域名、可信证书和反向代理时，可在本机 HTTP 工作台的同一「公网发布」页面点击「验证并启用 HTTPS」。

验证通过后，管理员通过新 HTTPS 地址重新登录，在「公网发布」页面点击「验证并复用已发布连接」或「复制公司连接」，把包含公司标识的完整链接交给同事。个人端粘贴整条链接，点击「检查连接」，核对公司名称和服务器地址后点击「确认连接」，再使用账号、密码和绑定邮箱收到的 6 位验证码登录。见 [Windows 双端快速入门](windows-two-role-quickstart.md)。仅使用本机 HTTP 时，请勿将回环 HTTP 或数据库端口开放给其他设备。

### 启用受信任 HTTPS 反向代理

新的服务器安装默认仍为本机 HTTP。只有已配置受信任的 HTTPS 反向代理时，才在首次安装时传入公共 HTTPS 地址：

```powershell
.\Install-EnterpriseServer.ps1 -ExternalHttpsUrl "https://trade.example.com/enterprise/"
```

该选项会启用 Django HTTPS 代理模式，按 URL 的来源设置允许的 Host 与 CSRF 来源、`X-Forwarded-Proto: https` 代理识别、HTTP 跳转以及 Secure session/CSRF cookies。URL 必须是绝对 HTTPS 地址，不含用户名、密码、查询或片段；路径只允许空路径、`/` 或 `/enterprise/`。安装器只保存来源并启动 loopback HTTP 上游，不创建 TLS 证书、反向代理、隧道或 DNS。反向代理应终止经过验证的 TLS，保留该公共 Host、覆盖传入的 `X-Forwarded-Proto` 为 `https`，并只转发到 `127.0.0.1:27417`。不要将上游或 PostgreSQL 端口暴露到外部网络。

已安装且停止的旧服务器可以显式切换，无需重装。旧版配置即使保存过 `external_https_url`，未显式启用前仍保持原 HTTP 行为：

```powershell
.\Start-EnterpriseServer.ps1 -EnableHttps -ExternalHttpsUrl "https://trade.example.com/enterprise/"
```

如果旧配置已有该 URL，也可只传 `-EnableHttps`。切换之前先运行随包 `Stop-EnterpriseServer.ps1`。之后普通启动会沿用已保存模式。要回到本机 HTTP，先停止服务，再运行 `Start-EnterpriseServer.ps1 -DisableHttps`；客户端地址应改为 `http://127.0.0.1:27417`。HTTPS 模式启动检查会分别确认受信代理头下 PostgreSQL 健康，并确认不带该头的上游请求会被重定向到已配置的 HTTPS 来源。

## 创建企业账号和设置权限

在 Windows 服务端工作台，首位管理员打开「用户与用户组」，点击「管理用户组」创建所需的工厂组，再点击「管理账号」新增用户并设置分组。自托管 Django 部署的获准 staff 管理员可在 `/admin/auth/group/` 管理用户组，在 `/admin/auth/user/` 管理用户和分组。安装时已准备好两个业务用户组。

- 日常企业负责人账号分配到 `企业老板` 组。该角色可查看业务批次、产品资料和全部登记记录，并可新增登记。
- 工厂登记员账号分配到 `工厂登记员` 组。每家工厂还需有一个名称以 `工厂:` 开头的用户组，例如 `工厂:苏州`，并将对应登记员加入该组。

普通企业负责人和登记员无需 staff 或超级管理员权限。在 Windows 服务端分组后，管理员在「登录安全 → 内部账号绑定邮箱」发起验证，用新人邮箱收到的 8 位验证码完成绑定。新人在个人端粘贴管理员提供的完整公司连接（同机也可填本机 HTTP 地址），点击「检查连接」，核对公司名称和服务器地址后点击「确认连接」，再用各自的织贸账号、密码和绑定邮箱收到的 6 位登录验证码进入工作台。

登记员只会看到本人登记或共享给其所属工厂组的记录。需要撤销访问时，Windows 服务端管理员可在「管理账号」禁用用户。自托管 Django 管理员可在 `/admin/` 取消对应用户的有效状态。Windows Server 包的账号、组和业务数据保存在服务器安装的数据目录，不与个人端或原 TradeLoom 工作台的账号设置共用。

## 启停与数据位置

完成安装后，在解压服务器包的文件夹运行以下命令：

```powershell
.\Start-EnterpriseServer.ps1
.\Stop-EnterpriseServer.ps1
```

安装时服务已自动启动。再次运行启动命令会检查并复用本安装的服务。停止命令只停止这套安装对应的 Django 和 PostgreSQL 进程。以后启停都应使用安装时相同的 Windows 账号，因为默认数据位置属于该账号。不要把服务器数据目录放进程序包、桌面 profile 或 Electron 客户端目录。安装器不会覆盖非空数据目录，迁移或移除前请先单独备份并审查数据。

已有 PostgreSQL 用户仍可使用外接数据库模式：设置独立的 `TRADELOOM_ENTERPRISE_SECRET_KEY`、`TRADELOOM_DB_NAME`、`TRADELOOM_DB_USER`、`TRADELOOM_DB_PASSWORD`、`TRADELOOM_DB_HOST`、`TRADELOOM_DB_PORT` 后，在项目根运行：

```powershell
.\scripts\start-enterprise.ps1 -CreateAdmin -Python .\.venv\Scripts\python.exe -Port 27417
```

首次引导时按提示配置 SMTP，并验证管理员邮箱后创建账号。

外接非 loopback PostgreSQL 必须显式设置 `TRADELOOM_ENTERPRISE_DATABASE_ALLOW_REMOTE=1` 及 TLS `TRADELOOM_ENTERPRISE_DATABASE_SSLMODE=verify-full`（或经审查的模式）。本机模式默认禁用外接数据库。管理员可在 `/admin/` 新建用户、设密码、分配“企业老板”/“工厂登记员”或按 `工厂:` 前缀创建派工范围组、停用账号。

## 远端 HTTPS 部署

为 Django 配置独立 PostgreSQL 数据库、从秘密管理器注入随机 `TRADELOOM_ENTERPRISE_SECRET_KEY` 和 DB 密码、显式主机与 HTTPS 来源。配置示例（域名、数据库和秘密来源替换为已授权的私有部署值）：

```sh
export DJANGO_SETTINGS_MODULE=config.enterprise_settings
export TRADELOOM_ENTERPRISE_SECRET_KEY="$(secret-tool-read tradeloom/django-secret-key)"
export TRADELOOM_ENTERPRISE_ALLOWED_HOSTS=workbench.example.org
export TRADELOOM_ENTERPRISE_CSRF_TRUSTED_ORIGINS=https://workbench.example.org
export TRADELOOM_ENTERPRISE_BIND_HOST=127.0.0.1
export TRADELOOM_ENTERPRISE_HTTPS=1
export TRADELOOM_DB_NAME=tradeloom
export TRADELOOM_DB_USER=tradeloom_service
export TRADELOOM_DB_PASSWORD="$(secret-tool-read tradeloom/postgres-password)"
export TRADELOOM_DB_HOST=postgres.private.example.org
export TRADELOOM_DB_PORT=5432
export TRADELOOM_ENTERPRISE_DATABASE_ALLOW_REMOTE=1
export TRADELOOM_ENTERPRISE_DATABASE_SSLMODE=verify-full
python manage.py migrate --noinput
python manage.py configure_enterprise_groups
python manage.py bootstrap_enterprise_admin
python -m pip install gunicorn
python manage.py collectstatic --noinput
gunicorn config.wsgi:application --bind 127.0.0.1:8000
```

`secret-tool-read` 是部署方秘密管理器的示意命令，不能把实际密钥替换进版本库或命令记录。若 PostgreSQL 不在 loopback，必须启用 TLS；推荐 `verify-full`，其它 SSL mode 需要单独审查。Django 进程固定绑定 loopback，由 HTTPS 反向代理转发，并设置正确的代理 HTTPS 头。远端部署还需配置静态资源收集与备份恢复。随附的 Windows Server 启动脚本使用 Waitress 提供回环 HTTP 服务，并通过 WhiteNoise 提供静态资源。

自托管 Django 部署需由维护人员配置并审核反向代理、源站隔离、TLS 和访问策略。Windows Server 包另提供 [Cloudflare 发布流程](windows-two-role-quickstart.md)。

## 控制台与分发

账号、角色、个人端版本和操作入口见[企业控制台快速入门](enterprise-console-quickstart.md)。服务器包与个人端包分别分发；仅服务器包携带数据库运行环境。
