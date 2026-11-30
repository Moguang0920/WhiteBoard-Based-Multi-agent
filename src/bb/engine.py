from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from .artifacts import Artifact
from .context import RunContext
from .errors import BBError, EngineContractError, MCPToolError, ToolContractError
from .mcp.spec import ToolSpec


class Engine(Protocol):
    async def evaluate(
        self,
        *,
        agent: Any,
        ctx: RunContext,
        inputs: Sequence[Artifact],
    ) -> list[BaseModel]: ...


def _normalize_outputs(result: Any) -> list[BaseModel]:
    if isinstance(result, BaseModel):
        return [result]
    if not isinstance(result, (list, tuple)):
        raise EngineContractError(f"engine returned {type(result).__name__}, expected BaseModel or list")
    outputs: list[BaseModel] = []
    for item in result:
        if not isinstance(item, BaseModel):
            raise EngineContractError(f"engine returned non-BaseModel item: {type(item).__name__}")
        outputs.append(item)
    return outputs


class CallableEngine:
    """Pure in-process Python logic. Must not perform external IO (use MCP for that)."""

    def __init__(self, fn: Callable[[Sequence[Artifact], RunContext], Any]):
        self.fn = fn

    async def evaluate(self, *, agent, ctx, inputs) -> list[BaseModel]:
        result = self.fn(list(inputs), ctx)
        if inspect.isawaitable(result):
            result = await result
        return _normalize_outputs(result)


@dataclass
class MCPCall:
    spec: ToolSpec
    args: Callable[[Sequence[Artifact], RunContext], BaseModel]


class MCPToolEngine:
    """Call one or more MCP tools (with Pydantic arg/result contracts), then transform.

    External IO in BB always goes through MCP; this engine makes non-LLM
    tool agents first-class.
    """

    def __init__(
        self,
        calls: Sequence[MCPCall],
        finalize: Callable[[list[Any], Sequence[Artifact], RunContext], Any] | None = None,
    ):
        self.calls = list(calls)
        self.finalize = finalize

    async def evaluate(self, *, agent, ctx, inputs) -> list[BaseModel]:
        if ctx.mcp is None:
            raise MCPToolError(f"agent {agent.name!r} requires MCP tools but no MCP manager is running")
        results = []
        agent_name = ctx.agent_name or agent.name
        for call in self.calls:
            args = call.args(inputs, ctx)
            if not isinstance(args, BaseModel):
                raise ToolContractError(f"{call.spec.name}: argument builder must return a Pydantic model")
            ctx.state.add_tool_call(agent_name)
            try:
                results.append(await ctx.mcp.call(call.spec, args, tracer=ctx.tracer))
            except BBError:
                ctx.state.add_tool_error(agent_name)
                raise
        outputs = self.finalize(results, inputs, ctx) if self.finalize else results
        if inspect.isawaitable(outputs):
            outputs = await outputs
        return _normalize_outputs(outputs)