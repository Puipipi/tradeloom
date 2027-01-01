# TradeLoom RC61 business workflows · 织贸工作台 RC61 业务指南

[English README](../README.md) · [简体中文首页](../README_cn.md) · [RC61 source ZIP / 源码下载](https://github.com/Puipipi/tradeloom/archive/refs/heads/progress/rc61-desktop-x1245-preui.zip) · [Earlier Windows release / 旧版 Windows RC60](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.60)

The **RC61 source preview** includes the [business application](../enterprise_portal/), [workbench](../workbench/), selected Windows startup and sign-in changes, the business inventory and Android source. Protected desktop runtimes remain separate. The linked Windows binaries and [installation guide](../Windows-Quickstart-zh-CN.md) are for **RC60**.

**RC61 源码预览**包含业务应用、工作台、部分 Windows 启动与登录改动、业务文件清单及 Android 源码。受保护的桌面运行时仍单独提供。上方 Windows 下载和安装指南均对应 **RC60**。

## Follow an order · 跟一笔模拟订单

1. **Review the source / 核对来源**  
   In 资料导入与核对, inspect the worksheet and source cells before confirming an import. 上传原件和确认写入是两个步骤。表格改版后请重新核对引用。
2. **Compare suppliers / 比较报价**  
   Match specification, quantity, units, currency and freight basis. Keep an unknown destination separate. 先看同规格、同数量、同单位、同币种及同交货口径的报价，避免重复加运费。[Conversion examples / 单位换算](../enterprise_portal/tests/test_supplier_conversion.py) · [Reverse pricing / 反推报价](../enterprise_portal/tests/test_roll_reverse.py)
3. **Check the deadline / 核对交期**  
   In 生产与采购 → 齐套与排产, check accepted quantities and outstanding styles. Two stations at 1,250 good units each per day cover 5,000 units in two full days. An order for 5,001 is one unit short. 两个工位各日产 1,250 件，两个完整白班最多做 5,000 件。停机时原排期只能作为参考，假设复工日不会登记实际复工。[Capacity cases / 产能用例](../enterprise_portal/tests/test_capacity_backplan.py)
4. **Check both lines before moving staff / 调人前两边都算**  
   From the plan or production report, open 在制品监测与调人试算. Compare the source line’s lost output, the target’s gain and the next operation’s queue. 试算只覆盖今天余班，次日按原产能估算。前道预计产出不算作已经交接的实物。试算不会派工。[Transfer cases / 调人用例](../enterprise_portal/tests/test_trade_balance.py)

5. **Reconcile before release / 放行前核对**
   Compare accepted quantities, shipment records and payments against the order. Review returns and reversals before acting on an outstanding balance. 核对采购到货、销售出货与收付款记录。发现退货或冲销时，先查原单及核销记录，再按权限处理放行。[Reconciliation / 对账](../enterprise_portal/tests/test_trade_reconciliation.py) · [Release checks / 放行检查](../enterprise_portal/tests/test_bl_release.py)

## Enterprise setup · 企业接入

| Area / 项目 | What the operator must check / 使用前核对 |
| --- | --- |
| Access / 登录 | Configure verification mail and test delivery to an authorized recipient. Check the assigned role before opening an order. 配置验证邮件，确认授权收件人能收到邮件，并核对订单访问权限。 |
| ERPNext | [Bind the company](../enterprise_portal/bridge_connection.py), check [record mappings](../enterprise_portal/bridge_mapping.py) and review the proposed transaction before submitting. 绑定目标公司，核对往来单位和物料映射，提交前复核单据。 |
| Other providers / 外部服务 | Configure each provider separately. Check the intended account and permission scope before enabling it. 逐项配置所需服务，启用前核对账号及权限范围。 |

## Android from source · 从项目源码构建 Android 客户端

Use the [project build guide](../apps/tradeloom-android/README.md) for prerequisites and local signing instructions. With the SDK and JDK configured, run these commands from the repository root. 先按[项目构建指南](../apps/tradeloom-android/README.md)准备环境，在仓库根目录运行以下命令。

```powershell
Set-Location apps/tradeloom-android
python -I -B tests/test_build.py
python -I -B build.py --unsigned
```

The unsigned build is for comparison. Installation requires signing. Use the [device checklist](../apps/tradeloom-android/DEVICE-CHECKS.md) to verify the installed client against an authorized server. 未签名构建供核对使用，安装前需签名。请按设备清单在获准使用的服务器上验证登录和业务操作。

## Check page refresh behaviour · 验证页面刷新

From the repository root, open a fresh PowerShell session with Node.js 24. If you already have jsdom 26.1.0, set `TRADELOOM_DOM_MODULE` to its absolute module directory and skip the installation block. The optional block downloads jsdom and dependencies into a new temporary directory. It leaves the checkout untouched.

在仓库根目录打开新的 PowerShell 窗口，使用 Node.js 24。已有 jsdom 26.1.0 时，将 `TRADELOOM_DOM_MODULE` 指向该模块的绝对目录，直接运行第二段。第一段仅供需要安装依赖时使用，会联网下载到新建的临时目录。

```powershell
$prefix = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $prefix | Out-Null
npm.cmd install --prefix $prefix --ignore-scripts --no-audit --no-fund --no-save jsdom@26.1.0
if ($LASTEXITCODE -ne 0) { throw 'jsdom installation failed' }
$env:TRADELOOM_DOM_MODULE = Join-Path $prefix 'node_modules/jsdom'
```

```powershell
node --test enterprise_portal/tests/trade-readiness.test.mjs enterprise_portal/tests/trade-balance.test.mjs
```

| Suite / 测试 | What to check / 观察点 |
| --- | --- |
| [Readiness / 齐套](../enterprise_portal/tests/trade-readiness.test.mjs) · 4 | Keep open details and drafts, ignore stale refreshes and clear private content on a scope mismatch or denial. 保留展开项和草稿，忽略过期返回，权限变化时清空私有内容。 |
| [Work in progress / 在制品](../enterprise_portal/tests/trade-balance.test.mjs) · 2 | Refresh quantities without losing draft staffing choices. Invalidate the old comparison and handle failed requests. 刷新时保留调人草稿，标明旧试算失效及刷新失败。 |

These checks exercise page scripts with synthetic responses. A passing run covers only the tested paths. Verify email delivery, provider connections, ERPNext posting, installation and device behaviour separately before deployment.

这些检查使用模拟响应验证页面脚本。部署前还需分别核验邮件送达、外部服务连接、ERPNext 实际过账、安装流程与设备操作。
