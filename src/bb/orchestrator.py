from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .agent import AgentSpec
from .artifacts import AgentFailed, Artifact, make_artifact
from .context import RunContext
from .errors import BudgetExceeded, EngineContractError
from .scheduler import Scheduler, Task
from .store import BoardView, ConsumptionRecord

log = logging.getLogger("bb.orchestrator")

CANCEL_JOIN_TIMEOUT = 5.0


@dataclass
class Budget:
    max_steps: int = 200
    max_artifacts: int = 5000
    max_tokens: int = 500_000
    max_seconds: float = 600.0
    max_executions_per_agent: int = 20


@dataclass
class AgentFailureRecord:
    agent: str
    error_type: str
    message: str
    input_ids: list[str]


@dataclass
class AgentStats:
    executions: int = 0
    failures: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: int = 0
    tool_errors: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class BudgetUsage:
    steps: int
    max_steps: int
    artifacts: int
    max_artifacts: int
    tokens: int
    max_tokens: int
    seconds: float
    max_seconds: float
    max_agent_executions: int
    max_executions_per_agent: int


@dataclass
class RunState:
    run_id: str
    status: str = "running"
    steps: int = 0
    artifacts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0
    tool_errors: int = 0
    failures: list[AgentFailureRecord] = field(default_factory=list)
    agent_stats: dict[str, AgentStats] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def stats_for(self, agent: str) -> AgentStats:
        return self.agent_stats.setdefault(agent, AgentStats())

    def add_usage(self, prompt: int, completion: int, agent: str | None = None) -> None:
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        if agent:
            stats = self.stats_for(agent)
            stats.prompt_tokens += prompt
            stats.completion_tokens += completion

    def add_tool_call(self, agent: str | None = None) -> None:
        self.tool_calls += 1
        if agent:
            self.stats_for(agent).tool_calls += 1

    def add_tool_error(self, agent: str | None = None) -> None:
        self.tool_errors += 1
        if agent:
            self.stats_for(agent).tool_errors += 1

    def record_failure(self, record: AgentFailureRecord) -> None:
        self.failures.append(record)
        self.stats_for(record.agent).failures += 1


class Orchestrator:
    def __init__(
        self,
        specs: list[AgentSpec],
        *,
        store,
        mcp,
        tracer,
        budget: Budget,
        state: RunState,
        default_model: str,
        config: dict,
        fail_fast: bool = False,
    ) -> None:
        self.specs = specs
        self.store = store
        self.mcp = mcp
        self.tracer = tracer
        self.budget = budget
        self.state = state
        self.default_model = default_model
        self.config = config
        self.fail_fast = fail_fast
        self.scheduler = Scheduler(specs)
        self.queue: asyncio.Queue[Artifact] = asyncio.Queue()
        self.inflight: set[asyncio.Task] = set()
        self.agent_steps: dict[str, int] = {}
        self.idle = asyncio.Event()
        self._pump_task: asyncio.Task | None = None
        self._abort = False
        self.failure_message: str | None = None

    async def enqueue_artifact(self, artifact: Artifact) -> None:
        await self.store.append(artifact)
        self.state.artifacts += 1
        self.queue.put_nowait(artifact)

    def start_pump(self) -> None:
        if self._pump_task is None:
            self._pump_task = asyncio.create_task(self._pump_loop(), name=f"bb:pump:{self.state.run_id}")

    async def _pump_loop(self) -> None:
        try:
            while True:
                if self._abort:
                    break
                if self.inflight:
                    self.inflight = {t for t in self.inflight if not t.done()}
                if self.queue.empty() and not self.inflight:
                    break
                if not self.queue.empty():
                    artifact = self.queue.get_nowait()
                else:
                    try:
                        artifact = await asyncio.wait_for(self.queue.get(), timeout=0.05)
                    except TimeoutError:
                        self._check_runtime_budget()
                        continue
                for task in self.scheduler.on_artifact(artifact):
                    if self._abort:
                        break
                    self._check_dispatch_budget(task.agent)
                    self._spawn(task)
        except BudgetExceeded as exc:
            self.state.status = "budget_exceeded"
            self.failure_message = str(exc)
            self._abort = True
            self._cancel_inflight()
        except Exception as exc:  # noqa: BLE001 - orchestrator must never hang
            self.state.status = "failed"
            self.failure_message = f"orchestrator error: {exc!r}"
            self._abort = True
            self._cancel_inflight()
        finally:
            self.idle.set()

    def _check_dispatch_budget(self, spec: AgentSpec) -> None:
        b = self.budget
        if self.state.steps + 1 > b.max_steps:
            raise BudgetExceeded(f"max_steps={b.max_steps} reached")
        if self.state.artifacts >= b.max_artifacts:
            raise BudgetExceeded(f"max_artifacts={b.max_artifacts} reached")
        if self.state.total_tokens >= b.max_tokens:
            raise BudgetExceeded(f"max_tokens={b.max_tokens} reached")
        if self.agent_steps.get(spec.name, 0) >= b.max_executions_per_agent:
            raise BudgetExceeded(f"agent {spec.name!r} reached max_executions_per_agent={b.max_executions_per_agent}")
        if time.monotonic() - self.state.started > b.max_seconds:
            raise BudgetExceeded(f"max_seconds={b.max_seconds} exceeded")

    def _check_runtime_budget(self) -> None:
        if time.monotonic() - self.state.started > self.budget.max_seconds:
            raise BudgetExceeded(f"max_seconds={self.budget.max_seconds} exceeded")

    def _spawn(self, task: Task) -> None:
        self.state.steps += 1
        step = self.state.steps
        name = task.agent.name
        self.agent_steps[name] = self.agent_steps.get(name, 0) + 1
        t = asyncio.create_task(self._run_task(task, step), name=f"bb:{name}")
        self.inflight.add(t)
        t.add_done_callback(lambda done, agent=name: self._task_done(done, agent))

    def _task_done(self, task: asyncio.Task, agent: str) -> None:
        self.inflight.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("agent %s task crashed unexpectedly: %r", agent, exc)

    def _cancel_inflight(self) -> None:
        for t in list(self.inflight):
            t.cancel()

    async def _run_task(self, task: Task, step: int = 0) -> None:
        spec = task.agent
        if self._abort:
            return
        async with spec.semaphore:
            if self._abort:
                return
            self.state.stats_for(spec.name).executions += 1
            try:
                await self.store.record_consumption(
                    ConsumptionRecord(
                        run_id=self.state.run_id,
                        agent=spec.name,
                        subscription_id=task.subscription.id,
                        artifact_ids=[a.id for a in task.artifacts],
                        decided_at=datetime.now(UTC),
                    )
                )
                with self.tracer.span(
                    "agent.execute",
                    agent=spec.name,
                    step=step,
                    subscription_id=task.subscription.id,
                    trigger_count=len(task.artifacts),
                    artifact_ids=[a.id for a in task.artifacts],
                    input_types=[a.type for a in task.artifacts],
                ):
                    outputs = await self._evaluate_with_retries(task)
                    for out in outputs:
                        if self._abort:
                            return
                        artifact = make_artifact(out, produced_by=spec.name, run_id=self.state.run_id)
                        with self.tracer.span("publish", artifact_type=artifact.type, artifact_id=artifact.id):
                            await self.enqueue_artifact(artifact)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - failures become typed artifacts
                record = AgentFailureRecord(
                    agent=spec.name,
                    error_type=type(exc).__name__,
                    message=str(exc)[:1000],
                    input_ids=[a.id for a in task.artifacts],
                )
                self.state.record_failure(record)
                if not self._abort:
                    try:
                        failed = make_artifact(
                            AgentFailed(
                                agent=spec.name,
                                error_type=type(exc).__name__,
                                message=str(exc)[:1000],
                                input_ids=[a.id for a in task.artifacts],
                            ),
                            produced_by=spec.name,
                            run_id=self.state.run_id,
                        )
                        await self.enqueue_artifact(failed)
                    except Exception:
                        pass
                if self.fail_fast:
                    self.state.status = "failed"
                    self._abort = True
                    if self.failure_message is None:
                        self.failure_message = f"agent {spec.name!r} failed: {type(exc).__name__}: {exc}"
                    self._cancel_inflight()

    async def _evaluate_with_retries(self, task: Task) -> list:
        last_error: Exception | None = None
        attempts = task.agent.max_retries + 1
        view = BoardView(self.store, self.state.run_id, task.agent.subscribed_types)
        for attempt in range(attempts):
            try:
                ctx = RunContext(
                    run_id=self.state.run_id,
                    store=view,
                    tracer=self.tracer,
                    state=self.state,
                    mcp=self.mcp,
                    default_model=self.default_model,
                    config=self.config,
                    agent_name=task.agent.name,
                )
                outputs = await task.agent.engine.evaluate(
                    agent=task.agent, ctx=ctx, inputs=task.artifacts
                )
                self._validate_outputs(task.agent, outputs)
                return outputs
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - retry policy
                last_error = exc
                if attempt < attempts - 1:
                    await asyncio.sleep(0.5 * (attempt + 1))
        assert last_error is not None
        raise last_error

    def _validate_outputs(self, spec: AgentSpec, outputs: list) -> None:
        if not isinstance(outputs, list):
            raise EngineContractError(f"agent {spec.name!r}: engine must return a list")
        allowed = tuple(spec.publish_types)
        for out in outputs:
            if not isinstance(out, allowed):
                raise EngineContractError(
                    f"agent {spec.name!r}: produced {type(out).__name__}, "
                    f"declared {[t.__name__ for t in spec.publish_types]}"
                )

    async def wait_idle(self, timeout: float | None) -> None:
        try:
            if timeout is None:
                await self.idle.wait()
            else:
                try:
                    await asyncio.wait_for(self.idle.wait(), timeout)
                except TimeoutError:
                    self.state.status = "timed_out"
                    await self._cancel_and_join(reason=f"run exceeded timeout={timeout}s")
                    return
        except asyncio.CancelledError:
            self.state.status = "cancelled"
            await self._cancel_and_join(reason="run was cancelled")
            raise
        if self._pump_task is not None:
            await asyncio.gather(self._pump_task, return_exceptions=True)
        if self._abort:
            await self._cancel_and_join()
        else:
            await self._drain_inflight()

    async def _cancel_and_join(self, reason: str | None = None) -> None:
        if reason and self.failure_message is None:
            self.failure_message = reason
        self._abort = True
        pump = self._pump_task
        if pump is not None:
            pump.cancel()
        self._cancel_inflight()
        self.idle.set()
        try:
            if pump is not None:
                await asyncio.gather(pump, return_exceptions=True)
        finally:
            # Best-effort even when a second cancellation interrupts the join.
            pending = list(self.inflight)
            still: set[asyncio.Task] = set()
            if pending:
                try:
                    _done, still = await asyncio.wait(pending, timeout=CANCEL_JOIN_TIMEOUT)
                finally:
                    for t in pending:
                        if not t.done():
                            t.cancel()
                    self.inflight.clear()
            for t in still:
                if not t.done():
                    log.warning(
                        "agent task %s ignored cancellation for %.1fs; detaching",
                        t.get_name(),
                        CANCEL_JOIN_TIMEOUT,
                    )

    async def _drain_inflight(self) -> None:
        pending = list(self.inflight)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            self.inflight.difference_update(pending)

    def cancel(self) -> None:
        self.state.status = "cancelled"
        self._abort = True
        if self._pump_task is not None:
            self._pump_task.cancel()
        self._cancel_inflight()
        self.idle.set()