织贸企业服务器（Windows x64）

首次使用
1. 将 ZIP 解压到新文件夹，双击 Start-ServerGui.vbs。首次在空数据目录启动时会自动准备本机 PostgreSQL 数据库和服务。
2. 按邮箱服务商提供的信息填写 SMTP，点击「保存发信配置」。保存后点击「继续设置首位管理员」。保存配置时不会发送邮件。
3. 填写你想使用的织贸账号和能收信的邮箱，点击「发送验证码」。输入收到的八位验证码和设置的密码，点击「验证并创建管理员」。收不到邮件时，检查垃圾邮件或点击「SMTP 已配置 · 查看或重置」核对发件配置。
4. 创建首位管理员后自动打开服务端登录窗口。输入刚创建的账号和密码，再输入绑定邮箱收到的六位登录验证码，即可进入企业工作台。
5. 首次登录后，在服务端打开「工作台工具 → 个人端连接地址」，在「公司名称」中填写可识别的正式名称并点击「保存公司名称」，公司连接仍绑定稳定的公司标识。同一台电脑上的个人端可填入页面显示的本机 HTTP 地址。其他设备需使用公司的可信 HTTPS 地址。由维护人员事先准备域名、可信证书和反向代理，再由已验证邮箱的超级管理员在此填写地址并点击「验证并启用 HTTPS」。验证通过并重新登录后，点击「复制公司连接」，将整条链接发给个人端用户。
   有 Cloudflare 区域时，也可在本机工作台选「通过 Cloudflare 发布」，填入区域、未使用的一级子域名及受限的 API 令牌。经专用隧道和本安装身份验证启用 HTTPS 后，按上述步骤重新登录及复制连接。详见 docs/windows-two-role-quickstart.md。
6. 在个人端粘贴管理员提供的整条公司连接（同机可填写本机地址），点击「检查连接」，核对显示的公司名称和服务器地址是否与管理员提供的信息一致，如有不符请停止；一致时点击「确认连接」，用织贸账号、密码和绑定邮箱收到的六位登录验证码登录，直接进入同一企业工作台，场景和功能按账号权限显示。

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

Use the same Windows account for service start/stop. The package does not deploy production TLS infrastructure or change DNS, firewall, proxy, or certificate trust settings.
