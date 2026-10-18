# TradeLoom · 贸织

**一家工贸一体外贸企业的 AI 数字员工。**
华为 ICT 大赛 · 第十一届 · 创新赛 · 赛题 2 参赛项目

> 选品靠嗅觉、客户靠记忆、报价靠胆子、生产靠吼、财务靠外包。
> 我们要做的不是一个更会聊天的客服机器人，而是把这五段断掉的链路接成一条能自己往前跑的传送带 ——
> 让一家二十人的工贸一体企业，拥有一个不下班的「业务 + 跟单 + 成本」数字员工。

**当前状态：工作台骨架 v0.1 可在本机运行；设计文档 v0.2 待评审。**
（工作台范围：[docs/specs/2026-10-18-workbench-shell.md](docs/specs/2026-10-18-workbench-shell.md) · 架构：[docs/architecture.md](docs/architecture.md) · 设计：[docs/specs/2026-10-17-tradeloom-design.md](docs/specs/2026-10-17-tradeloom-design.md) · 赛题：[docs/00-赛题与目标.md](docs/00-赛题与目标.md)）

---

## 当前可运行工作台

本轮实现的是一个本地工作台骨架：任务和产品写入 SQLite，前端真实调用 FastAPI；演示任务可查看丝带/蝴蝶结产品卡、补齐缺项、人工确认，再导出 UTF-8 CSV。产品图片只按“文件名去扩展名后与货号完全相等”匹配，`image_filename` 是从该匹配派生的只读字段，不进行视觉识别，也不推断材质或价格。

多 Agent 接口已登记“产品资料整理”“询报价”“目录备样”三项能力，只有产品资料整理有本地演示执行器。询报价和目录备样明确未接入，当前没有 AgentArts 凭证、工作流导出或联调结果。

Agent 能力页可以选择真实任务运行产品资料检查。每次 dispatch 都会把 `run_id`、任务、能力、状态、开始/结束时间、结果或错误写入 SQLite；刷新页面后仍可查看运行历史。未接入能力返回 409 并记录为非成功状态，不展示 token 或费用。

### Windows PowerShell 从零安装

运行要求：

- Python 3.11 或更高版本（后端使用 `StrEnum`）。
- Node.js `^20.19.0 || >=22.12.0`（当前安装的 Vite 8.3.4 在自身 `package.json` 中声明的引擎范围）。

工作台只需安装 `backend/requirements.txt` 与前端 npm 依赖。无需安装根目录的 Pillow、ReportLab、pikepdf、PyMuPDF、Ghostscript 或中文字体；这些属于可选的旧印刷/PDF 研究工具链。

在 `tradeloom` 目录打开 PowerShell：

```powershell
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

cd frontend
npm install
cd ..
```

仅执行浏览器验收时，还需安装 Playwright 浏览器：

```powershell
cd frontend
npx playwright install chromium
cd ..
```

### 两窗口启动

窗口一，在 `tradeloom` 目录启动后端：

```powershell
backend\.venv\Scripts\python.exe -m uvicorn app.asgi:app --app-dir backend --host localhost --port 8000
```

窗口二，启动前端：

```powershell
cd frontend
npm run dev
```

默认地址：

- 工作台：<http://localhost:5173>
- 后端 API：<http://localhost:8000>
- API 文档：<http://localhost:8000/docs>

### 演示步骤

1. 打开工作台，进入“新建任务”。
2. 点击“加载演示任务”。演示数据故意让 `DEMO-002` 缺少材质。
3. 在产品卡上点击“编辑 DEMO-002”，填写材质并保存。
4. 待确认项清零后点击“确认全部资料”。
5. 点击“导出 CSV”，得到固定七列的 UTF-8 产品清单。
6. 刷新页面，任务应仍处于“已确认”，并继续允许导出。

上传入口接受 `data/samples/products.csv` 这种七列表头，并可同时上传产品图片。未提供精确匹配的图片时，产品保持“图片”缺项。

Agent 能力页的运行记录保存在同一个 `data/runtime/workbench.db` 中，可随任务查询并在后端重启后继续读取。所选任务 ID 会写入地址栏的 `#agents/<task_id>`，刷新后校验并恢复同一任务，不使用 localStorage 保存业务数据。

### 测试

```powershell
backend\.venv\Scripts\python.exe -m pytest backend\tests -q
cd frontend
npm run build
```

前后端都已启动时，在 `frontend` 目录运行真实浏览器 smoke：

```powershell
npm run test:e2e
```

脚本会生成 `data/runtime/e2e-export.csv` 和 `data/runtime/workbench-preview.png`，二者均被 Git 忽略。

### 当前限制

- 只支持 CSV 商品表，不支持 XLSX。
- 不提供真实报价、视觉识别、PDF 印刷、目录成品或 AgentArts 联调。
- 没有账户、权限、复杂任务队列、微服务或通用 Agent 平台。
- 单机 SQLite 是当前持久化方式；运行数据位于 `data/runtime/`。

## 〇、赛事坐标

| 项 | 内容 |
|---|---|
| 赛题 | 赛题二 · 基于华为云 **AgentArts** 智能体开发平台的 Agent 设计和应用 |
| 硬要求 | 在 AgentArts 上完成**构建 / 编排 / 部署**；用**可视化 Demo 页面**展示核心功能与交互；入围后发作品分享帖 |
| 报名 | 2026-08-31 → **2026-11-30** |
| 赛程 | 初赛 2026-12（材料） → 中国总决赛 2027-03（演示答辩） → 全球总决赛 2027-05（深圳） |
| 组队 | 3 名学生 + 1 名指导教师，须同校；一人只能进一支队 |

> 以下关于“仓库不是一个后端服务、产品长在 AgentArts 画布上”的表述，保留为 v0.1 阶段的平台侧设计定位。本轮新增的工作台及其 FastAPI/SQLite 后端以本文“当前可运行工作台”章节为准；旧定位不作为当前实现范围。
>
> 场景「不限」，**平台是限定的**。这决定了本仓库的形态：**不是一个后端服务，而是平台侧的节点函数、提示词、知识库语料与评测集**。真正的产品长在 AgentArts 的画布上。

---

## 一、为什么是这件事

真实场景，不是设想。

广交会前十五天，老板一个人在干这些事：样品要拍、图片要分类、图片要处理成印刷厂能用的格式、要按画册版式排好、报价单要重算一遍。**十五号交设计稿，十九号打包。** 这件事和「客户在 WhatsApp 上问价」「车间在问这个单先做哪道工序」同时发生，而公司里没有一个地方同时装着这三件事。

老板自己的总结是五个问题：

| 环节 | 老板的原话 |
|---|---|
| 选品 | 「怎么选？」—— 哪类产品畅销、各国偏好、流行趋势，一般大厂才有人做调研 |
| 客户 | 「怎么找？」—— 海关数据「可以查，但是数据不够精准」 |
| 报价 | 「怎么报？」—— 要找到那个「度」：报出客人能接受的最高价，取多少利润比合适 |
| 生产 | 「怎么做？」—— 日报表 → 平均效率 → 工价 → 考核 → 交期预警 |
| 财务 | 「现金流怎么才能健康？怎么合规合理少花钱？」—— 账是外包的，一年 1500 元 |

## 二、问题不是「缺个 AI」，是「链路断了」

| 环节 | 今天怎么做 | 真正卡在哪 | TradeLoom 的切入点 | 依赖的输入 |
|---|---|---|---|---|
| **选品** | 行业经验 + 客户寄样 + 展会现场 | 「为什么这个款卖得好」只存在老板脑子里，不可复用、不可交接 | 把成交记录、样品图、客户询盘、外部趋势做成可检索的**选品证据链**，输出「可立项 / 需验证 / 放弃」和理由 | 成交单、样品图、询盘、客户偏好 |
| **找客** | 展会 + 国际站 + 老客介绍 + 海关数据 | 询盘质量参差，跟进全靠记性和人 | 询盘**打分**、按国家/渠道生成跟进节奏、多语种首响应草稿 | 邮件 / WhatsApp / 微信、海关数据 |
| **报价** | Excel 成本表 + 多年经验 | 报高了丢单，报低了白干；那个「度」无法解释、无法传承 | 成本模型 + 历史成交区间 + 客户画像 → **给区间、给理由、给人拍板** | 成本表、历史报价单、成交记录、付款条件 |
| **生产** | 纸质/微信日报表 + 车间喊 + 买了不用的 ERP | 数据采不上来，交期靠猜，效率算不清 | 拍照/语音/群消息 → 结构化日报 → 人均效率、工价、**交期预警** | 工序表、工价表、日报样例、排产表 |
| **财务** | 外账 1500 元/年 + 老板自己盯现金 | 看不见订单级的现金曲线；合规靠别人提醒 | 订单级现金流预测 + 合规/汇率/退税提醒 | 付款条件、账期、退税单据 |

## 三、三条设计原则（用来砍需求）

1. **不替老板拍板，只让拍板可复算。** 每个建议都要能点开看到依据（哪几单、哪个客户、哪份成本表）。
2. **不要求企业换系统。** 微信、Excel、纸质日报就是数据库；Agent 负责把它们变成结构。
3. **每个功能对着一个真实死线验收。** 「十五号交稿」「十九号打包」「这周五前给客户回价」——没有死线的功能先不做。

## 四、仓库结构

```
tradeloom/
├── README.md                       # 本文件：是什么、为什么、往哪走
├── requirements.txt                # Python 依赖（Pillow / ReportLab / pikepdf / PyMuPDF）
├── backend/                        # FastAPI、SQLite、Agent registry 与契约测试
├── frontend/                       # Vue 3 + TypeScript + Vite 工作台
├── e2e/                            # 真实浏览器 smoke 脚本
├── data/
│   ├── samples/                    # 演示商品表与明确标注的演示图片
│   └── runtime/                    # SQLite、上传文件、导出与截图（不入库）
├── scripts/
│   ├── check_env.py                # 环境自检：字体 → PDF → CMYK，9 项逐条验
│   └── fetch_fonts.ps1             # 拉 Noto Sans/Serif SC（TTF，OFL 可商用）
├── docs/
│   ├── 00-赛题与目标.md             # 赛题 2 原文、评分对齐、交付物清单
│   ├── 01-业务基线.md               # 从一次真实访谈里拆出的全链路与痛点排序
│   ├── 02-客户访谈问题表.md          # 下一轮访谈要问的问题（带优先级与「为什么问」）
│   ├── 03-数据与素材清单.md          # 要企业提供的原始素材（决定 demo 能不能真跑）
│   ├── 04-环境搭建.md               # 从零复现：装什么、怎么验、装不上的去哪拿
│   └── specs/
│       ├── 2026-10-17-tradeloom-design.md   # 设计文档 v0.1：架构、印刷校验、评测、六周排期
│       ├── 2026-10-18-v0.2-初版范围与工作台路线.md   # v0.2：初版收敛为单 Agent+两工作流+轻量工作台，五级阶梯
│       └── 2026-10-18-workbench-shell.md            # 本次批准实施的工作台骨架范围
├── assets/fonts/                   # 字体（二进制，用脚本拉，不入库）
└── docs/architecture.md            # 数据流、多 Agent 契约与 AgentArts 接入边界
```

## 五、Roadmap（v0.1 假设，待评审）

| 阶段 | 目标 | 验收标准 |
|---|---|---|
| **P0 · 现在** | 需求基线与数据可得性确认 | 访谈问题表回收 ≥ 1 家真实企业；拿到 ≥ 30 份真实报价单/成交单 |
| **P1 · 展会切片** | 「样品图 → 可印刷画册页 + 报价单」一条流水线 | 老板给 20 张样品图 + 1 份价格表，产出的 PDF 印刷厂可直接收，人工复核时间下降 ≥ 50% |
| **P2 · 报价陪跑** | 报价 Agent 给出区间与理由 | 用历史 20 单回测：区间命中率、与老板实际报价的偏差可解释 |
| **P3 · 一单到底** | 从询盘到回款的订单视图 + 交期预警 | 真实订单跑通一个完整周期 |
| **P4 · 生产现场** | 日报表抽取与效率/工价看板 | 车间用手机发一句话/一张图即可完成日报 |

> 距初赛材料提交约 6 周（2026-12）。6 周只够把一条链路做到「能自己跑、能给人看」；三条各做一半，等于三条都不成立。
> **六周内的执行版排期见 [设计文档 §7](docs/specs/2026-10-17-tradeloom-design.md)**，P3/P4 属于「未来工作」，不在这 6 周里。

## 六、为什么叫 TradeLoom

Loom 是织机。这家企业的日常，本质是把五根线（选品、客户、报价、生产、财务）织成一匹布——今天这五根线在老板手里打了个结，我们要做的是那台**把线并起来、张力可调、断了会报警**的织机。

TradeLoom = Trade + Loom。中文名「贸织」：贸（接单）与织（生产），正好是「工贸一体」的两半。

## 七、印刷工具链快速开始（可选，20 分钟复现环境）

```powershell
cd tradeloom
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\fetch_fonts.ps1

chcp 65001 > $null
$env:PYTHONIOENCODING='utf-8'
.\.venv\Scripts\python.exe scripts\check_env.py   # 期望 9/9 通过
```

`check_env.py` 不是摆设：它注册中文字体 → 画 RGB 色块 → 调 Ghostscript 转 CMYK → 解析 PDF 内容流确认 `rg` 消失、`k` 出现。**这段输出就是「处理成印刷厂要的格式」的第一份证据。**

Ghostscript 需单独安装（唯一二进制依赖），装不上的、要账号才能拿的，都在 [docs/04-环境搭建.md](docs/04-环境搭建.md) 里给了网址。

## 八、English Abstract

TradeLoom is an agentic digital workforce for small export-oriented manufacturers that both trade and produce ("工贸一体"). It stitches the five fragmented workflows — product selection, customer acquisition, quotation, shop-floor execution, and cash flow — into one auditable loop. Every recommendation ships with its evidence (which orders, which customer, which cost sheet); human judgement stays in charge, while the agent does the remembering, the drafting, the reconciling, and the chasing.

## 九、参与

- 想看「要做什么」→ [docs/00-赛题与目标.md](docs/00-赛题与目标.md)
- 想运行当前工作台 → [README 的“当前可运行工作台”](#当前可运行工作台)
- 想检查可选的印刷/PDF 环境 → [docs/04-环境搭建.md](docs/04-环境搭建.md)
- 想看「为什么做这个」→ [docs/01-业务基线.md](docs/01-业务基线.md)
- 想帮着补需求 → [docs/02-客户访谈问题表.md](docs/02-客户访谈问题表.md)
