from __future__ import annotations

from types import SimpleNamespace

from pydantic import BaseModel

from bb.artifacts import artifact, make_artifact
from bb.context import RunContext, TriggeredContext
from bb.engine import MCPCall, MCPToolEngine
from bb.engines.llm import LLMEngine
from bb.errors import ToolContractError
from bb.mcp.spec import ToolSpec
from bb.orchestrator import RunState


@artifact(name="t.LLMStart")
class LLMStart(BaseModel):
    text: str = ""


@artifact(name="t.LLMOut")
class LLMOut(BaseModel):
    findings: list[str] = []


@artifact(name="t.ToolArgs")
class ToolArgs(BaseModel):
    path: str = ""


@artifact(name="t.ToolResult")
class ToolResult(BaseModel):
    ok: bool = True


class FakeTracer:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def event(self, name: str, **attrs) -> None:
        self.events.append((name, attrs))


class RaisingMCP:
    async def call(self, spec, args, tracer=None):
        raise ToolContractError("tool output violates its contract")


class OkMCP:
    async def call(self, spec, args, tracer=None):
        return ToolResult(ok=True)


def _response(content: str, prompt: int, completion: int, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion),
    )


def _agent(tools=()):
    return SimpleNamespace(
        name="auditor",
        description="test agent",
        publish_types=[LLMOut],
        tools=list(tools),
        context_provider=TriggeredContext(),
    )


def _ctx(tracer: FakeTracer) -> tuple[RunContext, RunState]:
    state = RunState(run_id="run_test")
    ctx = RunContext(
        run_id="run_test",
        store=None,
        tracer=tracer,
        state=state,
        mcp=None,
        default_model="fake/model",
        agent_name="auditor",
    )
    return ctx, state


async def test_usage_is_accounted_per_agent_and_traced(monkeypatch):
    async def fake_acompletion(**kwargs):
        return _response('{"findings": []}', 11, 7)

    monkeypatch.setattr("bb.engines.llm.acompletion", fake_acompletion)
    tracer = FakeTracer()
    ctx, state = _ctx(tracer)
    output = make_artifact(LLMStart(text="hi"), produced_by="__input__", run_id="run_test")

    outputs = await LLMEngine(model="fake/model").evaluate(
        agent=_agent(), ctx=ctx, inputs=[output]
    )

    assert outputs[0].findings == []
    assert state.total_tokens == 18
    stats = state.agent_stats["auditor"]
    assert stats.prompt_tokens == 11
    assert stats.completion_tokens == 7
    assert stats.total_tokens == 18
    assert [name for name, _ in tracer.events] == ["llm.usage"]
    assert tracer.events[0][1]["prompt_tokens"] == 11
    assert tracer.events[0][1]["completion_tokens"] == 7


async def test_unknown_tool_error_is_counted_per_agent(monkeypatch):
    tool_call = SimpleNamespace(
        id="call_1", function=SimpleNamespace(name="missing_tool", arguments="{}")
    )
    responses = [
        _response("", 5, 1, tool_calls=[tool_call]),
        _response('{"findings": []}', 4, 2),
    ]

    async def fake_acompletion(**kwargs):
        return responses.pop(0)

    monkeypatch.setattr("bb.engines.llm.acompletion", fake_acompletion)
    ctx, state = _ctx(FakeTracer())
    output = make_artifact(LLMStart(), produced_by="__input__", run_id="run_test")
    spec = ToolSpec(name="demo", server="srv", tool="demo", input=ToolArgs, output=ToolResult)

    await LLMEngine(model="fake/model").evaluate(
        agent=_agent(tools=[spec]), ctx=ctx, inputs=[output]
    )

    assert state.tool_calls == 1
    assert state.tool_errors == 1
    stats = state.agent_stats["auditor"]
    assert stats.tool_calls == 1
    assert stats.tool_errors == 1
    assert stats.total_tokens == 12


async def test_tool_contract_errors_are_fed_back_to_the_model(monkeypatch):
    tool_call = SimpleNamespace(
        id="call_1", function=SimpleNamespace(name="demo", arguments="{}")
    )
    responses = [
        _response("", 5, 1, tool_calls=[tool_call]),
        _response('{"findings": []}', 4, 2),
    ]

    async def fake_acompletion(**kwargs):
        return responses.pop(0)

    monkeypatch.setattr("bb.engines.llm.acompletion", fake_acompletion)
    ctx, state = _ctx(FakeTracer())
    ctx.mcp = RaisingMCP()
    output = make_artifact(LLMStart(), produced_by="__input__", run_id="run_test")
    spec = ToolSpec(name="demo", server="srv", tool="demo", input=ToolArgs, output=ToolResult)

    outputs = await LLMEngine(model="fake/model").evaluate(
        agent=_agent(tools=[spec]), ctx=ctx, inputs=[output]
    )

    assert outputs[0].findings == []
    assert state.tool_calls == 1
    assert state.tool_errors == 1


async def test_ollama_thinking_is_disabled_via_reasoning_effort(monkeypatch):
    captured: list[dict] = []

    async def fake_acompletion(**kwargs):
        captured.append(kwargs)
        return _response('{"findings": []}', 1, 1)

    monkeypatch.setattr("bb.engines.llm.acompletion", fake_acompletion)
    output = make_artifact(LLMStart(), produced_by="__input__", run_id="run_test")

    for model in ("ollama/gemma4:12b", "ollama_chat/gemma4:12b"):
        ctx, _ = _ctx(FakeTracer())
        await LLMEngine(model=model, thinking=False).evaluate(
            agent=_agent(), ctx=ctx, inputs=[output]
        )
    ctx, _ = _ctx(FakeTracer())
    await LLMEngine(model="openai/gpt-4o-mini", thinking=False).evaluate(
        agent=_agent(), ctx=ctx, inputs=[output]
    )

    assert captured[0]["reasoning_effort"] == "none"
    assert captured[1]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in captured[2]


async def test_mcp_tool_engine_records_tool_calls_per_agent():
    ctx, state = _ctx(FakeTracer())
    ctx.mcp = OkMCP()
    engine = MCPToolEngine(
        [MCPCall(ToolSpec(name="demo", server="srv", tool="demo"), lambda inputs, ctx: ToolArgs())],
        finalize=lambda results, inputs, ctx: [LLMOut()],
    )

    outputs = await engine.evaluate(agent=SimpleNamespace(name="scanner"), ctx=ctx, inputs=[])

    assert outputs[0].findings == []
    assert state.tool_calls == 1
    assert state.agent_stats["auditor"].tool_calls == 1