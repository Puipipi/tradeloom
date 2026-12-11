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
- 关闭老板工作台后，服务可能继续在后台运行。升级时先关闭工作台并运行当前程序包内 `Stop-LocalOwnerServer.ps1`，确认服务停止；然后将新的完整 Local Owner 包解压到新程序目录，在新目录运行 `Update-LocalOwnerServer.ps1`，完成后再运行 `Start-LocalOwner.vbs`。更新入口只接受带有本机老板版标记、且当前配置未启用公网 HTTPS 的包，并调用共用的冷更新流程。
- 更新期间会按共用流程保留受保护的程序、数据库和配置恢复副本。若更新失败，按更新输出中的恢复提示处理；不要删除恢复副本。更新成功后，原数据、配置和登录资料仍保留在这两个用户目录中，普通程序升级不要删除或改名。
- 不要为 Local Owner 指定其他 Server 安装的数据目录。首次安装和普通登录使用本机回环地址；不会自动发布公网地址，也不要求设置 Cloudflare。

隔离验收（仅测试）
若要用新空数据验证安装而不使用当前 Windows 账号的永久目录，可在专用测试 PowerShell 中设置进程级环境变量，再启动：

  $env:LOCALAPPDATA = 'D:\ICT\workspace\staging\<task>\local-appdata'
  .\Start-LocalOwner.vbs

Electron 和其 PowerShell 服务子进程都继承这一测试路径，因此数据和配置资料均留在该隔离根目录。停止该测试服务时，在同一 PowerShell 环境中运行 `.\Stop-LocalOwnerServer.ps1`。关闭测试后，日常 Windows 登录的 `%LOCALAPPDATA%` 不受影响。
