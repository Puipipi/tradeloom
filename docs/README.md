# 织贸工作台文档

[返回主页](../README.md) · [下载 v1.0.0](https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0) · [English](../README.en.md)

## 使用与维护

- 从 [安装与首次使用](quickstart-v1.md) 确定部署方式。单机合并版自带服务，分离部署的员工端需要管理员提供企业连接。
- 跟着 [一笔订单](business-workflows.md) 查看采购、到货、排产和出货之间的数据关系。
- 管理员可查 [服务端入口](enterprise-server-gui.md)、[日常维护](enterprise-server-operations.md) 与 [更新及恢复](enterprise-server-update.md)。已有数据请先独立备份，并核实可恢复性。

## 源码导航

| 要了解的内容 | 位置 |
| --- | --- |
| Windows 员工端和服务器外壳 | [员工端](../apps/tradeloom-enterprise-client/) · [服务器和单机版](../apps/tradeloom-enterprise-server/) |
| Android 客户端 | [构建与测试](../apps/tradeloom-android/README.md) · [接口约定](../apps/tradeloom-android/SOURCES.md) |
| 企业业务页面和服务 | [企业门户](../enterprise_portal/) · [业务测试](../enterprise_portal/tests/) · [Django 设置](../config/) |
| 工作台、记忆与 ERPNext | [工作台](../workbench/) · [ERPNext 适配器](../workbench/erpnext/) · [业务外壳](../packages/tradeloom-shell/) |
| 桌面集成 | [启动器](../apps/tradeloom-launcher/) · [DSH 组件边界](DSH-基座边界.md) |
| 打包与校验 | [Windows 发行说明](../packaging/windows/README.md) · [工具脚本](../scripts/) · [第三方许可](third-party.md) |
| 数据格式与示例 | [接口约定](../contracts/) · [样例数据](../data/samples/) · [端到端检查](../e2e/) |
| 维护规则 | [参与开发](../CONTRIBUTING.md) · [GPLv3](../LICENSE) · [第三方说明](third-party.md) |

根目录的 PowerShell 和 VBS 文件供 Windows 安装、启停和升级脚本调用。请从[发行页](https://github.com/Puipipi/tradeloom/releases/latest)下载安装包。开发时从 [apps](../apps/README.md) 定位窗口和客户端，从 [config](../config/) 定位服务配置。

## 本地核对

在仓库根目录使用 Python 3.11 以上和 Node.js 24 执行以下检查。Windows 桌面服务测试依赖 Windows PowerShell。测试请使用隔离的临时目录和模拟数据。

```powershell
node scripts/check-dsh-base-boundary.mjs
python -IBS scripts/desktop_business_assets.py
node --test apps/tradeloom-enterprise-server/tests/upgrade-marker.test.cjs
python -IB apps/tradeloom-android/tests/test_build.py
```

## 查找旧版本

[历史索引](archive/README.md)列出旧桌面版源码、打包工具和各阶段验收记录的固定快照。维护旧启动器时，请查阅[构建清单](../apps/tradeloom-launcher/manifests/README.md)。用户安装请使用本页顶部的正式发行版。

请勿把生产配置、数据库、私有签名材料或客户文件提交到仓库。
