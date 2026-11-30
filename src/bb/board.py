from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .agent import AgentBuilder, AgentSpec, engine_requires_single_output
from .artifacts import Artifact, make_artifact, model_class, type_name_of
from .context import RunContext
from .errors import BBError
from .ids import new_id
from .mcp.manager import MCPManager, ServerConfig, default_server_configs, load_mcp_config
from .orchestrator import AgentFailureRecord, AgentStats, Budget, BudgetUsage, Orchestrator, RunState
from .store import BoardView, resolve_store
from .tracing import Tracer


@dataclass
class RunReport:
    run_id: str
    status: str
    steps: int
    artifacts: int
    tokens: dict[str, int]
    cost_usd: float
    tool_calls: int
    tool_errors: int
    failures: list[AgentFailureRecord] = field(default_factory=list)
    duration_s: float = 0.0
    agents: dict[str, AgentStats] = field(default_factory=dict)
    budget: BudgetUsage | None = None
    reason: str | None = None


@dataclass
class _ActiveRun:
    run_id: str
    state: RunState
    tracer: Tracer
    orchestrator: Orchestrator


class Board:
    def __init__(
        self,
        model: str | None = None,
        store: str | object = "sqlite://.bb/blackboard.db",
        *,
        mcp_config: str | Path | list[ServerConfig] | None = None,
        budget: Budget | None = None,
        fail_fast: bool = False,
        tracer_dir: str | Path = ".bb/traces",
        reports_dir: str | Path = ".bb/reports",
        allow_write_tools: bool = False,
    ) -> None:
        os.environ.setdefault("OLLAMA_API_BASE", "http://localhost:11434")
        self.model = model or os.environ.get("BB_MODEL", "ollama/gemma4:12b")
        self.store = resolve_store(store) if isinstance(store, str) else store
        self.mcp_config = mcp_config
        self.budget = budget or Budget()
        self.fail_fast = fail_fast
        self.tracer_dir = Path(tracer_dir)
        self.config = {"reports_dir": str(reports_dir)}
        self.allow_write_tools = allow_write_tools
        self._builders: dict[str, AgentBuilder] = {}
        self._specs: list[AgentSpec] | None = None
        self._mcp: MCPManager | None = None
        self._active: _ActiveRun | None = None
        self._start_lock = asyncio.Lock()
        self._last_scheduler = None
        self._last_run_id: str | None = None
        self._closed = False

    # ---------------------------------------------------------------- DSL
    def agent(self, name: str) -> AgentBuilder:
        if name in self._builders:
            raise BBError(f"agent {name!r} is already declared")
        builder = AgentBuilder(name)
        self._builders[name] = builder
        return builder

    def compile(self) -> list[AgentSpec]:
        if self._specs is None:
            specs: list[AgentSpec] = []
            seen: set[str] = set()
            for builder in self._builders.values():
                spec = builder.build()
                engine_requires_single_output(spec)
                if spec.name in seen:
                    raise BBError(f"duplicate agent name {spec.name!r}")
                seen.add(spec.name)
                for sub in spec.subscriptions:
                    for tname in sub.type_counts:
                        if model_class(tname) is None:
                            raise BBError(f"agent {spec.name!r}: artifact type {tname!r} is not registered")
                for out_type in spec.publish_types:
                    if model_class(type_name_of(out_type)) is None:
                        raise BBError(f"agent {spec.name!r}: output type {out_type!r} is not registered")
                specs.append(spec)
            self._specs = specs
        return self._specs

    def _server_configs(self) -> list[ServerConfig]:
        if self.mcp_config is None:
            return default_server_configs()
        if isinstance(self.mcp_config, (str, Path)):
            return load_mcp_config(self.mcp_config)
        return list(self.mcp_config)

    async def _ensure_started(self) -> None:
        if self._closed:
            raise BBError("board is closed")
        specs = self.compile()
        if self._mcp is not None:
            return
        async with self._start_lock:
            if self._mcp is not None:
                return
            if self._closed:
                raise BBError("board is closed")
            configs = self._server_configs()
            server_ids = {c.id for c in configs}
            for spec in specs:
                for tool in spec.tools:
                    if tool.server not in server_ids:
                        raise BBError(
                            f"agent {spec.name!r} binds tool {tool.name!r} to unknown MCP server {tool.server!r}"
                        )
            manager = MCPManager(configs, allow_write=self.allow_write_tools)
            try:
                await manager.start()
            except BaseException:
                with contextlib.suppress(Exception):
                    await manager.stop()
                raise
            if self._closed:
                with contextlib.suppress(Exception):
                    await manager.stop()
                raise BBError("board is closed")
            self._mcp = manager

    # ------------------------------------------------------------- runtime
    def _new_active(self) -> _ActiveRun:
        run_id = new_id("run_")
        tracer = Tracer(self.tracer_dir / f"run_{run_id}.jsonl", run_id)
        state = RunState(run_id=run_id)
        orchestrator = Orchestrator(
            self._specs or [],
            store=self.store,
            mcp=self._mcp,
            tracer=tracer,
            budget=self.budget,
            state=state,
            default_model=self.model,
            config=self.config,
            fail_fast=self.fail_fast,
        )
        return _ActiveRun(run_id=run_id, state=state, tracer=tracer, orchestrator=orchestrator)

    async def publish(self, *models) -> None:
        await self._ensure_started()
        if self._closed:
            raise BBError("board is closed")
        if self._active is None:
            self._active = self._new_active()
        for model in models:
            artifact = make_artifact(model, produced_by="__input__", run_id=self._active.run_id)
            await self._active.orchestrator.enqueue_artifact(artifact)

    async def run(self, inputs: Sequence | None = None, timeout: float | None = None) -> RunReport:
        await self._ensure_started()
        if self._closed:
            raise BBError("board is closed")
        if self._active is not None:
            raise BBError("a run is already active; call run_until_idle() first")
        active = self._active = self._new_active()
        try:
            for model in inputs or []:
                artifact = make_artifact(model, produced_by="__input__", run_id=active.run_id)
                await active.orchestrator.enqueue_artifact(artifact)
            if self._closed:
                raise BBError("board was closed while starting the run")
            return await self._finish(timeout, active)
        except BaseException:
            if self._active is active:
                await self._abort_active(active)
            raise

    async def run_until_idle(self, timeout: float | None = None) -> RunReport:
        await self._ensure_started()
        if self._closed:
            raise BBError("board is closed")
        if self._active is None:
            self._active = self._new_active()
        active = self._active
        return await self._finish(timeout, active)

    async def _finish(self, timeout: float | None, active: _ActiveRun | None = None) -> RunReport:
        active = active or self._active
        if active is None:
            raise BBError("no active run; it may have been cancelled")
        try:
            active.orchestrator.start_pump()
            await active.orchestrator.wait_idle(timeout)
            state = active.state
            max_agent_executions = max(
                (stats.executions for stats in state.agent_stats.values()), default=0
            )
            elapsed = _elapsed(state)
            if state.status == "running":
                overrun = _budget_overrun(state, self.budget, elapsed, max_agent_executions)
                if overrun is not None:
                    state.status = "budget_exceeded"
                    active.orchestrator.failure_message = overrun
                elif self.fail_fast and state.failures:
                    state.status = "failed"
                    if active.orchestrator.failure_message is None:
                        first = state.failures[0]
                        active.orchestrator.failure_message = (
                            f"agent {first.agent!r} failed: {first.error_type}: {first.message}"
                        )
                else:
                    state.status = "succeeded"
            limits = self.budget
            report = RunReport(
                run_id=state.run_id,
                status=state.status,
                steps=state.steps,
                artifacts=state.artifacts,
                tokens={
                    "prompt": state.prompt_tokens,
                    "completion": state.completion_tokens,
                    "total": state.total_tokens,
                },
                cost_usd=round(state.cost_usd, 6),
                tool_calls=state.tool_calls,
                tool_errors=state.tool_errors,
                failures=list(state.failures),
                duration_s=round(elapsed, 3),
                agents={name: replace(stats) for name, stats in state.agent_stats.items()},
                budget=BudgetUsage(
                    steps=state.steps,
                    max_steps=limits.max_steps,
                    artifacts=state.artifacts,
                    max_artifacts=limits.max_artifacts,
                    tokens=state.total_tokens,
                    max_tokens=limits.max_tokens,
                    seconds=round(elapsed, 3),
                    max_seconds=limits.max_seconds,
                    max_agent_executions=max_agent_executions,
                    max_executions_per_agent=limits.max_executions_per_agent,
                ),
                reason=active.orchestrator.failure_message,
            )
            self._last_scheduler = active.orchestrator.scheduler
            self._last_run_id = state.run_id
            return report
        finally:
            if self._active is active:
                self._active = None

    async def invoke(self, agent_name: str, *inputs, publish: bool = False) -> list[Artifact]:
        await self._ensure_started()
        if self._closed:
            raise BBError("board is closed")
        specs = self._specs or []
        spec = next((s for s in specs if s.name == agent_name), None)
        if spec is None:
            raise BBError(f"unknown agent {agent_name!r}")
        if publish:
            if self._active is not None:
                raise BBError("a run is already active; call run_until_idle() first")
            active: _ActiveRun | None = self._new_active()
            self._active = active
            run_id, tracer, state = active.run_id, active.tracer, active.state
        else:
            active = None
            run_id = new_id("run_invoke_")
            tracer = Tracer(self.tracer_dir / f"run_{run_id}.jsonl", run_id)
            state = RunState(run_id=run_id)
        ctx = RunContext(
            run_id=run_id,
            store=BoardView(self.store, run_id, spec.subscribed_types),
            tracer=tracer,
            state=state,
            mcp=self._mcp,
            default_model=self.model,
            config=self.config,
            agent_name=spec.name,
        )
        try:
            input_artifacts = [make_artifact(m, produced_by="__input__", run_id=run_id) for m in inputs]
            with tracer.span("agent.invoke", agent=agent_name):
                outputs = await spec.engine.evaluate(agent=spec, ctx=ctx, inputs=input_artifacts)
            artifacts = [make_artifact(out, produced_by=spec.name, run_id=run_id) for out in outputs]
            if active is None:
                return artifacts
            for artifact in artifacts:
                await active.orchestrator.enqueue_artifact(artifact)
            await self._finish(None, active)
            return artifacts
        except BaseException:
            if active is not None and self._active is active:
                await self._abort_active(active)
            raise

    def explain_untriggered(self, agent_name: str, run_id: str | None = None) -> list[str]:
        if self._last_scheduler is None:
            return ["no completed run on this board"]
        if run_id is not None and run_id != self._last_run_id:
            return [f"only the most recent run ({self._last_run_id}) can be explained"]
        return self._last_scheduler.explain(agent_name)

    async def cancel(self) -> None:
        active = self._active
        if active is not None:
            await self._abort_active(active)

    async def _abort_active(self, active: _ActiveRun) -> None:
        try:
            active.orchestrator.cancel()
            await active.orchestrator.wait_idle(0.2)
        finally:
            if self._active is active:
                self._active = None

    async def aclose(self) -> None:
        async with self._start_lock:
            if self._closed:
                return
            active = self._active
            if active is not None:
                await self._abort_active(active)
            if self._mcp is not None:
                await self._mcp.stop()
                self._mcp = None
            close = getattr(self.store, "close", None)
            if callable(close):
                close()
            self._closed = True

    async def __aenter__(self) -> Board:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()


def _elapsed(state: RunState) -> float:
    import time

    return time.monotonic() - state.started


def _budget_overrun(
    state: RunState, budget: Budget, elapsed: float, max_agent_executions: int
) -> str | None:
    checks = (
        (state.steps > budget.max_steps, f"max_steps={budget.max_steps} exceeded (used {state.steps})"),
        (
            state.artifacts > budget.max_artifacts,
            f"max_artifacts={budget.max_artifacts} exceeded (used {state.artifacts})",
        ),
        (
            state.total_tokens > budget.max_tokens,
            f"max_tokens={budget.max_tokens} exceeded (used {state.total_tokens})",
        ),
        (
            elapsed > budget.max_seconds,
            f"max_seconds={budget.max_seconds} exceeded (used {elapsed:.3f}s)",
        ),
        (
            max_agent_executions > budget.max_executions_per_agent,
            f"max_executions_per_agent={budget.max_executions_per_agent} exceeded "
            f"(used {max_agent_executions})",
        ),
    )
    for exceeded, message in checks:
        if exceeded:
            return message
    return None