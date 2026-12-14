织贸企业服务器（Windows x64）

首次使用
1. 将 ZIP 解压到新文件夹，双击 Start-ServerGui.vbs。首次在空数据目录启动时会自动准备本机 PostgreSQL 数据库和服务。
2. 按邮箱服务商提供的信息填写 SMTP，点击「保存发信配置」。保存后点击「继续设置首位管理员」。保存配置时不会发送邮件。
3. 填写你想使用的织贸账号和能收信的邮箱，点击「发送验证码」。输入收到的八位验证码和设置的密码，点击「验证并创建管理员」。收不到邮件时，检查垃圾邮件或点击「SMTP 已配置 · 查看或重置」核对发件配置。
4. 创建首位管理员后自动打开服务端登录窗口。输入刚创建的账号和密码，再输入绑定邮箱收到的六位登录验证码，即可进入企业工作台。
5. 首次登录后，在本机服务端工作台打开「公网发布」入口，并填写「公司名称」后点击「保存公司名称」。公司连接仍绑定稳定的公司标识。不同版本的入口名称可能不同。本说明对应的 DSH 版本可从窗口顶部「公网发布」或「设置 → 公网发布」打开。较早版本可从「工作台工具 → 个人端连接地址 → 通过 Cloudflare 发布」进入。
   通过 Cloudflare 发布公网 HTTPS：在服务器电脑上，以已验证邮箱的超级管理员登录本机 HTTP 工作台。在「Cloudflare 一键发布」中填写获准使用且未被占用的工作台域名和 Cloudflare API 令牌，再点击「发布并验证 HTTPS」，并在确认窗口继续。域名应是获准的启用中 Cloudflare 区域下的子域名。令牌需在目标账户具备 Cloudflare Tunnel Write，并在目标区域具备 Zone Read 和 DNS Write。域名与令牌权限须覆盖获准的账户和区域。程序为本安装配置专用隧道、连接器和目标 DNS，并验证公网 HTTPS 与公司身份。发布过程中服务会短暂重启。若安装记录了原发布配置，请继续使用该域名重试。
   启用已配置的 HTTPS 反向代理：请维护人员先准备域名、可信证书和反向代理。在本机 HTTP 工作台的「公网发布」页面填写维护人员提供的 HTTPS 地址，点击「验证并启用 HTTPS」。
   仅在同一台电脑使用时，个人端可填入页面显示的本机 HTTP 地址。公网发布和反向代理步骤详见 docs/windows-two-role-quickstart.md 第 3 节。
6. 公网 HTTPS 验证通过后，管理员通过新 HTTPS 地址重新登录，在「公网发布」页面点击「验证并复用已发布连接」或「复制公司连接」，将包含公司标识的完整链接发给个人端用户。个人端粘贴整条链接（同机也可填写本机 HTTP 地址），点击「检查连接」，核对公司名称和服务器地址。一致时点击「确认连接」，用织贸账号、密码和绑定邮箱收到的六位登录验证码进入同一企业工作台，场景和功能按账号权限显示。如有不符请停止。

窗口和托盘
关闭主窗口会收至 Windows 系统托盘，其他个人端仍能连接。双击托盘图标或再次打开快捷方式可恢复窗口。右键选择“彻底退出（同时停止本机服务）”会断开本服务端的连接。请先让同事保存工作。需要继续使用时，重新打开服务端。

管理账号和用户组
首位管理员在服务端工作台的「用户与用户组」区域点击「管理账号」或「管理用户组」，在工作台内新增账号并设置角色分组。然后在「登录安全」的「内部账号绑定邮箱」中发起验证，使用新人邮箱收到的八位验证码完成绑定。绑定后，新人使用账号、密码和六位邮箱验证码登录。

备份数据库时，在本机服务端以已验证的公司所有者身份登录，打开「数据库」，点击「立即备份数据库」。可用「验证备份可恢复」在隔离数据库中验证最近的备份。

默认图形化安装无需编辑配置文件。打包服务使用 Waitress 和 WhiteNoise，并监听本机回环地址。

Advanced startup and maintenance

Start-ServerGui.vbs -WinForms forces the native setup or recovery window before handing off to Electron sign-in. Place -WinForms before other options.
The default data directory is %LOCALAPPDATA%\TradeLoomEnterpriseServer; ports are HTTP 27417 and private PostgreSQL 56427. Existing installations reuse their saved ports, app/runtime and data without replacing configuration or restarting a healthy service. Closing the window leaves the service running. A nonempty directory without server-config.json is refused and retained.
For a custom existing installation, a shortcut may target Windows wscript.exe with arguments:
"<package>\Start-ServerGui.vbs" -DataRoot "<existing-data-directory>" -Port 27814 -PostgresPort 56814
Optional -RuntimeSource selects a trusted runtime bundle for a fresh install. See docs/enterprise-server-gui.md.
Optional -ProfileRoot selects a separate local absolute directory for the Electron profile. Use a separate -DataRoot to isolate the server installation and database as well. -ProfileRoot is available with the Electron launcher.

Upgrade an existing server using a new package folder outside DataRoot. Keep the old package intact. If installing server application changes, stop the old installation and run Update-EnterpriseServer.ps1 from the new package with the original DataRoot while both ports are stopped. It retains a protected cold recovery pair for the old app and database. Do not roll back one without the other after migration. For launcher-only replacement, the new shortcut can reuse the unchanged original DataRoot. Verify both service status and the actual administrator workflow before removing the old installer.

Command-line installation remains available:
Open PowerShell in the package folder and run .\Install-EnterpriseServer.ps1. The command prompts for SMTP configuration and verifies the first administrator mailbox interactively.

First install behind an already configured HTTPS reverse proxy:
Run .\Install-EnterpriseServer.ps1 -ExternalHttpsUrl "https://trade.example.com/enterprise/".
This enables Django HTTPS proxy mode, trusted Host and CSRF origin checks, HTTPS redirects, and Secure session/CSRF cookies. The installer starts the application on loopback HTTP; it does not create a TLS certificate, reverse proxy, tunnel, or DNS record. The trusted proxy must preserve the public Host and set X-Forwarded-Proto: https before forwarding to 127.0.0.1:27417.

The HTTPS URL must use the https scheme, contain no user information, query, or fragment, and have only an empty path, /, or /enterprise/. Do not expose the loopback HTTP or PostgreSQL port directly.

Enable HTTPS for an existing stopped install:
Run .\Stop-EnterpriseServer.ps1 first, then .\Start-EnterpriseServer.ps1 -EnableHttps -ExternalHttpsUrl "https://trade.example.com/enterprise/".
If a handoff URL is already saved in the install, -ExternalHttpsUrl can be omitted. Old configurations without the persisted HTTPS mode remain local HTTP until this explicit switch.

Return an existing stopped install to local HTTP:
Run .\Stop-EnterpriseServer.ps1 first, then .\Start-EnterpriseServer.ps1 -DisableHttps.

Later start/stop:
Run .\Start-EnterpriseServer.ps1 or .\Stop-EnterpriseServer.ps1 from this folder. Start reuses a healthy process only when its HTTP/HTTPS behavior matches the saved configuration.

Use the same Windows account for service start/stop. The manual PowerShell path leaves TLS and DNS deployment to the maintainer and does not change firewall, proxy, or certificate trust settings. The Cloudflare publisher in the GUI provisions the dedicated tunnel and its proxied CNAME.
