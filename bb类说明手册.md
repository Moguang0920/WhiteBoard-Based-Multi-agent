# bb 类说明手册（全量 71 个类）

> 对象：`D:\projectai\bb`（包名 `bb-agent` 0.1.0，Python ≥3.12，uv 管理）
> 范围：`src/bb/` 下全部 Python 类。**不含** `tests/`（15 个测试替身）、`examples/`（3 个示例类）、`frontend`（无）。
> 统计口径：AST 解析，共 **71 个类**，分布在 21 个源文件。
> 每行数字是该文件内的起始行号，可直接跳转。

**没有修改源码。** 与 Flock 那份手册一样，这是外部索引；需要"中文 docstring 写进代码"可以另做。

---

## 怎么用

1. 先读第 1 节的 22 个类（骨架），不要从全量字典开始。
2. 全量字典按**分层**组织（L0 契约 → L5 外部进程），这正好是项目的依赖方向。
3. 遇到不认识的类名 `Ctrl+F`。
4. 想知道"我要做 X 用哪个类"，看第 3 节反查表。

本项目已有一份 `项目梳理与边界规范.md`，讲的是**层与层的规矩、以及代码里已经越界的地方**。
这份手册讲的是**每个类是什么**。两份配合看：前者管"能不能"，后者管"是什么"。

---

## 与 Flock 的对照（你已经学过 Flock，先建立映射）

| bb 里的 | 对应 Flock 的 | 差异（重要） |
|---|---|---|
| `Board` | `Flock` | bb 的 Board 更薄：没有组件系统、没有 Dashboard、没有调度插件；它只负责装配 + 启停 + 跑 |
| `AgentSpec` / `AgentBuilder` | `Agent` / `AgentBuilder` | bb 没有组件钩子（`AgentComponent`），一个 agent 就是"订阅 + 产物 + 引擎 + 工具 + 并发数" |
| `Artifact` | `Artifact` | bb 是 **frozen dataclass**，`payload` 直接是 **Pydantic 对象**；Flock 是 Pydantic 模型，`payload` 是 dict |
| `Subscription` | `Subscription` | bb 只支持 **AND / count / where / from_agents / tags**；**没有** JoinSpec、BatchSpec、ScheduleSpec、语义、决策 |
| `Scheduler` | `AgentScheduler` | bb 是**纯函数**：`on_artifact() -> list[Task]`，不建 asyncio task；单线程保证确定性 |
| `Orchestrator` | `ArtifactManager` + 调度执行 | bb 把"入队 → 匹配 → 执行 → 发布"收在一个 pump 循环里；预算（5 档）是 bb 独有的硬闸 |
| `Engine` | `EngineComponent` | bb 没有生命周期钩子、不能串链；只有 `evaluate()` 一个方法 |
| `RunContext` | `Context` | bb 多一个 `store` 字段（这正是边界文档里的 **P0-1 越界点**） |
| `ContextProvider` | `ContextProvider` | bb 只有 3 个实现（Triggered / Empty / Recent） |
| `BlackboardStore` | `BlackboardStore` | bb 是 **append-only + run_id 隔离**；Flock 按 artifact id upsert、无 run 隔离 |
| `Tracer` | OpenTelemetry + DuckDB | bb 自己写 JSONL span 树，零依赖 |
| `MCPManager` | `MCPManager` + `mcp/client` | bb 只有 stdio 传输；Flock 有 4 种 |

---

# 一、必懂的 22 个类

## L3 装配层（你写代码时直接面对的）

### `Board` — `board.py:46`
**整个项目的门面。** 你 `async with Board(...)` 用的就是它。职责：收集 agent 声明（`.agent()`）、编译校验（`.compile()`）、启停 MCP、跑三种驱动（`run` / `invoke` / `publish`）、组装 `RunReport`。
**注意**：它构造函数里会改 `OLLAMA_API_BASE` 环境变量（边界文档 P1-1），这是"框架写应用概念"的已知问题。

### `AgentBuilder` — `agent.py:33`
`board.agent("名字")` 返回它。链式 DSL：`.consumes()` / `.publishes()` / `.engine()` / `.tools()` / `.context()` / `.max_concurrency()` / `.max_retries()` / `.allow_self_consume()`。
`build()` 时做四项校验：没订阅、没产物、没引擎、工具重名 → 直接抛错。

### `AgentSpec` — `agent.py:16`
构建完成后的**不可变快照**（dataclass）。运行时只认它，不认 builder。含：订阅列表、产物类型、引擎、工具、上下文提供者、并发数、重试数、自触发开关，以及一个**每 agent 的 semaphore**。

## L2 运行时（一次 `run` 真正发生的事）

### `Scheduler` — `scheduler.py:33`
**"这个工件该触发谁"的唯一裁决者。** 一次 `on_artifact(a)` 依次做：
已处理去重 → 自触发 → 可见性 → `from_agents` → `tags` → `where` → 入缓冲 → **AND 门取件**。
返回 `list[Task]`，自己不执行、不并发——这是它能保持确定性的原因。
`explain(agent)` 是它的诊断出口（"这个 agent 为什么没触发"）。

### `Task` — `scheduler.py:15`
一次待执行的调度结果：哪个 agent、命中的哪个订阅、拿哪几个工件。**注意它不是 asyncio.Task**，只是个数据包。

### `Orchestrator` — `orchestrator.py:111`
**单队列 pump 循环。** 从队列取工件 → 交给 Scheduler → 对每个 Task 做预算检查 → `_spawn` 并发执行（受 agent semaphore 限流）→ 校验产物 → 发布回队列。
它还负责：失败转 `AgentFailed` 产物、取消与 join、消费记录落库。

### `RunState` — `orchestrator.py:67`
**一次 run 的实时账本**：步数、产物数、token、成本、工具调用/错误、失败列表、按 agent 的统计。
所有 `add_usage` / `add_tool_call` / `record_failure` 都写到这里，最后汇总成 `RunReport`。

### `Budget` — `orchestrator.py:22`
**五档硬预算**：`max_steps=200`、`max_artifacts=5000`、`max_tokens=500_000`、`max_seconds=600`、`max_executions_per_agent=20`。
超任何一档就 `BudgetExceeded` 并取消 inflight。这是 bb 比 Flock 更强的地方（Flock 只有 1000 次熔断）。

### `BudgetUsage` — `orchestrator.py:53`
预算的"用了多少 / 上限多少"快照，给 `RunReport.budget` 用，方便事后判断"是跑完了还是被预算掐了"。

### `AgentStats` — `orchestrator.py:39`
单个 agent 的统计：执行次数、失败数、prompt/completion token、工具调用/错误。

### `AgentFailureRecord` — `orchestrator.py:31`
一次失败的记录（agent / 异常类型 / 消息 / 输入 ids），进 `RunState.failures` 和 `RunReport.failures`。

### `RunReport` — `board.py:22`
**run 结束后的总账**，也是 `board.run()` 的返回值。含状态、步数、产物数、token、成本、工具统计、失败、耗时、预算、终止原因。

## L2 引擎层（"怎么算"）

### `Engine` — `engine.py:16`
**协议**（Protocol），不是基类。只有一个方法：
```python
async def evaluate(*, agent, ctx: RunContext, inputs: Sequence[Artifact]) -> list[BaseModel]
```
继承它不需要，**长得像就行**（鸭子类型）。

### `CallableEngine` — `engine.py:39`
把一个普通函数（同步/异步都行）包成引擎。**纯进程内计算，禁止外部 IO**（外部世界一律走 MCP）。编排测试全靠它，不用 Ollama。

### `MCPToolEngine` — `engine.py:58`
**非 LLM 的工具 agent。** 按顺序调一个或多个 MCP 工具，再交给 `finalize` 变换成产物。
⚠️ 已知缺口（边界文档 P0-2）：它只校验"参数是不是 Pydantic 模型"，**没有**用 `spec.input` 校验——和 LLM 路径力度不一致。

### `MCPCall` — `engine.py:53`
一条工具调用声明：`spec`（哪个工具）+ `args`（怎么从输入工件算出参数）。

### `LLMEngine` — `engines/llm.py:24`
**LLM 引擎。** 流程：上下文提供者取上下文 → 拼消息 → 工具循环（≤6 轮）→ 抽 JSON → Pydantic 校验 → 失败**重试 3 次并把校验错误回传给模型** → 记账 token/cost。
硬约束：**只能有一个 publish 类型**（`evaluate` 里直接检查）。

## L1 上下文与存储

### `RunContext` — `context.py:11`
传给引擎的"运行期注入包"：`run_id / store / tracer / state / mcp / default_model / config / agent_name`。
⚠️ 它把**完整 store** 递给了引擎——这是边界文档 P0-1：任何引擎都能绕过订阅直接查全黑板。规范上只该通过 `ContextProvider` 读。

### `ContextProvider` — `context.py:22`
协议：`build(agent_name, trigger, store, run_id) -> list[Artifact]`。**这是唯一合法的"额外读黑板"通道**。
三个实现：`TriggeredContext`（33，只给触发工件，默认）、`EmptyContext`（38，不给）、`RecentContext`（43，触发工件 + 最近 N 条）。

### `BlackboardStore` — `store.py:20`
存储协议，**append-only**：`append / get / query / record_consumption / consumptions`。
**没有 update、没有 delete** —— 这是刻意的，历史即审计。
`query` 必须带 `run_id`：v1 不做跨 run 共享。

### `ConsumptionRecord` — `store.py:12`
"哪个 agent 的哪个订阅、在什么时候、消费了哪几个工件"。这是审计与"为什么触发"的原始数据。

### `Tracer` — `tracing.py:18`
自研 JSONL 追踪器。`span(name, **attrs)` 用 **contextvar** 维护父子关系，写一行 JSON；`event()` 记离散事件。零外部依赖，`bb trace` 就是读它。

## L0 契约层（最底层，谁都能用，它不依赖任何人）

### `Artifact` — `artifacts.py:49`
**黑板上的数据单元，frozen dataclass**：
`id / type / payload(BaseModel) / produced_by / run_id / tags / visibility / created_at`。
不可变是关键——发布出去就不能改，要改就发新的（历史保留）。

### `Subscription` — `subscription.py:12`
**纯数据订阅。** 核心是 `type_counts`：
- `{"A":1,"B":1}` → AND 门
- `{"A":2}` → count 门
- 多次 `.consumes()` → 多个订阅 → OR

其余过滤：`where` / `from_agents` / `tags`。

### `ToolSpec` — `mcp/spec.py:13`
**一个工具的双重契约**：`input`（LLM 看到的 JSON Schema + 调用前校验）、`output`（结果进模型上下文前校验）、`side_effect`（read/write，写工具默认拦）、`server` + `tool`（真实 MCP 目标）。

### `Visibility`（`Public` / `Private`）— `visibility.py:7 / 12`
`Public` 无字段；`Private(agents=frozenset)` 只给名单内的 agent 看。判定函数是 `can_read()`（19）。
⚠️ 现状（P1-5）：DSL 没有声明可见性的入口，运行时所有产物都是 `Public`——这套机制只有单测在用。

### `MCPManager` — `mcp/manager.py:64`
MCP 子进程的生命周期与调用：`start / call / stop`，参数校验、结果校验、写工具拦截、超时、span。
只有 **stdio**；`transport != "stdio"` 直接抛错。

### `ServerConfig` — `mcp/manager.py:21`
一个 MCP server 的启动配置：命令、参数、env、超时、并发。

---

# 二、全量字典（71 个，按层）

## L0 — 契约层（13 个）

**一句话**：类型、错误、可见性、订阅、工具契约。**不许 import 任何上层**。

### `src/bb/artifacts.py`（2）

| 行 | 类 | 作用 |
|---|---|---|
| 49 | `Artifact` | ⭐ 不可变工件；`payload` 是 Pydantic 对象本身 |
| 80 | `AgentFailed` | 内建错误产物（agent / error_type / message / input_ids），失败即发布它 |

> 同文件还有 `@artifact` 注册器、`type_name_of`、`model_class`、`make_artifact`、`artifact_summary` —— 都是**函数**，不是类，但它们是这套契约的实际入口。

### `src/bb/errors.py`（7）

**一句话**：异常体系，全部继承 `BBError`，方便上层一网打尽。

| 行 | 类 | 作用 |
|---|---|---|
| 1 | `BBError` | 框架异常基类 |
| 5 | `BudgetExceeded` | 五档预算超限 |
| 9 | `RunTimeout` | 没在 deadline 前 idle |
| 13 | `EngineContractError` | 引擎产出违反输出契约 |
| 17 | `ToolContractError` | 工具入参/出参违反 Pydantic 契约 |
| 21 | `ToolNotAllowed` | 调了未授权工具（白名单 / 写工具未开） |
| 25 | `MCPToolError` | MCP 传输或服务端级失败 |

### `src/bb/visibility.py`（2）

| 行 | 类 | 作用 |
|---|---|---|
| 7 | `Public` | 所有人可见 |
| 12 | `Private` | 仅 `agents` 名单可见 |

> 同文件函数：`can_read`（判定）、`visibility_to_json` / `visibility_from_json`（持久化）。

### `src/bb/subscription.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 12 | `Subscription` | ⭐ `type_counts` 编码 AND / count 语义 |

> 同文件函数：`new_subscription`（把类型名列表编译成 counts）。

### `src/bb/mcp/spec.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 13 | `ToolSpec` | ⭐ 工具的双重 Pydantic 契约 + side_effect |

> 同文件函数：`openai_tool_definition`（生成 LLM 工具定义）、`validate_tool_args`、`validate_tool_result`。

## L1 — 基础设施（10 个）

**一句话**：存储、追踪、上下文注入。不碰调度，不碰 LLM。

### `src/bb/store.py`（2）

| 行 | 类 | 作用 |
|---|---|---|
| 12 | `ConsumptionRecord` | 消费审计记录 |
| 20 | `BlackboardStore` | ⭐ 存储协议（append-only） |

> 同文件函数：`resolve_store(uri)` —— 解析 `memory://` / `sqlite://path`。

### `src/bb/stores/memory.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 8 | `MemoryStore` | 进程内存储；`query` 返回尾部 `[-limit:]` 后保证时间升序 |

### `src/bb/stores/sqlite.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 16 | `SQLiteStore` | SQLite + WAL；同步 IO 用 `asyncio.to_thread` 包；`LIMIT` 后 `reverse()` |

> 注意：两个实现的排序语义必须等价（都返回时间升序），改一个要改另一个。

### `src/bb/tracing.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 18 | `Tracer` | ⭐ JSONL span 树，contextvar 维护父子 |

> 同文件函数：`read_trace` / `render_trace`（`bb trace` 的渲染）。

### `src/bb/context.py`（5）

| 行 | 类 | 作用 |
|---|---|---|
| 11 | `RunContext` | ⭐ 引擎拿到的运行期包（含 store，⚠️ P0-1） |
| 22 | `ContextProvider` | ⭐ 上下文注入协议 |
| 33 | `TriggeredContext` | 默认：只给触发它的工件 |
| 38 | `EmptyContext` | 什么都不给（纯转换类 agent） |
| 43 | `RecentContext` | 触发工件 + 最近 N 条（默认 10） |

## L2 — 运行时（16 个）

**一句话**：匹配、调度、执行、引擎。这是框架的心脏。

### `src/bb/scheduler.py`（3）

| 行 | 类 | 作用 |
|---|---|---|
| 15 | `Task` | ⭐ 一次调度结果（agent + 订阅 + 工件），不是 asyncio.Task |
| 22 | `SubState` | 每个订阅的运行状态：缓冲、计数、过滤/跳过/丢弃统计 |
| 33 | `Scheduler` | ⭐ 事件驱动匹配器，单线程、纯函数式 |

### `src/bb/orchestrator.py`（6）

| 行 | 类 | 作用 |
|---|---|---|
| 22 | `Budget` | ⭐ 五档硬预算 |
| 31 | `AgentFailureRecord` | 一条失败记录 |
| 39 | `AgentStats` | 单 agent 统计 |
| 53 | `BudgetUsage` | 预算使用快照 |
| 67 | `RunState` | ⭐ 一次 run 的实时账本 |
| 111 | `Orchestrator` | ⭐ 单队列 pump + 并发执行 + 预算 + 失败转产物 |

### `src/bb/engine.py`（4）

| 行 | 类 | 作用 |
|---|---|---|
| 16 | `Engine` | ⭐ 引擎协议（鸭子类型，不用继承） |
| 39 | `CallableEngine` | 普通函数包成引擎（禁止外部 IO） |
| 53 | `MCPCall` | 一条工具调用声明 |
| 58 | `MCPToolEngine` | 纯工具 agent（⚠️ P0-2 入参未校验） |

### `src/bb/engines/llm.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 24 | `LLMEngine` | ⭐ LLM 引擎：上下文 → 消息 → 工具循环 → JSON → 校验 → 重试 3 次；单产物 |

### `src/bb/mcp/manager.py`（2）

| 行 | 类 | 作用 |
|---|---|---|
| 21 | `ServerConfig` | MCP server 启动配置 |
| 64 | `MCPManager` | ⭐ MCP 生命周期与调用（仅 stdio） |

> 同文件函数：`default_server_configs`（内置 `review-tools`）、`load_mcp_config`（TOML）。

## L3 — 装配与外观（5 个）

**一句话**：把 agent 声明编译成可执行对象，并提供对外入口。

### `src/bb/agent.py`（2）

| 行 | 类 | 作用 |
|---|---|---|
| 16 | `AgentSpec` | ⭐ 不可变 agent 快照（含 semaphore） |
| 33 | `AgentBuilder` | ⭐ 链式 DSL + 构建期校验 |

> 同文件函数：`engine_requires_single_output`（LLMEngine 只能单产物；⚠️ P1-3 反向依赖）。

### `src/bb/board.py`（3）

| 行 | 类 | 作用 |
|---|---|---|
| 22 | `RunReport` | ⭐ run 总账 |
| 39 | `_ActiveRun` | 当前活跃 run 的内部三元组（state / tracer / orchestrator）【内部】 |
| 46 | `Board` | ⭐ 门面：DSL、编译、MCP 启停、run/invoke/publish、取消 |

> `cli.py` 和 `__init__.py` 里没有类，只有函数和 `__all__` 白名单。

## L4 — 代码审查应用（18 个）

**一句话**：一个完整示例，展示"7 个 agent + 3 种引擎"怎么拼。**不是框架的一部分**，可以整个删掉。

### `src/bb/apps/codereview/artifacts.py`（16）

产物契约。命名很直白，按数据流排：

| 行 | 类 | 作用 |
|---|---|---|
| 15 | `ReviewRequest` | 输入：仓库路径 + base/head |
| 21 | `Hunk` | 一个 diff 块 |
| 29 | `FileDiff` | 一个文件的 diff（含 hunks） |
| 39 | `ChangeSet` | 全部变更（`paths()` 便利方法） |
| 56 | `Finding` | 一条发现的基类（文件/行/严重度/说明） |
| 69 | `SecurityFinding` | 安全类发现 |
| 73 | `PerfFinding` | 性能类发现 |
| 77 | `LogicFinding` | 逻辑类发现 |
| 81 | `ScanFinding` | 静态工具的一条结果 |
| 94 | `ScanResult` | 单个静态工具的结果 |
| 102 | `ScanResults` | 多个静态工具的汇总 |
| 107 | `SecurityFindings` | 安全发现的**容器**（空列表也发布） |
| 112 | `PerfFindings` | 性能发现的容器 |
| 117 | `LogicFindings` | 逻辑发现的容器 |
| 122 | `ReviewReport` | 最终报告（合并、排序、裁决后） |
| 130 | `ReportWritten` | 报告已写盘（路径） |

> 关键设计：`*Findings` 是容器，**哪怕空的也要发布**，否则 AND 门永远不齐。

### `src/bb/apps/codereview/engines.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 18 | `SynthesisEngine` | 确定性合并：去重、丢弃越界文件引用、严重度排序、裁决。不调 LLM |

### `src/bb/apps/codereview/agents.py`（1）

| 行 | 类 | 作用 |
|---|---|---|
| 218 | `ReviewOutcome` | 应用层返回包：`RunReport` + 所有 `ReviewReport` + 所有 `ReportWritten` |

> 同文件函数：`build_board()`（7 个 agent 的接线）、`run_review()`（端到端）。
> `diff.py` / `report.py` 只有函数（diff 解析与截断、Markdown 渲染）。

## L5 — MCP server（9 个）

**一句话**：独立子进程，只通过 L0 契约与宿主耦合。

### `src/bb/servers/review_tools/models.py`（9）

| 行 | 类 | 作用 |
|---|---|---|
| 6 | `GitDiffRequest` | `git_diff` 入参 |
| 13 | `GitDiffResult` | `git_diff` 出参（unified diff 文本） |
| 20 | `ToolFinding` | 静态工具的一条原始发现 |
| 29 | `RuffRequest` | `ruff_check` 入参 |
| 33 | `RuffResult` | `ruff_check` 出参 |
| 39 | `BanditRequest` | `bandit_scan` 入参 |
| 43 | `BanditResult` | `bandit_scan` 出参 |
| 49 | `FileSliceRequest` | `read_file_slice` 入参 |
| 55 | `FileSlice` | `read_file_slice` 出参 |

> `tools.py` 只有函数（4 个工具实现，子进程 `stdin=DEVNULL` 防死锁），没有类。

---

# 三、按"我要做什么"反查

| 你想做的事 | 看哪个类 |
|---|---|
| 定义一种黑板数据 | `@artifact` + `Artifact` + `artifacts.py` 的注册表 |
| 让 A 的输出喂给 B | `AgentBuilder.consumes/publishes` + `Subscription` |
| 等多个产物到齐 | `Subscription.type_counts`（AND 门）+ `Scheduler._take` |
| 按条件过滤触发 | `Subscription.where` / `from_agents` / `tags` |
| 换模型 | `LLMEngine(model=...)` |
| 不用 LLM，写规则 | `CallableEngine` |
| 让 agent 调外部工具 | `ToolSpec` + `MCPToolEngine` / `LLMEngine(tools=...)` |
| 控制 agent 看多少历史 | `ContextProvider`（`Triggered` / `Empty` / `Recent`） |
| 限制耗时/费用/步数 | `Budget` + `RunState` + `BudgetUsage` |
| 调试"为什么没触发" | `Scheduler.explain()` → `Board.explain_untriggered()` |
| 看一次 run 发生了什么 | `Tracer` + `RunState` + `RunReport` + `ConsumptionRecord` |
| 持久化 / 换后端 | `BlackboardStore` + `MemoryStore` / `SQLiteStore` |
| 接一个新的外部系统 | 写一个 MCP server（照 `servers/review_tools/`）+ `ToolSpec` |
| 上线成服务 | 目前没有：bb 是**库 + CLI**，没有 HTTP 层（对比 Flock 的 `api/`） |

---

# 四、阅读顺序（给你的路线）

```
第 1 天   artifacts.py → subscription.py → visibility.py
          只看 Artifact / @artifact / Subscription.type_counts / can_read
          目标：理解"黑板上的数据长什么样、订阅怎么表达 AND"

第 2 天   agent.py → board.py
          只看 AgentBuilder.build() 的四项校验 和 Board.compile() 的三项校验
          目标：理解"哪些错误在构建期就被挡住"

第 3 天   scheduler.py（144 行，整个通读）
          重点：on_artifact 的过滤顺序、_take 的"取不齐就回滚"
          目标：理解"为什么匹配是确定性的"

第 4 天   orchestrator.py 的 Orchestrator（从 111 行起）
          重点：pump 循环、semaphore、Budget 检查、失败转 AgentFailed
          目标：理解"一次 run 的控制流"

第 5 天   engine.py → engines/llm.py
          目标：理解"引擎只有 evaluate，且不许写黑板"

第 6 天   apps/codereview/agents.py 的 build_board()
          目标：看 7 个 agent 怎么用前 5 天的零件拼成一个真应用
```

其余文件（`cli.py`、`diff.py`、`report.py`、`tools.py`）只有函数，需要时再看。

---

# 五、这份手册与边界文档的分工

| 问题 | 看哪份 |
|---|---|
| 这个类干什么 | **本手册** |
| 这个类和另一个类是什么关系 | **本手册**（分层 + 对照 Flock） |
| 这个类允许做什么、禁止做什么 | `项目梳理与边界规范.md` 第 6 节"模块契约卡片" |
| 现在哪里越界了 | 同文档第 8 节（P0-1 引擎可直读黑板、P0-2 工具入参未校验、P1-1 改环境变量…） |
| 为什么这么分层 | 同文档第 3 节"分层模型与依赖方向" |

---

## 附：统计口径与边界

| 项 | 数字 |
|---|---|
| `src/bb/` 源文件 | 21 个 .py |
| `src/bb/` 类 | **71** |
| 其中 L0 / L1 / L2 / L3 / L4 / L5 | 13 / 10 / 16 / 5 / 18 / 9 |
| 测试文件 / 测试类 | 5 个文件 / 15 个类（未计入，均为替身） |
| `examples/` | 3 个类（未计入） |
| 没有类的文件 | `ids.py`、`cli.py`、`__init__.py`、`__main__.py`、`apps/codereview/diff.py`、`apps/codereview/report.py`、`servers/review_tools/tools.py` |

**准确度**：类名、行号、继承关系来自 AST 解析；作用描述结合源码与已有 docstring；已知缺陷标注了边界文档的编号（P0-x / P1-x / P2-x），便于对照。
