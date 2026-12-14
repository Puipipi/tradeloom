织贸本机老板版（Local Owner）

首次安装
1. 使用安装程序安装，或将完整压缩包解压到一个新的程序文件夹。
2. 从开始菜单打开 TradeLoom Local Owner。使用压缩包时双击 Start-LocalOwner.vbs。
3. 首次启动会自动准备本机 PostgreSQL 和织贸服务。全新老板版优先使用 27418 和 56428，避开分离服务端的默认端口。端口被占用时会选择并保存其他可用端口。以后使用同一 Windows 账号从原入口打开。
4. 启动后直接进入老板业务工作台。日常业务无需织贸登录、验证码、SMTP 或模型密钥。使用模型时再配置 DSH 账号或 API Key。需要发信时，可在“服务器管理”中的“登录安全”配置 SMTP。
5. 在“工作台工具”中选择“服务器管理”，可在当前已验证的老板会话内打开原有服务器管理场景；从服务器管理选择“老板工作台”返回。切换会保留当前登录会话并再次核对老板权限。

窗口和托盘
点主窗口的关闭按钮会收至 Windows 系统托盘。双击托盘图标或再次打开快捷方式可恢复窗口。右键选择“彻底退出（同时停止本机服务）”会停止本机老板版服务及其数据库。分离服务端独立运行。

本机数据和升级
- 数据目录固定为 `%LOCALAPPDATA%\TradeLoomLocalOwner\Data`。
- Electron 配置与登录资料固定为 `%LOCALAPPDATA%\TradeLoomLocalOwner\Profile`。
- 从 RC.34 升级前，保存工作并关闭其他老板版窗口。打开新版时，如果检测到旧后台，选择“保留数据并升级”。程序会短暂停止本机旧服务，保留数据库和程序的恢复副本，随后自动进入工作台。选择“暂不升级”会退出本次启动，旧服务保持原状。全新安装无需此步骤。
- 如需手动更新，关闭老板工作台后，服务可能继续在后台运行。先运行当前程序包内 `Stop-LocalOwnerServer.ps1`，确认服务停止；然后将新的完整 Local Owner 包解压到新程序目录，在新目录运行 `Update-LocalOwnerServer.ps1`，完成后再运行 `Start-LocalOwner.vbs`。更新入口只接受带有本机老板版标记、且当前配置未启用公网 HTTPS 的包，并调用共用的冷更新流程。
- 升级失败时请保留数据目录及其中的 upgrade- 恢复副本。请勿单独还原程序或数据库。原数据、配置和登录资料仍保留在对应用户目录中，普通升级时请勿删除或改名。
- 不要为 Local Owner 指定其他 Server 安装的数据目录。首次安装和普通登录使用本机回环地址；不会自动发布公网地址，也不要求设置 Cloudflare。

隔离验收（仅测试）
若要用新空数据验证安装而不使用当前 Windows 账号的永久目录，可在专用测试 PowerShell 中设置进程级环境变量，再启动：

  $env:LOCALAPPDATA = Join-Path $env:TEMP ('TradeLoom-LocalOwner-QA-' + [guid]::NewGuid().ToString('N'))
  Write-Output $env:LOCALAPPDATA
  .\Start-LocalOwner.vbs

Electron 和其 PowerShell 服务子进程都继承这一测试路径，因此数据和配置资料均留在该隔离根目录。请记录显示的测试路径，重开时使用同一路径。停止测试服务时，在同一 PowerShell 环境中运行 `.\Stop-LocalOwnerServer.ps1`。关闭测试后，日常 Windows 登录的 `%LOCALAPPDATA%` 不受影响。
