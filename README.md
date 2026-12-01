# bb — 黑板优先的多 Agent 框架

`bb` 是一个从零实现的黑板（Blackboard）多 Agent 框架：Agent 之间不互相调用、不共享代码，
只通过黑板上的**类型化产物**协作。框架用 Pydantic 同时约束「产物契约」和「MCP 工具 I/O」，
用 MCP 作为唯一的外部能力边界。自带一个可运行的**代码审查**应用，默认走本地 Ollama。

## 快速开始

```bash
# 1. 安装（Python 3.12，使用 uv）
cd D:/projectai/bb
uv sync

# 2. 准备本地模型（默认 ollama/gemma4:12b，也可用任意 litellm 支持的模型）
ollama serve
ollama pull gemma4:12b

# 3. 跑演示仓库的代码审查（demo-base -> demo-head，含 5 个预埋缺陷）
uv run bb run --repo demo/repo --base demo-base --head demo-head

# 4. 查看报告 / 运行轨迹 / 召回率
cat .bb/reports/review_*.md
uv run bb trace last
uv run bb bench --repo demo/repo --base demo-base --head demo-head --expected demo/expected.json
```

## 接入其他大模型

模型、地址、密钥都走配置，不改代码。优先级从高到低：

1. 命令行 `--model`
2. `BB_MODEL` / `BB_API_BASE` / `BB_API_KEY`
3. 厂商原生变量（`OPENAI_API_KEY`、`DEEPSEEK_API_KEY` 等）
4. litellm 默认（`ollama/` → `http://localhost:11434`）

配置文件放**项目根 `.env`** 或 **`.venv/bb.env`**（后者在虚拟环境内、不进仓库；`uv sync` 重建 `.venv` 后需重新放回）。完整示例见 `.env.example`。

```toml
# 本地 Ollama
BB_MODEL=ollama/gemma4:12b
OLLAMA_API_BASE=http://localhost:11434

# 任意 OpenAI 兼容端点（DeepSeek / Moonshot / DashScope / vLLM / OneAPI / OpenRouter / 硅基流动）
BB_MODEL=openai/Qwen/Qwen2.5-72B-Instruct
BB_API_BASE=https://api.siliconflow.cn/v1
BB_API_KEY=sk-xxxx

# 有原生 provider 时可省略 base
BB_MODEL=deepseek/deepseek-chat
BB_API_KEY=sk-xxxx
```

换模型只改配置；`--model ollama/qwen3:8b` 仍可用，且优先级最高。

审查应用默认给 Ollama 模型传 `reasoning_effort="none"`（即 `think=false`），避免 thinking 模型
把 `max_tokens` 全部耗在隐藏推理上、导致正文为空。若使用非 Ollama 模型，该选项不会传递。

## 架构

```
                    ┌─────────────────────────────┐
                    │        Blackboard            │
   ReviewRequest ──▶│  typed artifacts + store     │──▶ Markdown report
                    │  (memory / SQLite/WAL)       │
                    └──────────────┬──────────────┘
                          订阅匹配 │ 发布
        ┌───────────────┬──────────┼──────────┬────────────────┐
        ▼               ▼          ▼          ▼                ▼
     ingest        static_scan  security_  perf_auditor    logic_auditor
   (MCPTool)       (MCPTool)    auditor     (LLM)           (LLM)
        │               │        (LLM)         │                │
        ▼               ▼          ▼           ▼                ▼
    ChangeSet      ScanResults  Security    PerfFindings    LogicFindings
        └───────────────┴──────────┴───────────┴────────────────┘
                                ▼
                          synthesizer (纯 Python，AND 门)
                                ▼
                          ReviewReport → reporter → ReportWritten
```

关键点：

- **没有工作流图**。每个 Agent 只声明自己消费/发布哪些类型，拓扑是涌现的。
- **订阅语义**：AND（多类型各 1 个）、count（同类型 N 个）、`where` 谓词、`from_agents`、`tags`、
  Public/Private 可见性、自触发防护、按 Agent 的消费去重。
- 
- **单队列调度 + 并发执行**：匹配串行（确定性），Agent 执行异步并发（semaphore 限流）。
- **安全阀**：steps / artifacts / tokens / seconds / per-agent executions 预算；超限即停。
- **失败是数据**：Agent 异常会发布 `bb.AgentFailed` 产物并进入 `RunReport.failures`，不会挂死。
- **可观测**：JSONL span 树（`bb trace`，含 step/触发数/token 事件）、消费记录（审计用）、
  `RunReport.agents` 的按 Agent 执行数/失败数/token/tool 统计、预算使用量、`explain_untriggered()` 诊断。
- **MCP 外部边界**：Agent 之间不走 MCP；MCP 只接外部世界（git、ruff、bandit、文件读取）。
  write 类工具默认禁用。

## 代码审查应用

7 个 Agent：

| Agent | 引擎 | 消费 | 发布 |
| --- | --- | --- | --- |
| ingest | MCPToolEngine (`git_diff`) | ReviewRequest | ChangeSet |
| static_scan | MCPToolEngine (`ruff_check`, `bandit_scan`) | ChangeSet | ScanResults |
| security_auditor | LLMEngine | ChangeSet | SecurityFindings |
| perf_auditor | LLMEngine | ChangeSet | PerfFindings |
| logic_auditor | LLMEngine | ChangeSet | LogicFindings |
| synthesizer | 纯 Python（AND 门） | ChangeSet + ScanResults + 三类 Findings | ReviewReport |
| reporter | 纯 Python | ReviewReport | ReportWritten |

设计取舍：

- 三个审计 Agent 并行跑 LLM；综合器是确定性的（去重、文件校验、严重度排序、裁决），
  演示结果可复现，也避免「LLM 审 LLM」的不稳定。
- **空容器也发布**（`findings=[]`），否则 AND 门会因没有发现而永远不触发。
- 综合器会丢弃引用了 diff 之外文件的发现，并在报告中计数，防止模型编造路径。
- 静态工具缺失（未安装 ruff/bandit）时降级为 LLM-only，并在 stats/summary 中标记。

演示仓库预埋缺陷（`demo-base..demo-head`）：

1. `db.py` — f-string 拼接 SQL（注入）
2. `files.py` — 未校验文件名（路径穿越）
3. `config.py` — 硬编码 token
4. `service.py` — 循环内逐条查询（N+1）
5. `utils.py` — 分页起点 off-by-one

`bb bench` 用 `demo/expected.json` 计算召回率（默认要求 ≥ 0.6，否则退出码 1）。

## 可视化控制台

```bash
uv run bb web --port 8000
```

浏览器打开 http://127.0.0.1:8000 ：填写仓库路径与 base/head，点「开始审查」，即可看到
实时状态、verdict、按严重度排序的 findings、agent 执行统计与完整 Markdown 报告。
勾选「审查未提交改动」等价于命令行 `--worktree`。

控制台只监听 127.0.0.1，任务状态存在内存里，一次只跑一个审查（并发请求返回 409）。

## 命令

```bash
uv run bb run    --repo <path> [--base REF] [--head REF] [--model M] [--json]
uv run bb bench  --repo <path> --expected demo/expected.json [--min-recall 0.6]
uv run bb agents
uv run bb mcp    [--allow-write] [--mcp-config bb.toml]
uv run bb trace  [run_id|last] [--trace-dir .bb/traces]
uv run bb web    [--host 127.0.0.1] [--port 8000]
```

`--mcp-config` 指向 TOML：

```toml
[mcp.servers.my-server]
command = "python"
args = ["-m", "my_server"]
call_timeout = 60
```

省略时使用内置 `review-tools` server（`python -m bb.servers.review_tools`）。

## 作为库使用

```python
from pydantic import BaseModel
from bb import Board, CallableEngine, artifact

@artifact(name="demo.Ping")
class Ping(BaseModel):
    value: int

@artifact(name="demo.Pong")
class Pong(BaseModel):
    value: int

async def main():
    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("pong").consumes(Ping).publishes(Pong).engine(
            CallableEngine(lambda inputs, ctx: [Pong(value=inputs[0].payload.value + 1)])
        )
        report = await board.run([Ping(value=1)])
```

更多示例见 `examples/minimal_board.py` 与 `examples/run_codereview.py`。

## 测试

```bash
uv run pytest            # 含真实 stdio MCP server 的集成测试
uv run ruff check src tests
```

测试不需要 Ollama：编排与调度测试使用 `CallableEngine` + `memory://`。
MCP 集成测试会真的启动子进程 server，验证 Pydantic 契约与 stdio 传输。

## 已知边界

- MCP 目前只支持 stdio transport（HTTP/SSE 留了配置字段，v1 未实现）。
- LLM 结构化输出依赖模型遵循 JSON 指令；框架最多重试 3 次并回传校验错误。
- 本地 thinking 模型必须关闭 thinking（审查应用已默认处理），否则小 `max_tokens` 下可能只产出空正文。
- `ollama/` 模型若完全不支持 tool calling 会退化为无工具模式（审查应用默认不给 LLM 绑定工具）。
- 黑板按 run_id 隔离查询；跨 run 的长期记忆不在 v1 范围内。

## 目录

```
src/bb/
  artifacts.py subscription.py scheduler.py orchestrator.py board.py
  engine.py engines/llm.py context.py visibility.py tracing.py
  store.py stores/{memory,sqlite}.py
  mcp/{spec,manager}.py
  servers/review_tools/      # 真实 MCP server
  apps/codereview/           # 代码审查应用（7 agents）
  cli.py
demo/repo/                   # 两个 commit + demo-base/demo-head 标签
demo/expected.json
tests/
```