# TradeLoom 工作台架构与接口

本文记录当前已落地的工作台骨架，不替代 v0.1/v0.2 设计。工作台用于验证产品资料确认与文件导出的闭环；AgentArts 仍处于未接入状态。

## 组件和数据流

```text
Vue 3 工作台
  │ fetch /api、加载 /uploads 图片
  ▼
FastAPI
  ├── 任务、产品、文件引用、确认与 CSV 导出
  ├── AgentRegistry：能力描述与 dispatch
  ├── LocalProductProfileExecutor：确定性本地演示
  └── SQLite + data/runtime/uploads
```

前端包含三个可切换视图：任务列表、新建任务、Agent 能力。任务详情通过 URL hash `#task/<task_id>` 保持当前任务，刷新后重新从后端读取，避免把页面状态当作数据真相。

后端只保存任务所需的结构化数据，不保存完整聊天历史。运行数据默认写入 `data/runtime/`；测试使用 pytest 临时目录，不接触真实企业资料。

`backend/app/main.py` 只定义应用工厂和路由，导入它不会初始化运行目录；uvicorn 入口位于 `backend/app/asgi.py` 的 `app = create_app()`。

## 领域状态

任务状态：

| 值 | 含义 |
| --- | --- |
| `created` | 已预留创建状态 |
| `awaiting_confirmation` | 资料已导入，存在或已经处理待确认项 |
| `confirmed` | 全部必填字段齐全，允许导出 |
| `failed` | 失败状态预留 |

产品必填字段为 `sku`、`name`、`category`、`material`、`size`、`color` 和图片文件引用。

`image_filename` 不是手工编辑字段。它由当前任务已上传图片的文件名去扩展名后与当前 `sku` 精确匹配产生：

- 匹配成功：保存对应文件引用和原始文件名。
- 匹配失败：清空图片引用，把“图片”加入缺项，任务不能确认。
- API 的 `ProductUpdate` 禁止写入 `image_filename`；货号变化时重新匹配。

## 数据表

- `tasks`：任务标题、模式、状态和时间。
- `products`：产品字段、顺序、图片引用、待确认项。
- `files`：任务来源 CSV 与上传图片的原始名、存储名和类型。
- `agent_runs`：每次真实 dispatch 的 `run_id`、任务、能力、状态、开始/结束时间、结果和错误。

SQLite 文件默认是 `data/runtime/workbench.db`。上传文件使用随机存储名，前端只通过 `/uploads/<stored_name>` 读取。

## Agent 接口

接口定义位于 `backend/app/agents/contracts.py`：

```python
class AgentRequest(BaseModel):
    task_id: str
    capability_id: str
    input_refs: list[InputRef]
    payload: dict[str, Any]

class AgentResult(BaseModel):
    status: AgentRunStatus
    output: dict[str, Any]
    pending_items: list[PendingItem]
    artifact_refs: list[ArtifactRef]
```

`AgentExecutor` 是一个 `Protocol`：

```python
class AgentExecutor(Protocol):
    async def execute(self, request: AgentRequest) -> AgentResult: ...
```

`AgentRegistry` 负责登记能力并统一 dispatch。当前登记：

| 能力 | 实现状态 | 说明 |
| --- | --- | --- |
| `product_profile` | 本地演示 | 使用结构化产品数据生成待确认项，不调用模型 |
| `quotation` | 未接入 | 不生成价格、区间或报价文件 |
| `catalog_package` | 未接入 | 不生成目录、PDF 或备样文件 |

调用未实现能力会返回 HTTP 409，错误信息中包含能力名称和“尚未接入”。界面从 `/api/agents` 读取状态，不硬编码假的平台成功状态。

## 参考与取舍

本轮参考了以下公开页面，父方只核实了页面层面的信息：

- <https://www.bilibili.com/video/BV16MhA6pEMb/>
- <https://www.bilibili.com/video/BV1VuJi6rE9B/>
- <https://github.com/tt-a1i/archify>
- <https://github.com/1932919956/zz>

第一条视频介绍 Archify，可核实到它强调可交互 HTML/SVG 架构或工作流图、点击节点查看详情以及流程关系。第二条视频标题为“ai协作互相聊天聊了十个小时！”，公开标签包括 AI 协作、AI 工作流和 deepseekharness；没有取得完整字幕与运行细节。这里不声称完整观看。

Archify 已作为全局 Codex 开发技能安装在 `C:\Users\23825\.codex\skills\archify`，不属于本项目依赖。工作台只借鉴“可点选节点、查看契约详情、区分当前与规划关系”的交互表达，代码为原生 Vue/CSS/SVG 独立实现；项目不包含 Archify 代码或包，也没有引入图编辑器。协作图只表达静态接口规划，不提供多 Agent 聊天、长期自治或运行时消息模拟。

`1932919956/zz` 的公开 README 与 `docs/技术说明.md` 可核实到 AIROOM 的独立成员会话与统一 Adapter、task/run 状态持久化、过程与验收分离、成员已读位置与增量消息/摘要控制、以及未知投递状态不自动重发。本轮只借鉴“任务交接需要可追溯、运行状态要持久化”的思路，落地最小 `agent_runs` 记录。长会话摘要、并行调度、steer/stop、未知投递恢复等均属于后续讨论，当前没有实现或安装 AIROOM。

## HTTP 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/api/health` | 检查后端和当前执行模式 |
| `GET` | `/api/agents` | 列出能力及是否实现 |
| `GET` | `/api/tasks` | 列出任务 |
| `POST` | `/api/tasks/demo` | 创建丝带/蝴蝶结演示任务 |
| `POST` | `/api/tasks` | multipart 上传 CSV 与可选图片 |
| `GET` | `/api/tasks/{id}` | 读取任务、产品和文件引用 |
| `PATCH` | `/api/products/{id}` | 编辑产品字段 |
| `POST` | `/api/tasks/{id}/confirm` | 校验缺项并确认任务 |
| `POST` | `/api/tasks/{id}/agents/{capability}` | 分派一次 Agent 请求 |
| `GET` | `/api/tasks/{id}/runs` | 查询该任务真实 Agent 运行历史 |
| `GET` | `/api/tasks/{id}/export.csv` | 仅在已确认时导出 UTF-8 CSV |

CSV 表头固定为：

```text
sku,name,category,material,size,color,image_filename
```

## AgentArts 接入位置

未来适配器应实现 `AgentExecutor`，将 `AgentRequest` 转换为 AgentArts 调用，再把平台结果转换为 `AgentResult`，最后由 registry 注册替换或并行的能力。接入前必须补齐：

- 平台凭证与网络配置，不写入仓库。
- AgentArts 工作流导出或接口契约。
- 超时、失败、重试和成果文件下载行为。
- 真实数据授权、脱敏和评测方法。

在这些项目得到验证前，工作台只显示“本地演示模式”，不宣称 AgentArts 已集成。
