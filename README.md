<p align="center"><img src="docs/assets/readme/hero-banner.png" alt="织贸工作台 · TradeLoom" width="100%"></p>

<p align="center"><a href="https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0"><strong>v1.0.0</strong></a> &nbsp; · &nbsp; <a href="LICENSE">GPL-3.0-only</a> &nbsp; · &nbsp; <a href="https://github.com/Puipipi">Puipipi</a> &nbsp; · &nbsp; <a href="README.md">简体中文</a> &nbsp; · &nbsp; <a href="README.en.md">English</a></p>

# 织贸工作台 · TradeLoom

织贸是一款面向工厂和外贸团队的本地优先订单工作台。业务员整理询价和报价，采购跟进到货，车间用安卓手机报工，负责人在同一笔订单上核对出货与收款。可以在一台电脑上独立运行，也可以让团队连接自建的 Windows 服务器。

[安装指南](docs/quickstart-v1.md) · [业务流程](docs/business-workflows.md) · [源码目录](docs/README.md) · [参与开发](CONTRIBUTING.md)

## 下载安装

**一台电脑直接用，选[单机合并版](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-LocalOwner-Windows-x64-v1.0.0-Setup.exe)。** 已有企业服务器的员工，按设备选下面的员工端。

| 我想做什么 | 下载 v1.0.0 | 安装后第一步 |
| --- | --- | --- |
| 一个人在本机管理业务 | [Windows 单机合并版](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-LocalOwner-Windows-x64-v1.0.0-Setup.exe) | 打开「织贸工作台 · 单机合并版」，等待初始化完成 |
| 为团队部署服务 | [Windows 企业服务器](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Server-Windows-x64-v1.0.0-Setup.exe) | 在服务电脑配置企业、发信邮箱和访问入口 |
| 从另一台电脑加入团队 | [Windows 员工端](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Personal-Windows-x64-v1.0.0-Setup.exe) | 粘贴管理员提供的完整公司连接 |
| 在手机上查看订单和报工 | [Android 员工端 APK](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Android-v1.0.0.apk) | 输入企业 HTTPS 地址，核对企业名称后登录 |

[安装与操作说明](docs/quickstart-v1.md) · [便携 ZIP、校验清单与发行说明](https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0) · [反馈问题](https://github.com/Puipipi/tradeloom/issues)

Windows 安装程序适用于 64 位 Windows 10（1803 及以上）或 Windows 11。运行安装程序后从开始菜单打开对应版本。合并版和服务器需要系统自带的 Windows PowerShell 和 VBScript。安卓端需要 Android 8.0 或更高版本、系统 WebView 和企业服务。

> 升级前请备份。Windows 安装程序暂未使用受信任的代码签名证书，请核对来源和 SHA-256。早期安卓测试包与正式版签名不同，请先保存工作、确认提交成功并核实能重新登录，再更换应用。

## 一张订单如何往下走

| 环节 | 在工作台中核对 |
| --- | --- |
| 询价和报价 | 对照供应商、规格和单位换算，重查每次报价依据 |
| 采购和生产 | 查看缺料、到货和排产，把日报填到分配的订单 |
| 出货和收款 | 按款核对装箱、收款和放单条件，再查看交付记录 |

<details>
<summary>界面示例</summary>

以下为历史界面示例，实际入口会随部署方式与权限而变。

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-overview.png"><img src="docs/assets/readme/showcase-overview.png" alt="工作总览 · 查看待办与跟进" width="100%"></a><br>
      <sub><strong>工作总览 · 查看待办与跟进</strong></sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-cost-quote.png"><img src="docs/assets/readme/showcase-cost-quote.png" alt="成本与报价 · 核对供应商和用量" width="100%"></a><br>
      <sub><strong>成本与报价 · 核对供应商和用量</strong></sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-shipping-release.png"><img src="docs/assets/readme/showcase-shipping-release.png" alt="出货与放单 · 核对装箱与收款" width="100%"></a><br>
      <sub><strong>出货与放单 · 核对装箱与收款</strong></sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-permissions.png"><img src="docs/assets/readme/showcase-permissions.png" alt="账号与权限 · 按岗位分配范围" width="100%"></a><br>
      <sub><strong>账号与权限 · 按岗位分配范围</strong></sub>
    </td>
  </tr>
</table>

</details>

## 源码与开发

| 任务 | 从这里开始 |
| --- | --- |
| 修改 Windows 客户端、企业服务器或安卓端 | [应用入口](apps/README.md) |
| 查看订单、报价和报工的页面及服务 | [企业门户](enterprise_portal/) · [业务测试](enterprise_portal/tests/) |
| 调整工作流、记忆或 ERPNext 连接 | [工作台](workbench/) · [ERPNext 适配器](workbench/erpnext/) · [业务插件](packages/tradeloom-shell/) |
| 构建、验证或查询历史源码 | [Windows 打包](packaging/windows/README.md) · [Android 构建](apps/tradeloom-android/README.md) · [检查命令](docs/README.md) · [历史索引](docs/archive/README.md) |

`main` 用于维护当前源码。复核已发布安装包时，请使用对应的 [v1.0.0 源码快照](https://github.com/Puipipi/tradeloom/tree/v1.0.0)和发行页的校验文件。Windows 安装程序使用已核验的便携包作为输入，运行环境随发行包提供。

## 许可证

织贸自有代码采用 [GNU GPL 第 3 版](LICENSE)（`GPL-3.0-only`）。允许商用和收费服务。分发受许可覆盖的修改版时须遵守 GPLv3，包括按要求向接收者提供对应源码。[第三方组件和授权范围](docs/third-party.md)
