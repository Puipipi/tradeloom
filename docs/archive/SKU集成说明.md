> 历史资料。当前用户请参阅[安装与操作指南](../quickstart-v1.md)。

# SKU 成本台账 · 集成说明

产品资料页（商品 → 产品资料）现在**只有**「SKU 成本台账」——原来的产品资料库
（CSV 导入 / 批次 / 版本历史表格）已于 2026-11-25 下线并从库里清空，页面不再展示。

> **2026-11-25 改造**：这一版把台账从「JSON 文件 + 平铺单文件」重构成和织贸助手
> 其它业务域一致的结构——Django ORM + PostgreSQL 存储、`workbench/sku/` 域包分层、
> 统一 `error_code` 契约、前端资源独立成 `static/workbench/sku-ledger.{js,css}`。
> 下面「数据在哪」「代码结构」两节是改造后的现状。
>
> **2026-11-25 下线产品资料库**：`products.html` 下半部分的「产品资料库」面板整块删除，
> `views.products` 精简为只取 SKU 快照（台账读不出来时页面显示提示，不再白屏）；
> `Product` / `ProductRevision` 两张表的数据清空（删前全库备份在
> `_backup-product-library-20261125-1735/`）。导航「产品资料」与 `/products` 路由保留。

## 怎么用

1. 双击桌面 **织贸助手（桌面版）** → 商品 → 产品资料。
2. 页面顶部就是 SKU 台账：
   - **导入商品清单**：一行一个 SKU，CSV 粘贴进对话框即可。已存在的 SKU 只更新有值的格子，
     不会动你填的成本；新 SKU 追加到表格末尾。对话框右上角可下载模板。
     （**不再爬官网**。等官网后台接口开放后，由后台直接推送，接口已经留好。）
   - **刷新汇率**：三个免费源交叉校验取中位数，默认跟随实时汇率。
   - **目的市场（美国 / 欧盟 / 英国 / 日本 / 澳大利亚 / 中国香港 / 中国内地）**：
     表格上方一排市场按钮，点哪个就按那个目的地核算——**汇率与关税同时切换**，
     售价列表头跟着变成「售价EUR」，毛利按该国关税重算。
   - **关税率…**：按「HS 编码 × 市场」维护进口税率，一次录好全表通用。
   - **导入成本 CSV**：从 Excel 复制粘贴，按 SKU 匹配，只覆盖有值的格子。
   - **导出 CSV**：带 BOM，Excel 直接打开不乱码；表头里的币种跟随当前市场。
3. 表格里直接改数字，自动保存，不用点提交。

### 汇率怎么算的

| 项 | 口径 |
|---|---|
| 数据源 | `open.er-api.com`、`frankfurter.app`、`fawazahmed0/cdn` 三源并行，逐币种取中位数 |
| 校验 | 任一币种偏离上一快照 >1.5% 标 divergent；超出合理区间（如美元 5~9）的源直接丢弃 |
| 存法 | 统一存「1 单位外币 = ? CNY」，计算永远按 1 单位，日元牌价乘 100 只是显示习惯 |
| 缓存 | `workbench_skufxsnapshot` 表，30 分钟 TTL；断网时回退上次值并标「缓存，未联网」 |
| 手填 | 按币种分开存（`fx_manual`），切币种不会互相覆盖；`POST /api/sku/settings {"settings":{"fx":7.05}}` 写当前币种 |

**切市场（或切币种）不会篡改你填过的售价。** 每个售价记着自己属于哪个币种；切到别的
币种后，原来那些数字会退成「待补」，单元格里用橙字提示「原 2.50 USD」，切回原币种即恢复。
这样不会出现「10 美元被当成 10 欧元」这种静默算错。

### 两条硬规矩（沿用独立版）

- **0 和空白不是一回事**。填 0 表示真的是 0（例如某 SKU 确实不收佣金）；留空表示还没填，
  会被标「待补」并且不出利润率——防止用缺失数据算出漂亮但假的毛利率。
- 灰字是 HS 编码建议值，仅提示不自动写入，报关前必须核实。

### 关税为什么不挂在 SKU 上，也不放订单里

同一个 SKU 发往不同国家，进口关税完全不同（美国有 301 附加税、欧盟对部分纺织品有反倾销）。
所以关税既不能是 SKU 的一个字段，也不该每单手填。它是**规则**，订单是**结果**：

| 层 | 挂在哪 | 内容 |
|---|---|---|
| 商品属性 | SKU | HS 编码（全球通用，不随国家变） |
| **关税规则** | `workbench_skudutyrate` | `市场 × HS 前缀 → 基础税率 + 附加税` |
| 适用结果 | 将来的订单行 | 用了哪条税率、算出多少关税（快照） |

把关税率放在订单上会有三个问题：同一个 SKU 每单手填一次必然出错；政策一变，
历史单翻不出来当时按几个点算的；**报价阶段还没有订单，但必须算出含税落地成本**。
所以规则表独立，订单将来只存快照。

当前实现：

- 页面「关税率…」按当前市场维护：填 `HS 前缀` + `基础%` + `附加%` + 备注。
- **前缀匹配取最长**：录一条 `5806` 就覆盖 `5806.32`、`5806.32.10`；再录一条 `5806.32`
  会精确覆盖它，不用把每个细分码都填一遍。
- 税率可以写 `12.5` 或 `12.5%`，超过 300% 会被拒（防手滑）。
- 匹配用的 HS 键：**你填了就用你填的，没填就用按子系列给的「建议值」**（灰字那个）。
  建议值只拿去查税率，不会写进数据库；到岸成本单元格的悬停提示里会标明「建议值」。
- **没配税率就不出毛利率**。市场默认值为空的（美国、欧盟、英国、日本、澳洲）在
  税率表为空时，整表退回「待补：关税率未设」，顶部有橙色提示条。
  宁可不出数，也不按 0 蒙一个——按 0 会让毛利系统性偏高。

### 关税的计征基数

按**到岸价（CIF）**算，不是按采购价：

```
关税 = (采购价 + 头程运费) × 税率
```

只用采购价会漏掉运费，关税被低估、毛利被高估。保险忽略不计。

### 中国内地市场

本币 CNY 汇率恒为 1、不参与三源抓取，关税为 0——内销不需要进口关税。
这样「同一 SKU 内销 / 出口」能放在同一张表里对比，切一下市场就行。

### SKU 只算商品成本，广告退货按月填

这张表回答的是「**一件货本身要花多少**」，不是「这个月到底赚了多少」。所以口径分两层：

| 层 | 算什么 | 数据从哪来 |
|---|---|---|
| SKU 层 | 到岸成本 = 采购价（可扣退税）+ 头程 + 关税；再单独扣佣金 → **商品毛利** | 你填的成本 + 税率表 + 实时汇率 |
| 期间层 | 广告花费、退货损失、店铺月费、其他 → **经营净利** = 商品毛利 × 月销 − 期间费用 | 按月填的实际发生额 |

为什么不把广告和退货摊进单件成本：它们逐单逐月都不一样（同一件货今天 ACOS 8%、
明天 40%），把均值乘进售价得到的是一个假设模型——既解释不了「这一单赚了多少」，
也没法用实际数校准。放进单件成本还会让「商品毛利率」变成一个既不是毛利也不是净利的中间数。

页面底部的「期间费用」区块按月登记，市场、月份各自独立：

- 广告花费按平台账单填，页面会用「广告 ÷ 本月销售额」算出**实际广告费率**（真 ACOS），
  不再是拍一个 25% 当假设。
- 退货损失填净损失（收入冲减后仍亏掉的那部分）。
- 店铺月费是固定月租，输入框的占位提示给的是渠道参考值，实际以账单为准。
- 「其他费用」可选；广告、退货、月费没填时净利标成 `≤`，因为未登记的费用只会让净利更少。
- 0 与空白仍然区分：填 0 = 这个月确实没花，空白 = 还没登记。

### 已移除的列

包装长/宽/高与重量也从表格和数据库里去掉了：没有数据源，且 `compute()` 从未引用过，
留着只会让人以为必须填。

ACOS 列同样移除了（迁移 `0025`）：它原本是「估一个广告费率」，现在由期间费用里的
实际广告花费反算，不需要在 SKU 上预设。

## 数据在哪

已经**全部进 PostgreSQL**，和产品资料、客户、物料用的是同一个库、同一套备份链路
（`profile-data-*/postgres`）。不再有业务 JSON 文件。

| 表 | 内容 | 能不能重建 |
|---|---|---|
| `workbench_skucatalogitem` | 商品清单（SKU / 名称 / 系列 / 子系列 / 规格 / 材质 / 在售 / 顺序） | 能，重导 CSV 即可 |
| `workbench_skucatalogimport` | 清单导入流水（最近 20 条，页面显示用） | 能 |
| `workbench_skucostentry` | **你填的商品成本字段**（HS编码 / 售价 / 采购价 / 头程 / 月销 / 佣金）← 这份是真正的业务数据 | 不能，只能靠备份 |
| `workbench_skudutyrate` | **关税税率**（市场 × HS 前缀 × 基础/附加税率）← 也是要备份的业务数据 | 不能，但短，可手工重录 |
| `workbench_skuperiodcost` | **期间费用**（市场 × 月份 × 广告花费 / 退货损失 / 店铺月费 / 其他），与 SKU 行分开放 | 不能，只能靠备份 |
| `workbench_skusetting` | 口径设置（结算币种 / 渠道 / 手填汇率 / 店铺月费参考值），单行 pk=1 | 能 |
| `workbench_skufxsnapshot` | 汇率快照缓存，30 分钟 TTL | 能，删了自动重建 |

旧的三份 JSON 保留在 `backend/data/sku/` 作**只读备份**，程序不再读写它们。
确认新版跑顺之后可以删掉。

## 代码结构（对齐其它业务域）

```
backend/workbench/sku/
  __init__.py   包说明
  fx.py         币种口径（USD/EUR/JPY/HKD/AUD/GBP/CNY）+ 三源抓取 + 折算
  market.py     市场口径：市场 = 目的国 → 币种 + 未配税率时的兜底值
  catalog.py    商品清单 CSV 解析（纯函数）
  service.py    渠道口径、关税匹配、成本计算、汇总、展示（纯函数，不碰 DB）
  store.py      唯一碰 ORM 的地方，写操作全在事务里
  api.py        HTTP 入口，error_code 契约
```

和 `materials/`（api + store + rules）、`customers/`（api + service）、
`requirements/`（api + service + schemas）是同一套分层：**api 只解析与序列化，
service 只算，store 只存**。

### 接口契约（与其它模块一致）

| 场景 | 返回 |
|---|---|
| 成功 | `{"ok": true, ...}` |
| 失败 | `{"ok": false, "error_code": "invalid_arguments"}`，HTTP 状态按码映射 |

`error_code` 是机器码，**不含中文**，前端 `static/workbench/sku-ledger.js` 里有一份
code→文案 的映射表。以后官网后台对接时按码分支，不要匹配文案。

现有码：`invalid_json` / `duplicate_json_key` / `invalid_arguments` / `empty_content` /
`no_sku_rows` / `unknown_currency` / `unknown_market` / `invalid_hs_prefix` /
`duplicate_hs_prefix` / `invalid_duty_rate` / `fx_unavailable` / `internal`。

## 改了哪些文件

| 文件 | 动作 |
|---|---|
| `backend/workbench/models.py` | 追加 6 个模型（SkuCatalogItem / CatalogImport / CostEntry / Setting / FxSnapshot / **DutyRate**） |
| `backend/workbench/sku/`（6 个 .py + `__init__`） | 新增，域包（`market.py` 是市场口径） |
| `backend/workbench/migrations/0021_sku_ledger.py` | 建表 |
| `backend/workbench/migrations/0022_sku_import_json.py` | 把旧 JSON 数据搬进库（幂等） |
| `backend/workbench/migrations/0023_sku_drop_dimensions.py` | 删关税/包装尺寸/重量五列 |
| `backend/workbench/migrations/0024_sku_duty_rates.py` | 建关税税率表 + 市场字段（按币种回填市场） |
| `backend/workbench/migrations/0025_sku_period_cost.py` | 删 SKU 的 ACOS 列 + 建期间费用表（市场 × 月份） |
| `backend/workbench/static/workbench/sku-ledger.css` / `.js` | 新增，前端资源从模板里抽出来 |
| `backend/workbench/urls.py` | 10 条路由，改成 `from .sku import api as sku_api` |
| `backend/workbench/views.py` | `sku_ctx = sku_store.snapshot()`，异常降级；`products` 视图已精简掉产品资料库查询 |
| `backend/workbench/templates/workbench/products.html` | 去掉内联 style/script，改用独立资源；「产品资料库」面板已整块删除 |
| `backend/workbench/sku_ledger.py` / `sku_api.py` | **已删除**（备份在 `_patch-backup-20261124-1830/json-era/`） |
| `deployment.json`（两份） | 重算哈希：204 个文件，树摘要 `12ca7883…` |

## 数据库迁移怎么跑

**正常情况不用管**：`installed-bootstrap.mjs` 启动时会先跑
`manage.py migrate --noinput`，再起 Django。所以升级后第一次启动就自动建表 + 导数据。

想手动确认：

```bash
cd C:\Users\<用户名>\Apps\TradeLoom\program\app\resources\tradeloom\backend
set TRADELOOM_DB_USER=tradeloom
set TRADELOOM_DB_PORT=56117
set TRADELOOM_DB_PASSWORD=<profile-data-*\postgres\password 的内容>
..\runtime\primary-runtime\dependencies\python\python.exe manage.py showmigrations workbench
```

0022 是幂等的：目标表已有对应 SKU 就跳过，重复执行不会覆盖你后来填的成本。

## 为什么必须重算 deployment.json

应用启动时 `installed-bootstrap.mjs` 会：
1. 逐个校验 backend 每个文件的 bytes + SHA256；
2. 再校验整棵树的摘要（`digestInventory`）。

改任何后端文件都必须同步更新清单，否则应用拒绝启动，报
「安装业务文件 hash 不匹配」。

**以后改了 backend 任何东西，都跑一次：**

```bash
cd C:\Users\<用户名>\Apps\TradeLoom
node update-manifest.mjs      # 重算并写入
node verify-manifest.mjs      # 模拟启动校验，确认能起来
```

`update-manifest.mjs` 会排除 `__pycache__`、`*.pyc`、`data/sku/`、`data/runtime/`，
不会把运行时数据算进哈希。

## 出问题怎么回滚

分两层，先想清楚要回滚什么：

**只回滚代码，保留数据库**（推荐）

`_patch-backup-20261124-1830/json-era/` 里是改造前的完整一套：

| 备份文件 | 还原到 |
|---|---|
| `sku_ledger.py`、`sku_api.py` | `backend/workbench/` |
| `urls.py`、`views.py`、`products.html` | `backend/workbench/` 对应位置 |

然后删掉 `backend/workbench/sku/` 整个包和 0021/0022 两个 migration，
再 `node update-manifest.mjs`。

但注意：删了 migration 文件后 `django_migrations` 里还有记录，库表也还在。
干净的做法是逆向迁移：

```bash
python manage.py migrate workbench 0020
```

**连数据一起回到 JSON 时代**

```bash
python manage.py migrate workbench 0020   # 会删掉 5 张 SKU 表
```

再用 `json-era/` 里的三份 JSON 覆盖回 `backend/data/sku/`。
（成本表会被删，所以**先确认 PG 里的成本数据已经导出或确实不需要**。）

## 商品清单从哪来

爬虫已经拆掉，清单只有两个写入入口：

| 入口 | 用法 |
|---|---|
| `POST /api/sku/catalog/import` | 页面「导入商品清单」按钮，body `{"csv": "..."}` |
| `POST /api/sku/catalog/push` | 留给官网后台直连，body `{"items": [{sku, name, series, sub_category, size, material, active}]}` |

两个入口都走 `store.import_catalog()`，字段口径完全一致。官网后台接口开放后，
只需把对方返回的商品映射成 `items` 推过来，台账这边不用改结构。

## 关税率从哪来

人工维护，没有公开的免费 API 能给出「中国产丝带出口到某国的实际税负」。

| 入口 | 用法 |
|---|---|
| 页面「关税率…」 | 按当前市场逐行填 HS 前缀 + 基础% + 附加%，整表保存 |
| `GET /api/sku/duty` | 读当前市场的税率 |
| `POST /api/sku/duty` | body `{"market": "US", "rows": [{hs_prefix, base_rate, extra_rate, note}]}`，**整表覆盖** |

税率要查：目的国海关税则（HS 6 位）+ 该国对中国商品的附加措施（美国 301 清单、
欧盟反倾销目录）。`note` 里建议写清依据和查询日期，政策变了才知道哪条要改。

## 已知边界

- 官网是 B2B 询盘站，**没有开放 API**，所以现在不做直连，靠 CSV 导入。
- 售价必须自己填，官网不公开价格。
- 商品改名/改系列靠重新导入同一批 SKU（按 SKU 匹配，不会重复建行）。
- 关税率按「市场 × HS 前缀」维护，**同一市场内不能按 SKU 单独设税率**（HS 相同就是同一税率）。
- **税率表初始为空**：美国/欧盟/英国/日本/澳洲打开就是「待补」，必须先录税率才有毛利率。
  中国香港与中国内地默认 0%，可直接算。
- 包装尺寸与重量已从台账移除（不参与核算）。
- 月销没有数据源，只能人工给（它只影响「月商品毛利」与期间费用的月度对照，不影响单件成本）。
- 期间费用按月、按市场登记，一个月一个市场一条；没登记的月份净利显示 `≤` 或空缺。
- 期间费用里的销售额是「售价 × 预估月销」推出来的，不是平台真实成交额；要真实数字得等订单模块。
  所以「实际广告费率」分母是推算值，偏差取决于月销估得准不准。
- 成本 CSV 的月销表头是「预估月销」，只写「月销」不会被识别。
- 一个 SKU 只有一个售价格子，所以只能记「当前所选市场」的一口价。要同时看美国站
  美元价和欧洲站欧元价，得切市场分别看（切回去旧值还在，不会丢）。
- 关税与毛利是**按当时税率算出来的结果**，不随税率表改动回写；改了税率，切一下市场
  或刷新页面即可重算。将来的订单需要「下单时税率快照」，得等订单模块接入后再做。
- 成本表随 PG 一起备份，但应用本身没有"导出全库"的按钮；真要长期归档，用页面上的
  「导出 CSV」把成本导出一份放外面更稳。

## 旧任务体系下线（2026-11-25）

「新建任务 → 上传商品表 CSV/图片 → 产品资料库确认」这条老链路整体拆掉了，
连同它派生出来的 Agent 能力页。页面里现在只剩 SKU 台账这一条主线。

**删掉的页面与路由**

| 原路径 | 原用途 | 处置 |
|---|---|---|
| `/`（任务列表）、`/tasks/new`、`/tasks/<id>` | 任务列表、CSV 导入、产品确认 | 删除；`/` 改为首页总览，`/home` 保留为别名（宿主用 `/business/home`） |
| `/agents` | Agent 能力页（按任务跑产品资料 Agent） | 删除 |
| `/api/tasks`、`/api/tasks/demo`、`/api/tasks/<id>`、`/confirm`、`/export.csv`、`/runs`、`/agents/<cap>` | 任务 CRUD、演示任务、确认、导出、Agent 调度 | 全部删除 |
| `/api/product-library`、`/api/products/<id>`、`/revisions`、`/fact-restoration/*` | 产品资料库查询、改字段、版本、事实回填 | 全部删除 |

**删掉的代码**

- 模板：`task_list.html`、`new_task.html`、`task_detail.html`、`agents.html`
- 视图：`task_list` / `new_task` / `task_detail` / `agents`（`home` 重写为台账概览）
- 服务层：`services.py` 里的 `WorkbenchService` 整个类（建任务、解析 CSV、确认、
  导出、Agent 派发）只剩 `FIELD_LABELS` 给 `intake` 与 `workflows` 共用
- 包：`workbench/products/`（query / versions / restoration）、`product_fact_restore_api.py`、
  `intake/product_application.py`、`management/commands/backfill_product_revisions.py`
- 前端：`app.js` 里新建任务 / 任务详情 / Agent 三个块（1120 → 859 行）、
  `intake-product-application.js`（交付物页的「人工确认入库」面板，挂载点已一并去掉）
- 样例：`data/samples/`（演示任务用的 CSV 与两张 SVG 图）

**结果**：清单 205 → 190 个文件，树摘要 `b8a4610d` → `ca053d31`，verify 20/20。
`Product` / `ProductRevision` / `Task` 模型与表**保留**——工作流的 `WorkflowTask.batch`
还挂着 `Task` 外键，`runs` 页与 `intake` 的候选序列化也还在读它们，只是不再有入口写入。

## 不同商品不同关税：HS 与税率的两层结构（2026-11-25）

用户提出「不同商品种类编码不同，所以每个 SKU 要配不同关税」。结论：**税率不挂在
SKU 上，挂在 HS 编码上**，SKU 只负责回答「我是哪个编码」。原因很实在——同一个
编码发往同一国家只能有一档税率，挂到 SKU 上就是 144 份可以互相矛盾的副本；改一次
政策要改 144 行，还会把同一编码算出两种到岸成本。

于是补的是**两层之间的连接件**，不是新表：

| 层 | 位置 | 现状 |
|---|---|---|
| 商品属性 | `SkuCostEntry.hs_code` | 表格 HS 列逐行可填（原本就有），空着时按子系列取 `HS_SUGGEST` 建议值去查税 |
| 税率规则 | `SkuDutyRate`（HS 前缀 × 市场） | 原有表不变，前缀匹配取最长 |
| 连接件 | `service.duty_groups()` + 弹窗分组 | **本次新增**：把本市场实际用到的编码列出来，带 SKU 数、子系列、配没配 |

**改了什么**

- `sku/service.py`：新增 `duty_groups()`，按「实际拿去查税的 HS」分组，区分
  `own_count`（人工填的）与 `suggest_count`（按子系列推的，只用于查税、不写库），
  并给出 `configured / rate_text / source`。排序：未配在前，再按 SKU 数降序。
- `sku/store.py`：`snapshot()` 增加 `duty_groups` / `duty_missing` / `duty_missing_text`；
  **`duty_ready` 语义修正**——以前「税率表里有任意一行」就算配了，配了 5806 之后
  6307 那些 SKU 一直待补、横幅却不再提示；现在要求本市场用到的每个编码都能查到税率。
  新增 `apply_hs_bulk()`：按子系列（匹配不到退到系列）批量写 `hs_code`，默认
  `only_empty=True` 只补空白，不覆盖人工改过的行。
- `sku/api.py`：`/api/sku/duty` 的读写路径都回传 `groups` 与 `duty_missing_text`
  （GET 与「POST 不带 rows」共用 `_duty_payload`）；新增 `POST /api/sku/hs-bulk`
  （`{"items":[{"sub","series","hs_code"}], "only_empty":true}`，错误码 `invalid_hs_code`）。
- `products.html`：关税弹窗顶部加「本市场在用 N 个 HS 编码」清单（未配的橙色左边条），
  未配的编码自动铺成待填行；工具栏新增「按系列设 HS…」弹窗（子系列 / SKU 数 / 当前 HS / 设为）。
- `sku-ledger.js`：`renderDutyGroups()`；打开弹窗时按 `groups` 补行；**两个税率都空的行
  不再提交**（以前空值会被写进库变成 0%，等于把「没查过」记成「零关税」）；
  `hsGroupList()` 直接读表格 DOM 聚合（页面是服务端渲染的，首次打开没有接口往返，
  草稿值也该以输入框为准）。
- `sku-ledger.css`：`.sku-duty-groups` / `.sku-duty-group.is-missing` / `tr.is-missing` / `.sku-hs-now`。

**验证**：纯函数分组（2 编码 / 4 SKU，未配排前、税率 43.50% 命中）；真实快照
（美国市场 144 个 SKU 全落 `5806.32` 建议值、`duty_ready=False`、缺项文案
「5806.32（144 个 SKU）」）；`apply_hs_bulk` 事务内跑 90 个 Velvet Ribbon 后回滚
（0 → 90 行有编码，库未变）；非法编码 `5806_32` 返回 `invalid_hs_code`；
`/api/sku/duty` 返回 1 个分组；`/products` 200 且含新元素。清单 190 个文件、改 7 个，
树摘要 `ca053d31` → `f54d987c`，verify 20/20。

## HS 编码一键查税率（2026-11-25）

用户问「每个编码的关税是确定的吗，能不能填一个 HS 就自动从网上取」。答案是**有条件确定**：
基础税率（最惠国）由「HS × 目的国 × 生效期」唯一决定，但最终税负还要叠附加措施
（美国 301、欧盟反倾销），优惠税率还要凭原产地证。所以做的是「查基础税率 + 明确标出
还差什么」，而不是「查一个数就当最终税负」。

**新增**

| 文件 | 作用 |
|---|---|
| `workbench/sku/duty_lookup.py` | 三个适配器 + 缓存；只走官方接口，不抓第三方网页 |
| `POST/GET /api/sku/duty/lookup` | `{hs, market}` → `{supported, source, source_url, fetched_at, candidates[], warnings[]}` |
| `products.html` | 关税弹窗每行 HS 旁加「查」；表格下加结果面板（多候选时点选用） |
| `sku-ledger.js` | `lookupDuty()` / `renderPick()` / `fillDutyFromCandidate()` |

**支持范围**

| 市场 | 数据源 | 说明 |
|---|---|---|
| 美国 | USITC HTS `reststop/search` | 取 Column 1 General；10 位统计号无税率时自动上退到 8/6 位 |
| 英国 | UK Trade Tariff `api/v2/commodities` | 取 Third country duty（ERGA OMNES）；6 位码先走 heading 找本国税则号 |
| 欧盟 | TARIC `measures.jsp` → `measures_details.jsp`（两步、带会话 Sid） | 取 Third country duty 作基础；**反倾销/反补贴单独成候选，点一下填进「附加%」** |
| 日本/澳洲/香港/内地 | —— | 没有稳定公开接口，返回 `supported=false` + 官网链接 |

**三条硬规矩**

1. 查回来的候选带 `slot`：`base` 填「基础%」，`extra`（反倾销/反补贴）填「附加%」，
   「优惠%」**永不代填**。美国 301 不在 HTS 基础列里，仍需人工核 Chapter 99。
2. 早期版本的 `extra_rate` 恒为 `null`：301、反倾销不在基础列里，留空比填 0 诚实（和「两个税率都空
   不提交」是同一条原则）。
3. `parse_percent` 遇到复合税（`1.4¢/kg + 4.5%`）只取从价部分并标 `specific=true`，
   前端显示「含从量税」角标，不假装这就是全部。
4. 查不到就 `duty_not_found`（404），不猜一个近似编码；缓存 10 分钟，断网时返回
   `duty_lookup_failed`（502），前端提示「去官网手工查」。

**验证**：`5806.32`→美国 2 档（5806.32.10 Ribbons 6%、5806.32.20.00 6.2%）、英国 2 档
（5806321000/9000 各 6%）；`5806321000`→美国自动退到 5806.32.10；`6307.90`→12 档；
`5806`→12 档；`EU`→supported=false；`abc`→400。桩 DOM 跑通「开弹窗→点查→选候选→
回填基础 6、附加留空、备注写来源」12 项断言。清单 190 → 191 个文件，树摘要
`f54d987c` → `26ac8337`，verify 20/20。

## 欧盟接入 + 关税率表加「优惠%」（2026-11-25 晚）

**欧盟怎么取数**：TARIC 没有 JSON，但页面是「结果页 → 措施明细 iframe」两步：
1. `measures.jsp?SimDate=...&Area=CN&Taric=<编码>` 返回骨架，里面藏着若干
   `measures_details.jsp?...&Sid=<一次性会话令牌>&FrameId=taric_<10位>_<毫秒>`；
2. 带同一 cookie 罐请求第二个地址，才拿到「措施名 + 税率 + 法规号」的表格。
实现用 `http.cookiejar` + `HTTPCookieProcessor`，会话令牌原样拼回（只把 `&amp;` 还原）。
两个子目并行取（`EU_MAX_FRAMES=2`），慢的那个决定总时长，实测 8–18 秒；
结果缓存 6 小时（`CACHE_TTL_BY_MARKET`），第二次点秒回。

**附加税从哪来**：欧盟的措施明细里本来就有 `Definitive anti-dumping duty`（还有
`Countervailing duty`），所以要做的不是「让用户去查附加」，而是**把它当成第二个候选**：

| 措施名 | 落到哪一栏 |
|---|---|
| Third country duty | 基础% |
| Definitive / Provisional anti-dumping duty、Countervailing duty、Additional duty | 附加% |
| Low-value consignment duty（3 EUR/票）、Union handling fee（2 EUR/票） | 折不成百分比，写进警告 |
| Suspension / quota / restriction / import control | 跳过（条件性或非关税） |

候选结构因此多了 `slot: "base" | "extra"`，前端据此决定回填哪一格；
「附加」候选在面板里带红色角标，避免和「含从量税」混淆。
美国 301 仍然拿不到**精确映射**——它在 Chapter 99，不按商品码索引，仍由人工核
（下一节把「现行条款 + 费率」做成了可点选的候选，但清单归属还是要人确认）。

**优惠税率**（用户要求「额外加一个，由自己填入」）：
- `SkuDutyRate.preferred_rate`（`null=True`，迁移 0026）——「没有优惠」与「优惠 0%」
  必须能分开，所以空 ≠ 0。
- 弹窗表格从 4 列变 5 列：`HS / 基础% / 附加% / 优惠% / 备注`。
- **只登记与展示，不参与计算**：RCEP、ChAFTA 都要原产地证，按没办的证算毛利
  会得到一个漂亮但兑不出来的数。分组清单里显示成「已配 7.50% · 优惠 0.00%」。
- 保存时三个税率全空才跳过该行（否则只填优惠的那行会被丢掉）。
- 要不要按优惠税率计征，等有了「本批有原产地证」这个开关再说。

**验证**：欧盟 `5806.32` → 7.50%（两条子目）、`8712 00 30` → 基础 14% + 反倾销 48.5%、
`69111000` → 12%（该编码无 ADD）；缓存第二次 0.00s；优惠税率写入/读回/分组展示
（事务内跑完回滚，库未变）；页面含「优惠%」列头；桩 DOM 断言：4 个税率/备注输入、
点基础候选只填基础、点附加候选只填附加、保存体带 `preferred_rate`。
清单 191 → 192 个文件，树摘要 `f930f4a7` → `ba6a14d2`，verify 20/20。

## 美国 / 英国的附加税也一起查（2026-11-25 深夜）

上一节结束时，只有欧盟能把反倾销填进「附加%」，美国和英国仍然只给基础税率。
这次把三个市场拉齐：**点一次「查」，基础候选和附加候选一起回来**，分两组显示，
点基础那条填「基础%」，点附加那条填「附加%」。

**三个市场分别怎么拿附加税**

| 市场 | 附加数据在哪 | 能不能按编码精确取到 | 怎么落到「附加%」 |
|---|---|---|---|
| 欧盟 | TARIC 措施明细里的 `anti-dumping` / `countervailing` / `additional duty` | 能 | 措施名匹配即入 extra 候选 |
| 英国 | 同一份 measures 里的 measure type：`Definitive anti-dumping duty`、`Countervailing duty`、`Additional duties`、`Safeguard` | 能 | 只认地理区域为 `China` 或 `ERGA OMNES` 的措施；同一类型多档（按出口商分档）取最高，note 写「3 档最高 48.5% · 另 4 档按出口商另定」 |
| 美国 | Chapter 99：`9903.88.*`（301 清单）与 `9903.01.*`（对华加征） | **不能** | 只把「现行条款 + 费率」列成候选，按族（301 / 对华加征）与费率合并；note 写全部条款号 + 「需确认本商品在该清单内」，由人点选 |

美国的「不能」是硬的：HTS 的 general 列只写 `The duty provided in the applicable
subheading + 25%`，而「哪些 8 位码在 9903.88.03 里」写在 U.S. note 20(f) 的正文里，
不是结构化字段。硬匹配等于替用户猜清单，猜错就是几千美金。所以只给他一份实时的
条款清单，选哪条由他对着 USTR 清单/报关行定。

**取数方式**（都是官方站，没走第三方）

| 动作 | 地址 | 说明 |
|---|---|---|
| 美国基础 | `hts.usitc.gov/reststop/search?keyword=<dotted>` | 10 位无税率时逐级退到 8/6 位 |
| 美国附加 | `hts.usitc.gov/reststop/exportList?from=9903.88.01&to=9903.88.99&format=JSON` | 同一接口换 `9903.01`；解析 general 里的 `+ 25%` / `plus 25%`，description 不含 China 的丢掉；进程内缓存 12 小时 |
| 英国 | `trade-tariff.service.gov.uk/api/v2/commodities/<10位>` | 一份 JSON 里就带全部 measures + 地理区域 + duty_expression，不用二次请求 |

英国那次还顺带修了一个坑：`8712 00 30`（8 位父级码）在 heading 里列着，但
`/commodities/8712003000` 返回 404——真正可报关的是 `8712003010/020/090`。
现在 10 位查不到会自动按前 8 位展开到子目，并提示「已展开到 8712003010 等 3 个子目」。

**前端跟着改了三处**

1. 结果面板分两组：`基础税率` / `附加税`，组标题副文案直接说「点一条填入『附加%』」。
2. 只有一档基础时自动填掉基础，面板留着让人挑附加；基础已有值时**不覆盖**，
   toast 说「基础已有值，未覆盖」。
3. 备注按来源累加：先写 `来源 编码 · 描述 · 时间 抓取`，再点附加时追加「附加 9903.88.01 等 4 条」，
   以后对账能看出附加是从哪条来的。

**实测**（2026-11-25，全部实时拉取）

| 编码 | 市场 | 基础 | 附加 |
|---|---|---|---|
| `5806.32` | US | 6%（5806.32.10）/ 6.2%（5806.32.20.00） | 301 +25%（4 条）、+15%、+10%、+7.5%；对华加征 +34%、+10%（2 条） |
| `5806321000` | GB | 6% | 无（该编码无贸易救济措施），VAT 20% 只写进 note |
| `8712 00 30` | GB | 14% | 反倾销 48.5%（3 档最高 48.5%，另 4 档按出口商另定） |
| `5806.32` | EU | 7.50%（两条子目） | 无 ADD，另有低值包裹/处理费写进警告 |

美国 `8712.00.30` 返回 0 行——那是美国税则里没有这个号，不是接口坏。

**一句话总结取数原理**：优先走官方站的 JSON 接口（USITC、UK Trade Tariff）；
官方只给 HTML 的就解析 HTML（EU TARIC，两步 + cookie 会话）；连稳定 HTML 都没有的
（日本/澳洲/香港）就直接说「查不了」，给官网链接，绝不猜数。

## 主数据边界、导出跟随筛选、选品建议（含两项已下线）（2026-11-25 深夜）

### 1. SKU 主数据只有两个入口（边界，不是待办）

产品清单只从 **CSV 导入** 或 **官网后台推送** 进来（`import_catalog`），助手界面里
**没有**「新增 SKU / 删除 SKU / 改商品名称」的入口——这是刻意的：
两个入口各改一份，最后没人说得清哪份是真的。要加品、要下架，回主数据改完再导。
界面能改的只有成本列（售价/采购价/头程/月销/佣金/HS），因为那些不在主数据里。
「停用」靠清单里的「在售=否」，行会灰显但不删——留着才解释得了历史成本。

### 2. 月度记账汇率（已下线）

一开始做过 `SkuFxMonth`（市场 × 月份 → 汇率，迁移 0027），理由是「10 月的账不该
拿 11 月的牌价重算」。上线后发现这个前提本身不成立：**一个月里往往有好几笔订单，
每笔成交汇率都不同**，锁一档月汇率等于把一个平均值写进成本，跟真实成交价对不上；
逐笔汇率归订单，在别的模块按单登记。

所以整块撤掉：删表、删掉建表与删表这两步迁移（`0027`/`0028` 不留痕，
本地 `django_migrations` 里对应两条记录一并清掉），`fx_meta` 不再有 `month_locked / month_source /
month_manual / month_captured_at / today_rate / drift`，页面顶部的月份条与
「改本月汇率…」弹窗一并删除。汇率回到「当前牌价」一档，工具栏里仍显示
`1 AUD = … CNY · 来源`，来源与"缓存未联网"的状态照旧。

**保留的是核算月份**：它还在期间费用区，只用来决定期间费用归属哪个月，
不再影响汇率，也不再进导出文件名。

### 3. 导出跟随筛选

`export.csv` 接受 `q / series / state / month`，后端 `_filter_rows` 与前端
`applyFilter` 同一口径（关键字比 SKU+名称、系列比「子系列优先」的显示值、
状态三档）。文件名固定 `sku-cost-ledger.csv`——汇率不按月快照后，导出内容与
月份无关，再缀一个 `-2026-11` 会让人以为拿到的是那个月的存档。
前端点击时把当前筛选拼进查询串——之前筛了「仅亏损」却导出 144 行，还得回
Excel 再筛一遍。

### 4. 多选批量改（已下线）

做过一版：表头全选 + 行复选框 + 工具条「已选 N 行 → 改 [字段] 为 [值]」，接口
`POST /api/sku/rows/bulk`，字段白名单六列、不支持批量置空。实际用下来「整列改成
同一个值」的场景很少（通常是个别 SKU 改价），却要在每张表上带一列复选框、还要
维护「全选只作用于筛选结果」这类边界。

撤掉：行复选框、全选框、工具条、接口、CSS 全部删除，表格回到 14 列。
需要批量改成本时仍可走「导入成本 CSV」（按 SKU 覆盖，未提供的格子不动）；
批量设 HS 用工具栏的「按系列设 HS…」。

### 5. 选品建议（页面最下面，可折叠）

`GET /api/sku/advice?month=` → `store.advice_inputs()` 把同一批 SKU 放到每个市场
各算一遍（汇率用各市场当前牌价），`service.advice()` 只输出三类可执行结论：

| 类型 | 触发条件 | 文案示例 |
|---|---|---|
| 换市场 | 目标市场每件毛利更高，且月毛利差 ≥ 30 元 | 「同样的成本，在美国每件毛利 188.64 元，比澳大利亚多 8.40 元；按月销 100 件，每月多 840 元。」 |
| 补税率 | 当前市场算不出、别的市场能算 | 「美国还缺这个 HS 的税率，算不出；在英国每件毛利 6.2 元。」 |
| 亏损 / 薄利 | 当前市场每件亏，或毛利率 < 15% | 「澳大利亚每件亏 2.89 元（月销 80 件，每月亏 231 元）；保本价 9.77，现价 9。」 |

三条硬约束：
1. **只比能算的市场**——没配税率的市场不进比较，把「未配」当 0 会得出假毛利；
2. **默认零关税的市场（HK）排到最后并标注**，不当「最佳去处」，否则等于劝人踩坑；
3. **排除中国内地**：本地市场不涉及出口关税与跨境头程，放进来会以 0 关税霸榜。

售价口径：台账里按当前结算币种录入，跨市场比较时按「同一件货卖等值价格」折算
（当前币种价 × 当前市场汇率 ÷ 目标市场汇率）。这条假设只在代码注释与本文档里说明，
界面上不再挂脚注——标题旁一个徽标已经够回答「有没有东西看」。

**不给「建议下架」**：库存与供应链不在这份数据里，这句话同样只留在实现说明里，
不写进页面。

**折叠**：默认收起，标题行右侧留一个摘要徽标（`3 条建议` / `暂无建议` / `待补数据`）——
有建议时报条数优先，徽标答的是「值不值得展开」，数据完整与否留给展开后的提示行。
点标题任意位置展开，状态存 localStorage，展开过的人下次打开仍是展开的。
收起不影响计算：`loadAdvice()` 照常异步跑（防抖 1.6 秒），展开即见结果；
标题箭头方向由 CSS 的 `[aria-expanded="false"] .sku-caret` 旋转控制，与表格折叠一套逻辑。

### 6. 收尾：文案、死调用、迁移痕迹（2026-11-26 凌晨）

清掉三处「只在解释、不做事」的东西，并修掉一条撤功能时漏改的调用：

| 项 | 处理 |
|---|---|
| 建议区三段说明文字（模板注释、标题下的「同一批货放到哪个市场更划算」、页脚「只比…售价按等值价格折算…不给下架结论」） | 全删，含 `.sku-advice-foot`、`.sku-advice-toggle small` 两条 CSS。收起态只剩「选品建议 + 徽标」 |
| `POST /api/sku/fx`（刷新汇率） | 撤月度汇率时漏改：它还在调已删除的 `store.load_month_fx / unlock_month_fx`，一点「刷新汇率」就 500。已删这段，直接返回实时快照 |
| `0027_sku_fx_month` + `0028_drop_sku_fx_month` | 一建一删成对的两个迁移一并收回（文件 + `django_migrations` 两条记录），合并到主线时不留这段弯路 |
| `advice` 返回里的 `counts / blank / gross_month* / percent_text` | 前端从未读过，删掉，接口只留页面真正用的字段 |

### 验证

- 迁移记录最高 `0026`，`workbench_skufxmonth` 为 NULL，`MigrationExecutor.migration_plan` 为空；
- `manage.py check` 无问题；`service.advice(store.advice_inputs('2026-11'))` 正常返回
  （当前 0 个可算市场 →「这轮比了 0 个市场、144 个 SKU」）；
- `GET /api/sku?month=2026-11` → 200、144 行，`fx_meta` 只剩 `month` 一个月份键；
- `POST /api/sku/rows/bulk`、`POST /api/sku/fx/month` → 均在路由层 404；
- `GET /api/sku/fx` 返回的 fx 里已无 `month` 字段；`GET /api/sku/advice` 的 market 无 `fx_locked`；
- 页面：`sku-advice-toggle / -badge / -body` 存在且 `#sku-advice-body hidden`（默认收起），
  `sku-monthbar / -month-fx / -fx-lock / -bulk / -row-check / -check-all / -fxdlg` 全部消失，
  「记账汇率」「改本月汇率」「同一批货放到哪个市场更划算」字样不再出现；
- 表格 14 列表头对 14 列单元格，JS `node --check` 通过；`byId()` 引用的 id 在模板里全部存在。

清单文件数随迁移收回 194 → 192。
