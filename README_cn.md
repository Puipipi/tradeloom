<p align="center">
  <img src="docs/assets/readme/hero-banner.png" alt="织贸工作台 · TradeLoom" width="100%">
</p>
<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp; <a href="README_cn.md">简体中文</a> &nbsp;·&nbsp;
  <a href="docs/rc61-desktop.md">RC61 业务指南</a> &nbsp;·&nbsp;
  <a href="apps/tradeloom-android/README.md">Android 构建指南</a> &nbsp;·&nbsp;
  <a href="Windows-Quickstart-zh-CN.md">RC60 快速上手</a>
</p>
<p align="center">
  <a href="https://github.com/Puipipi/tradeloom/archive/refs/heads/progress/rc61-desktop-x1245-preui.zip"><img alt="RC61 source ZIP" src="https://img.shields.io/badge/RC61-Source_ZIP-116B65?style=flat-square"></a>
  <a href="https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.60"><img alt="Windows x64 RC60 Download" src="https://img.shields.io/badge/Windows_x64-RC60_Download-194C82?style=flat-square"></a>
</p>

# 织贸工作台

织贸工作台面向工贸一体企业和外贸团队，支持在本机或企业自管服务器上处理业务。从供应商报价表到客户报价、采购合同、车间交接和出货，同一笔订单的原始资料、计算依据和确认记录都能回查。接手的人可以看清改了什么、为什么改。

> [!NOTE]
> **RC61 源码预览** · 本分支涵盖报价、采购、生产、出货与收付款核对，也更新了部分 Windows 启动与登录检查、业务文件清单和 Android 客户端源码。受保护的桌面运行时仍单独提供。
>
> **Windows 下载仍是 RC60。** 请配合[旧版安装指南](Windows-Quickstart-zh-CN.md)使用。源码压缩包不含新版安装程序或已签名的 APK。

企业登录前请配置验证邮件并分配角色。接入 ERPNext 时，先绑定目标公司，再核对单据映射。外部服务需分别配置。[业务指南](docs/rc61-desktop.md)列出了本地检查、部署验证与设备验收各自的范围。

## 从手头的问题开始

| 想弄清什么 | 在工作台里怎么查 |
| --- | --- |
| 哪些品类在目标市场卖得好？ | 按年份和市场比较成交样本，查看品类、颜色、材质和价位分布。挂牌价与成交价分开看。 |
| 上次联系后，客户回复了吗？ | 核对公司身份、沟通渠道、往来方向和停联记录。跟进草稿先由人审阅。 |
| 客户的目标价能不能接？ | 核对单位换算、损耗、包装、人工和运费。反推采购上限后再正算，检查报价是否超标。 |
| 工厂确认的是哪一版？ | 回看生产指令、物料清单、产前样整改、供应商凭据和合同回签。 |
| 哪一款可能拖累整单出货？ | 逐款查合格到货，再看停机、白班产能和下一工序积压。调人前对比两条线的影响。 |

### 用一笔模拟订单看两处容易出错的地方

**按公斤采购，按码报价。** 38 毫米宽的织带实测每公斤 29.5 码，10 公斤可折 295 码。换成 76 毫米宽，若实测每公斤 14.75 码，10 公斤只能折 147.5 码。选报价时需核对带宽、实测依据、日期和确认记录。[查看换算测试](enterprise_portal/tests/test_supplier_conversion.py)

**五款一起出货。** 四款已经齐料，第五款需要 100 个，只有 75 个验收合格。老板在生产与采购首页就能看到还差 25 个。待复检的货要等验收通过才计入合格到货。[查看齐套预警测试](enterprise_portal/tests/test_ready_alert.py)

## 界面一览

以下为仓库已有的历史界面示例。RC61 的布局与入口会随版本和账号权限变化。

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

## 从源码开始

[Android 项目源码与构建步骤](apps/tradeloom-android/README.md) · [源码说明](apps/tradeloom-android/SOURCES.md) · [设备检查清单](apps/tradeloom-android/DEVICE-CHECKS.md)

在 [业务指南](docs/rc61-desktop.md) 中跟一笔模拟订单，查看报价、排产和调人试算。只想验证页面刷新逻辑时，可以用 Node.js 和 jsdom 跑六项检查，观察旧响应、权限变化和草稿保留，无需启动数据库。

<details>
<summary><strong>开发与运维资料</strong></summary>

[系统架构](docs/architecture.md) · [业务应用](enterprise_portal/) · [工作台](workbench/) · [回归测试](enterprise_portal/tests/)

- [源码快速开始](docs/quick-start.md)
- [服务端部署](docs/enterprise-service.md)

</details>

## 反馈问题

请注明版本、使用角色和最短复现步骤。用模拟数据替换客户信息、内部文件和凭据。当前快照没有仓库级许可证文件，第三方组件的许可条款请单独核对。
