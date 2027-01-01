<p align="center"><img src="docs/assets/readme/hero-banner.png" alt="织贸工作台 · TradeLoom" width="100%"></p>

<p align="center"><strong>v1.0.0</strong> &nbsp; · &nbsp; <a href="https://github.com/Puipipi">Puipipi</a> &nbsp; · &nbsp; <a href="README.md">简体中文</a> &nbsp; · &nbsp; <a href="README.en.md">English</a></p>

# 织贸工作台

从询价、核价和报价，到采购、生产报工、出货和收款，围绕同一笔订单协作。可以在一台 Windows 电脑上独立使用，也可以由企业自己部署服务，让同事从电脑或安卓手机接入。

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

## 源码与文档

[开发入口和目录导航](docs/README.md) · [Windows 打包](packaging/windows/README.md) · [Android 构建](apps/tradeloom-android/README.md) · [业务场景示例](docs/business-workflows.md) · [第三方许可说明](docs/third-party.md)

仓库包含织贸业务代码与构建脚本。完整运行环境通过发行附件提供。除已有第三方许可声明外，目前尚未为本仓库统一授予开源许可。反馈问题时请用示例数据，并移除客户信息、账号和连接凭据。
