# TradeLoom · 初赛 Windows 三版快速入门

从 [v6.18.0-rc.24 预发行](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.24) 下载所需的 Windows x64 ZIP。按发布页的摘要记录核对下载文件，完整解压到可写目录。

## 同机演示 Server 和 Personal

1. 打开 Server 目录，双击 **Start-ServerGui.vbs**。新安装时按界面准备服务，等待网页服务与 PostgreSQL 就绪。
2. 按向导配置用于测试的发信服务并建立第一个管理员。保留服务端显示的连接地址，首次本机安装通常为 **http://127.0.0.1:27417**，自定义端口以窗口显示为准。
3. 在同一台 Windows 电脑打开 Personal 目录并双击 **TradeLoom 企业服务器客户端.exe**。输入整条本机连接地址，使用「检查连接」及「确认连接」，再按账号状态完成登录。老板与登记员各自看到获准的工作区。
4. 检查工作总览、产品资料、订单与生产、客户和交付。配置 ERPNext、模型或公网连接前，先查看此版本的验证范围和配置要求。

## 单机使用老板合并版

完整解压 LocalOwner，双击 **Start-LocalOwner.vbs** 并跟随本机设置步骤。该版本把本机服务与老板工作台放在同一套程序中。使用该版本窗口显示的地址和独立数据目录。

## 关窗、停止和更新

- 关闭 Server 窗口与停止服务是两种操作。要停服或升级，请使用该版随附的 **Stop-EnterpriseServer.ps1**。老板合并版使用 **Stop-LocalOwnerServer.ps1**。
- 更新前保存同一安装的数据和恢复备份，再完整替换程序目录。Server 使用新包内的 **Update-EnterpriseServer.ps1**，LocalOwner 使用新包内的 **Update-LocalOwnerServer.ps1**。按各自安装说明传入该版原数据目录。
- Personal 更新时替换完整程序目录，并继续用原 Windows 用户运行，以保留企业连接和本机账号配置。
- `127.0.0.1` 仅指当前电脑。跨电脑和公网从现有部署的管理员处获取适用地址及认证方式。
