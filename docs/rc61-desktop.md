# TradeLoom RC61 business workflows · 织贸工作台 RC61 业务指南

[English README](../README.md) · [简体中文首页](../README_cn.md) · [Business source ZIP / 业务源码](https://github.com/Puipipi/tradeloom/archive/refs/heads/progress/rc61-desktop-x1235-20261231.zip) · [Windows RC60](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.60)

The 167 business changes are confined to [enterprise_portal](../enterprise_portal/) and [workbench](../workbench/). The launcher, runtime and packaging match the public baseline. Use synthetic inputs to explore this source snapshot.

本分支相对公开进度基线只更新上述两个目录内的 167 个业务文件。启动器、运行时与打包文件保持原样。以下用模拟数据说明业务逻辑，Windows 安装包仍为 RC60。

## Follow an order · 跟一笔模拟订单

1. **Review the source / 核对来源**  
   In 资料导入与核对, inspect the worksheet and source cells before confirming an import. 上传原件和确认写入是两个步骤。表格改版后请重新核对引用。
2. **Compare suppliers / 比较报价**  
   Match specification, quantity, units, currency and freight basis. Keep an unknown destination separate. 先看同规格、同数量、同单位、同币种及同交货口径的报价，避免重复加运费。[Conversion examples / 单位换算](../enterprise_portal/tests/test_supplier_conversion.py) · [Reverse pricing / 反推报价](../enterprise_portal/tests/test_roll_reverse.py)
3. **Check the deadline / 核对交期**  
   In 生产与采购 → 齐套与排产, check accepted quantities and outstanding styles. Two stations at 1,250 good units each per day cover 5,000 units in two full days. An order for 5,001 is one unit short. 两个工位各日产 1,250 件，两个完整白班最多做 5,000 件。停机时原排期只能作为参考，假设复工日不会登记实际复工。[Capacity cases / 产能用例](../enterprise_portal/tests/test_capacity_backplan.py)
4. **Check both lines before moving staff / 调人前两边都算**  
   From the plan or production report, open 在制品监测与调人试算. Compare the source line’s lost output, the target’s gain and the next operation’s queue. 试算只覆盖今天余班，次日按原产能估算。前道预计产出不算作已经交接的实物。试算不会派工。[Transfer cases / 调人用例](../enterprise_portal/tests/test_trade_balance.py)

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

All six passed on Windows with Node.js 24.16.0 and preinstalled jsdom 26.1.0. The tests run the page scripts with synthetic HTML and simulated responses. They do not exercise a live server, browser or installer.

六项检查均使用模拟页面和响应，执行仓库内的实际页面脚本。验证范围不含后端服务、真实浏览器、安装程序或联网安装依赖。
