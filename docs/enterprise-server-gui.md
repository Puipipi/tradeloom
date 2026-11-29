# Windows 企业服务器图形入口

双击包根目录 `Start-ServerGui.vbs` 启动服务器 Electron。使用 `-WinForms` 可打开原生设置或恢复入口。启动器准备独立数据库和服务，复用已启动的本安装服务。

首次使用先配置 SMTP，再发送八位邮箱验证码。填写正确验证码和符合要求的密码后，服务器才创建首位管理员。Electron 当即显示正式登录页，以后正常启动直接进入该页。旧安装缺少 SMTP 或可用管理员邮箱时，会显示对应的恢复步骤。完成登录后，从企业控制台管理账号、SMTP 和现有运营功能。关闭窗口会保留服务。

## 启动与打包

快捷方式目标为 `%WINDIR%\System32\wscript.exe`，参数示例：

```text
"C:\TradeLoom-Server\Start-ServerGui.vbs" -DataRoot "C:\Users\name\AppData\Local\TradeLoomEnterpriseServer-RC14" -Port 27814 -PostgresPort 56814
```

支持 `-DataRoot`、`-RuntimeSource`、`-Port`、`-PostgresPort` 成对参数以及单独 `-Probe`。Electron 窗口另支持 `-ProfileRoot`，填写本机绝对目录以隔离 Electron 本地配置。若要同时隔离服务和数据库，还需另选 `-DataRoot` 和空闲端口。新安装默认使用包内 `enterprise-runtime-bundle`。已有安装沿用配置中保存的端口和路径。不完整的非空数据目录会被拒绝并保留文件，可另选空目录或核查备份。

在原完整服务器包中添加以下文件，并采用本提交的安装脚本：

- 根目录 `Start-ServerGui.vbs`
- `scripts/ServerWindow.ps1`
- `scripts/ServerGuiBackend.ps1`
- `scripts/server-gui-admin.py`
- 修改后的 `scripts/Install-EnterpriseServer.ps1`
- 本文及更新后的 `README-Windows-Enterprise-Server.txt`

完整包包括服务器 Electron 和 `enterprise-runtime-bundle`，以及原安装、启停和 HTTPS 支持脚本。命令行安装提供相同的 SMTP 和邮箱验证流程，图形后台使用内部 `-DeferAdministratorSetup` 开关交给界面继续设置。

## 归属与首次创建

后台复用固定安装、启动与健康检查。操作前要求 `install_root` 等于 DataRoot，应用、运行库、数据库分别位于其 `app`、`runtime`、`postgres-data`；Django/PG 的可执行路径、PID/监听者、当前 Windows SID 和健康模式须一致。归属不符或不健康时显示明确错误，不隐式停止/重启。并发启动同目录使用命名互斥锁。

外置 Python helper 直接使用已安装运行库和应用，不往已有 app 中复制代码、不写版本或 pycache。账号密码仅从窗口经过两跳 UTF-8 stdin；不进入参数、环境、文件或日志。数据库服务自己的随机凭据仍按原安装方式管理。首建使用 Django 账号与密码验证和数据库事务 advisory lock；任何已有超级管理员（含停用管理员）均拒绝再次首建，避免把首次引导用作账号恢复。

## 在线数据库备份和恢复验证

在本机服务器 Electron 中，以已绑定邮箱并完成验证的老板账号登录。打开「数据库」，点击「立即备份数据库」。完成后，工作台显示最近一次备份的时间、大小、文件名和保存目录。每套安装同一时间可以执行一次备份或恢复验证，数据库和网页服务在操作期间继续运行。

点击「验证备份可恢复」。工作台检查最近一次备份的本机签名和完整性，将备份还原到隔离的空 PostgreSQL 数据库，再核对公司标识及关键表是否可读取。验证完成后清理临时数据库。没有本机签名的旧备份仍会显示，请先创建新备份再验证。

备份为 PostgreSQL 自定义格式，保存在当前安装的 `DataRoot/backups/database`。文件包含数据库中的账号、用户组和业务记录。请从工作台显示的私有目录取用并妥善保管。完整恢复或迁移需另行操作，并准备业务附件、服务配置和发信凭据。

## 复测

```powershell
cscript.exe //nologo .\Start-ServerGui.vbs -Probe
python .\scripts\tests\verify-server-gui.py --qa-root C:\isolated-new-qa --runtime-source C:\trusted-runtime-bundle --port 27849 --postgres-port 56849
python .\scripts\tests\verify-server-database-backup.py --runtime-source C:\trusted-runtime-bundle
```

`-Probe` 经 WScript 启动 WinPS5.1，检查原生窗体和控件。集成测试使用独立 PostgreSQL 和 HTTP 服务，核对旧创建请求被拒、登录入口、运行服务复用和拒绝错误归属。Django 的 `enterprise_portal.tests_first_admin` 覆盖错误及过期验证码、邮箱纠正、密码校验、并发创建、旧账号和两步登录。

图形首屏、按钮点击和浏览器呈现须另行实际观察；探针与 HTTP 验证不能替代该项。测试结束后仅停止测试自己的 DataRoot，测试数据和脱敏证据保存在源码树外。

## 启动窗体可见性回归

启动器以正常首窗显示状态创建 Windows PowerShell，再由 `-WindowStyle Hidden` 隐藏控制台，避免把 `SW_HIDE` 启动状态传给第一个 WinForms 窗口。启动器等待窗体进程；启动失败或异常退出时显示固定错误提示，不回显内部输出。参数转义与 RemoteSigned 保持原契约。

`python scripts/tests/verify-launch-visibility.py --launcher Start-ServerGui.vbs` 在独立、从不切换激活的 Windows desktop 对象中运行真实 VBS → WinPS → 完整产品窗体。明确的 `-VisibilityProbe` 仅关闭后台状态调用，检查自身窗体及控制台原生可见性后自行关闭；不会读安装配置或调用服务。原 style 0 回路退出 2（窗体隐藏）；正常 style 1 配合 PowerShell Hidden 后退出 0（窗体可见、控制台隐藏）。含中文、空格和单引号的包路径也通过；原 `-Probe` 仍通过。

此程序验证首窗显示意图，不构成用户实际桌面呈现、控制台瞬时闪现或远端双击验收。未启动或重启业务服务。

## 原生窗口主题

原生服务器窗口沿用个人端与控制台配色，正文使用 Segoe UI。设置窗口、绑定邮箱和 SMTP 页使用同一主题。

每次启动读取 Windows `AppsUseLightTheme`；高对比度设置优先，使用 SystemColors、原生按钮和标签页，不覆盖系统高对比方案。深色模式下对禁用按钮、标签与组标题补绘可读的次要文字，保留禁用状态；错误通过原有明确文字表达，不仅依赖颜色。原启动器首窗可见性修复保持不变。

视觉复测在独立、从不激活的 Windows desktop 对象中进行：

```powershell
python scripts/tests/verify-launch-visibility.py --launcher Start-ServerGui.vbs --theme Light --output-root <新的隔离目录>
python scripts/tests/verify-launch-visibility.py --launcher Start-ServerGui.vbs --theme Dark --output-root <新的隔离目录>
python scripts/tests/verify-launch-visibility.py --launcher Start-ServerGui.vbs --theme HighContrast --output-root <新的隔离目录>
```

视觉探针使用空白账号信息和合成数据目录，覆盖首次设置、恢复邮箱和 SMTP 页。HighContrast 探针使用 SystemColors 分支。实际缩放及远程桌面呈现由部署验收核对。
