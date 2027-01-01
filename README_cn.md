<p align="center">
  <img src="docs/assets/readme/hero-banner.png" alt="TradeLoom · 织贸工作台" width="100%" />
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong>
</p>

<p align="center">
  <a href="https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61"><img src="https://img.shields.io/badge/版本-v6.18.0--rc.61-08CAAE?style=flat-square" alt="版本 v6.18.0-rc.61" /></a>
  <img src="https://img.shields.io/badge/平台-Windows%20x64-0C2542?style=flat-square" alt="平台 Windows x64" />
  <img src="https://img.shields.io/badge/技术栈-Electron%20%7C%20Django%20%7C%20PostgreSQL%2017-0369A1?style=flat-square" alt="技术栈" />
  <img src="https://img.shields.io/badge/数据安全-本地优先%20%26%20DPAPI%20加密-0F766E?style=flat-square" alt="本地优先与加密" />
</p>

---

## 什么是织贸工作台（TradeLoom）？

**织贸工作台（TradeLoom）** 是一款面向**中小工贸一体外贸企业**的本地优先桌面与团队协同工作台。

在实际外贸与轻加工经营中，客户线索、展会报价表、车间工时表、采购合同、生产指令单、装箱单与回款记录往往散落在微信、零散 Excel 和本地文件夹里。织贸工作台将**“拓客 → 核价 → 采购 → 生产 → 出货与收款放单”**整合成一套结构化、可追溯的工作流，同时坚持**核心商业数据留在本地、关键业务决策由人确认**。

- **本地数据主权**：内置独立的 PostgreSQL 17 数据库与原件对象仓，报价、工价、客户资料与模型密钥（Windows DPAPI 加密）均由企业自主掌握。
- **确定性规则 + AI 协同**：AI 助手负责整理非标资料、提炼跟进要点与辅助分析；涉及起订量（MOQ）补价、成本毛利、仓库防超领及收款放单的硬核逻辑均由高精度确定性程序严格校验，杜绝“算错账”和越权操作。
- **三形态平滑演进**：单人或老板本机使用可直接安装**老板合并版（LocalOwner）**，开箱即用；多人跨厂协作可部署**服务端（Server）+ 个人端（Personal）**，按岗位与工厂精细隔离数据。

---

## 三版形态与下载

Windows x64 单机使用只需老板版。多人协作时，先在一台电脑部署服务器，再让员工使用个人端或安卓端连接。已有业务数据请先备份。

**[下载老板版 ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-LocalOwner-Windows-x64-v6.18.0-rc.61.zip)** · [服务器 ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-Server-Windows-x64-v6.18.0-rc.61.zip) · [个人端 ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-Personal-Windows-x64-v6.18.0-rc.61.zip) · [安卓测试 APK](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-enterprise-test-124006.apk)

[RC.61 发布页](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61) · [安装与升级说明](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/Quickstart-zh-CN.md) · [SHA-256 校验值](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/SHA256SUMS.txt) · [新版界面预发布](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61-ui.1)

| 版本形态 | 适用场景 | 核心特点 |
| :--- | :--- | :--- |
| **LocalOwner（老板合并版）** | 单机办公、小微工厂老板独立跟单 | 在同一台 Windows 电脑内置服务端与老板工作台，优先使用独立本机回环端口（`27418` / `56428`）；日常业务免登录，不依赖 SMTP 或公网配置。 |
| **Server（企业服务端）** | 多人协作团队、多工厂统一管控 | 独立运行企业服务、PostgreSQL 17 数据库与服务端管理台，支持账号/用户组管理、34 项精细权限配置、冷更新与备份恢复，支持本机回环或 HTTPS 部署。 |
| **Personal（员工个人端）** | 业务、采购、质检、仓管、财务等岗位 | 连接企业服务端，按所属工厂与岗位权限加载界面与角色助手，严格隔离跨厂记录，撤权后原链接即时拒绝访问（403）。 |

---

## 产品实机展示

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/readme/showcase-overview.png" alt="生意进度与工作总览" />
      <br />
      <sub><strong>生意进度与工作总览</strong> — 聚合找供应商、采购询价、找客户、成本与售价、客户报价、生产与采购、出货与收款、人员分工 8 大高频入口，并按约定日期自动汇总到期跟进事项。</sub>
    </td>
    <td width="50%">
      <img src="docs/assets/readme/showcase-cost-quote.png" alt="全流程订单工作台与供应商比选" />
      <br />
      <sub><strong>14 环节订单协同与供应商比选</strong> — 在同一张订单内打通客户跟进、款式包装、同款比价、工时与报价测算、合同定金、领料排期与单据核对。</sub>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/readme/showcase-shipping-release.png" alt="出货装箱、回款核销与放单确认" />
      <br />
      <sub><strong>出货装箱、回款核销与放单风控</strong> — 自动汇总箱数、体积（CBM）与净毛重，登记实收金额至待收归零后再登记正本寄出或电放确认，全流程可按单号回查。</sub>
    </td>
    <td width="50%">
      <img src="docs/assets/readme/showcase-permissions.png" alt="34项多厂精细权限矩阵" />
      <br />
      <sub><strong>34 项多厂精细权限矩阵</strong> — 在服务端按工厂与职责细粒度分配读写边界，确保跨厂产量、车间私密交接与核心报价互不越权。</sub>
    </td>
  </tr>
</table>

---

## 核心功能详解

### 1. 客户洞察与主动拓客
- **公开名录寻客**：在「客户洞察 → 寻找新客户」按产品、目标市场与渠道类型（区域代理/批发商/零售商）自动检索美国、英国、加拿大等公开行业名录与商家官网，支持批量去重、本机网页缓存与断点续扫。
- **官网核实与同品拓客**：输入目标公司公开域名即可核查其经营形态（批发、制造、代理、零售）与公开联系页；也可依据已知参考客户的产品定位反查同类潜在买家。
- **周期跟进与可选本机排序**：默认基于本地规则运行，无需任何付费搜索或 API 密钥；若本机运行 **Ollama**，可通过环境变量接入本地 GGUF 模型（仅连接 `127.0.0.1:11434`）辅助候选排序。

### 2. 非标准业务资料导入与原件留痕
- **来源原件哈希归档**：支持直接导入外贸企业日常使用的非标准 Excel 工作簿（展会报价表、工时分析表、采购合同、生产指令单等），按 SHA-256 完整留存原件副本。
- **原表与单据并排核对**：内置单元格网格预览与字段核对面板，支持查看原始行号、工作表与公式说明，将来源字段映射到业务台账，减少手工抄表漏项。

### 3. 商品 SKU 台账与多市场汇税试算
- **统一商品档案**：支持逐条登记与 CSV 批量导入导出，沉淀款号、规格、包装与成本构成。
- **实时汇率与关税联动**：一键切换美国（USD）、欧盟（EUR）、英国（GBP）、日本（JPY）、澳大利亚（AUD）、中国香港（HKD）等目的市场，支持刷新外币兑人民币汇率并配置目的国关税率，实时重算商品毛利率。

### 4. 供应商比价与确定性报价引擎
- **多厂条件横比**：记录各合作工厂与备选厂的单价、起订量（MOQ）、含税/含运口径、交期与小单附加费。
- **防报低价拦截机制**：内置高精度 `Decimal` 核价引擎，按材料、工时、包材、分摊费用与目标毛利率试算；当订单低于工厂起订量且小单补价尚未确认时，自动暂停生成客户总价，避免业务员误把未确认费用当成免收而报亏；已确认免收（`0`）、确认加收或达到起订量时正常出价，并保留可复核的报价草稿版本。

### 5. 产供销协同、仓库防超领与多厂权限隔离
- **车间与仓库闭环**：覆盖产量登记、质量抽检、交接记录与仓库发料；领料环节严格校验库存上限（如库存为 10 时，领 11 自动拒绝、领 10 成功放行）。
- **多厂隔离与即时撤权**：同一批次数据按“登记人 / 同厂质检 / 外厂员工 / 老板”精准隔离可见范围，私有交接仅对本人和老板可见；在服务端收回岗位权限后，原链接的读取与提交立即返回 `403` 拦截。

### 6. 出货单证、回款核销与放单控制
- **装箱与物流汇总**：自动统计单笔订单的箱号范围、总箱数、总方数（CBM）、总净重与总毛重。
- **收款放单闭环**：在「到账与支出」登记收款金额与凭证号，实时扣减待收余额；确认回款结清后再执行「放单确认」（寄正本或电放），形成可追溯的财务—业务核销留痕。

### 7. 可编排多面板桌面与按需外部集成
- **自由分屏工作台**：基于 Electron 多面板架构，可将业务面板、授权本地目录、原生文件预览与场景绑定 AI 助手并排展示，支持深色/浅色主题与托盘驻留。
- **按需扩展外部能力**：核心业务零依赖即可运行；需要时可在工作台工具中按需配置本机加密保存的 **DeepSeek API Key**、本地 **Ollama** 模型、**ERPNext** 库存与采购接口，或在服务器管理中配置 **SMTP** 发信。

---

## 系统架构

<p align="center">
  <img src="docs/assets/readme/architecture-overview.png" alt="织贸工作台系统架构总览" width="100%" />
</p>

| 层级 | 技术选型与设计说明 |
| :--- | :--- |
| **桌面客户端** | Electron 多面板可拖拽工作台，支持系统托盘驻留、隔离渲染分区与本地目录授权预览 |
| **业务服务层** | Django + Waitress 企业业务服务（`enterprise_portal` 与 `workbench` 应用，内部业务网页显示名 **TradeWeave**） |
| **数据与存储** | 内置或独立部署的 **PostgreSQL 17**（支持冷更新与备份恢复）+ SHA-256 原始来源文件对象仓 |
| **AI 与本机模型** | 场景绑定角色助手与工作台记忆交接，支持 DPAPI 本地加密 DeepSeek API 与本机 Ollama（`127.0.0.1:11434`） |
| **安全与治理** | 34 项多厂 RBAC 权限矩阵、默认本机回环监听、作用域授权校验与独立隔离测试环境 |

---

## 快速开始

### 方式一 · Windows x64 压缩包

1. 从 [RC.61 发布页](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61)下载所需的成品 ZIP，完整解压到可写目录。GitHub 自动生成的 Source code 包不含运行环境。
2. 根据用途打开解压后的程序。
   - 老板版双击 `Start-LocalOwner.vbs`，首次运行会初始化本机数据库并打开工作台。
   - 服务器双击 `Start-ServerGui.vbs`，按页面提示完成企业设置。
   - 个人端双击 `TradeLoom 企业服务器客户端.exe`，核对管理员提供的企业连接并登录。
3. 安卓报工请使用 124006 测试 APK，连接所在企业的 HTTPS 服务。此包已在 Android 11 模拟器上验证。
4. *（可选）*如需启用内置模型助手，可在「工作台工具 → DeepSeek API Key」中保存本机加密密钥；如需团队发信或 ERP 联动，可在「服务器管理」中按需配置。

<details>
<summary><strong>隔离沙盒启动（测试验收不污染正式数据）</strong></summary>

在 `LocalOwner` 解压目录打开专用 PowerShell 窗口执行：

```powershell
$env:LOCALAPPDATA = Join-Path $env:TEMP ('TradeLoom-Sandbox-' + [guid]::NewGuid().ToString('N'))
.\Start-LocalOwner.vbs

# 测试结束后，在同一 PowerShell 环境中停止隔离服务：
.\Stop-LocalOwnerServer.ps1
```

</details>

### 方式二：从源码运行企业服务

仓库根目录提供标准化的 Windows 企业服务启停脚本：

```powershell
.\Install-EnterpriseServer.ps1
.\Start-EnterpriseServer.ps1
# 本机访问地址：http://127.0.0.1:27417/enterprise/
.\Stop-EnterpriseServer.ps1
```

如需为「客户洞察 → 寻找新客户」启用本机 Ollama 模型辅助排序：

```powershell
$env:TRADELOOM_PROSPECT_LOCAL_MODEL = "qwen2.5:7b"
```

---

## 文档导航

| 文档入口 | 说明 |
| :--- | :--- |
| [老板合并版使用说明](README-Windows-LocalOwner.txt) | 首次安装、本机端口、托盘行为、数据目录与隔离测试方法 |
| [Windows 企业服务部署](docs/enterprise-service.md) | 服务端安装、账号与用户组管理、本机回环与 HTTPS 部署 |
| [Windows 桌面部署说明](docs/windows-desktop-deployment.md) | 安装包校验、目录结构、数据位置与升级迁移边界 |
| [源码开发快速开始](docs/quick-start.md) | 本地源码开发环境搭建与核心入口指引 |
| [运行时准备与升级机制](docs/upgrade-harness.md) | 运行时打包、冷更新流程与备份恢复说明 |
| [技术架构说明](docs/architecture.md) | 模块划分、数据流与核心边界设计 |
| [助手与工作台开发契约](docs/agent-development.md) | 场景助手集成方式与开发者接口规范 |

---

## 贡献与许可

欢迎提交 Issue 或范围明确的 Pull Request。反馈问题时请附上使用版本、复现步骤与实际现象，并请务必使用脱敏演示数据，切勿上传真实客户资料、商业报价或任何密钥凭据。

当前仓库未提供仓库级开源许可证文件，请勿默认按 MIT 授权使用；项目中引用的第三方组件遵循其各自许可证条款。
