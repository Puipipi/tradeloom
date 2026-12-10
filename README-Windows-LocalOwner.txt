织贸本机老板版（Local Owner）

首次安装
1. 将完整压缩包解压到一个新的程序文件夹。
2. 双击唯一启动入口 Start-LocalOwner.vbs。
3. 首次启动会在本机准备 PostgreSQL 和织贸服务。按界面配置 SMTP，收到八位验证码后验证首位管理员邮箱并创建管理员。
4. 以后从同一入口打开。使用该老板账号、密码和绑定邮箱收到的六位验证码登录，默认进入老板业务工作台。
5. 在“工作台工具”中选择“服务器管理”，可在当前已验证的老板会话内打开原有服务器管理场景；从服务器管理选择“老板工作台”返回。切换会保留当前登录会话并再次核对老板权限。

本机数据和升级
- 数据目录固定为 `%LOCALAPPDATA%\TradeLoomLocalOwner\Data`。
- Electron 配置与登录资料固定为 `%LOCALAPPDATA%\TradeLoomLocalOwner\Profile`。
- 关闭老板工作台后，服务可能继续在后台运行。替换程序文件前，先关闭工作台并运行本包内 `Stop-LocalOwnerServer.ps1`；随后将新的完整 Local Owner 包解压到新程序目录，再运行新的 `Start-LocalOwner.vbs`。这两个用户目录会原样保留，普通程序升级不要删除或改名。
- 不要为 Local Owner 指定其他 Server 安装的数据目录。首次安装和普通登录使用本机回环地址；不会自动发布公网地址，也不要求设置 Cloudflare。

隔离验收（仅测试）
若要用新空数据验证安装而不使用当前 Windows 账号的永久目录，可在专用测试 PowerShell 中设置进程级环境变量，再启动：

  $env:LOCALAPPDATA = 'D:\ICT\workspace\staging\<task>\local-appdata'
  .\Start-LocalOwner.vbs

Electron 和其 PowerShell 服务子进程都继承这一测试路径，因此数据和配置资料均留在该隔离根目录。停止该测试服务时，在同一 PowerShell 环境中运行 `.\Stop-LocalOwnerServer.ps1`。关闭测试后，日常 Windows 登录的 `%LOCALAPPDATA%` 不受影响。
