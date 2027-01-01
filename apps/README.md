# 应用入口

[下载正式版](https://github.com/Puipipi/tradeloom/releases/latest) · [源码导航](../docs/README.md) · [安装与首次使用](../docs/quickstart-v1.md)

| 目录 | 运行角色 | 主要职责 |
| --- | --- | --- |
| [tradeloom-enterprise-server](tradeloom-enterprise-server/) | Windows 单机合并版、企业服务器 | 两个版本共用桌面宿主。单机版在本地打开工作台，企业服务器为员工端提供服务 |
| [tradeloom-enterprise-client](tradeloom-enterprise-client/) | Windows 员工端 | 连接企业、登录、加载员工工作台 |
| [tradeloom-android](tradeloom-android/) | Android 员工端 | 使用企业 HTTPS 入口查看业务、提交报工。需要企业服务 |
| [tradeloom-launcher](tradeloom-launcher/) | 桌面集成层 | 连接 DSH、场景和业务插件，维护启动与升级兼容性 |

订单页面、权限与数据处理主要位于 [enterprise_portal](../enterprise_portal/) 和 [workbench](../workbench/)。涉及本机运行环境的修改请先阅读 [DSH 基座边界](../docs/DSH-基座边界.md)。
