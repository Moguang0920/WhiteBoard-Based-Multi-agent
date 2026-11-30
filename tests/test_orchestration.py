from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from bb import Board, Budget, CallableEngine, artifact
from bb.artifacts import AgentFailed, type_name_of


@artifact(name="t.Start")
class Start(BaseModel):
    n: int = 1


@artifact(name="t.Flag")
class Flag(BaseModel):
    n: int = 1


@artifact(name="t.EmptyContainer")
class EmptyContainer(BaseModel):
    findings: list[str] = []


@artifact(name="t.Report")
class Report(BaseModel):
    ok: bool = True


@artifact(name="t.Done")
class Done(BaseModel):
    ok: bool = True


async def test_pipeline_runs_agents_through_the_board():
    async with Board(store="memory://", mcp_config=[]) as board:

        async def flag(inputs, ctx):
            await asyncio.sleep(0.01)
            return [Flag(n=inputs[0].payload.n)]

        board.agent("first").consumes(Start).publishes(Flag).engine(CallableEngine(flag))
        board.agent("second").consumes(Flag).publishes(Done).engine(
            CallableEngine(lambda inputs, ctx: [Done()])
        )
        report = await board.run([Start(n=3)])

        assert report.status == "succeeded"
        assert report.steps == 2
        assert report.artifacts == 3
        assert report.duration_s >= 0
        assert report.agents["first"].executions == 1
        assert report.agents["second"].executions == 1
        assert report.budget is not None
        assert report.budget.steps == 2
        assert report.budget.tokens == 0
        done = await board.store.query(run_id=report.run_id, types={type_name_of(Done)})
        assert len(done) == 1
        assert done[0].produced_by == "second"


async def test_and_gate_triggers_on_empty_container():
    async with Board(store="memory://", mcp_config=[]) as board:

        async def auditor(inputs, ctx):
            return [EmptyContainer(findings=[])]

        board.agent("auditor").consumes(Start).publishes(EmptyContainer).engine(CallableEngine(auditor))
        board.agent("synth").consumes(Start, EmptyContainer).publishes(Report).engine(
            CallableEngine(lambda inputs, ctx: [Report()])
        )
        report = await board.run([Start()])
        assert report.status == "succeeded"
        assert report.steps == 2
        found = await board.store.query(run_id=report.run_id, types={type_name_of(Report)})
        assert len(found) == 1


async def test_budget_exceeded_stops_the_run():
    budget = Budget(max_steps=1, max_artifacts=100, max_tokens=1000, max_seconds=10)
    async with Board(store="memory://", mcp_config=[], budget=budget) as board:
        board.agent("a").consumes(Start).publishes(Flag).engine(
            CallableEngine(lambda inputs, ctx: [Flag()])
        )
        board.agent("b").consumes(Flag).publishes(Done).engine(
            CallableEngine(lambda inputs, ctx: [Done()])
        )
        report = await board.run([Start()])
        assert report.status == "budget_exceeded"
        assert report.steps == 1


async def test_agent_failure_becomes_a_typed_artifact():
    async with Board(store="memory://", mcp_config=[]) as board:

        async def boom(inputs, ctx):
            raise RuntimeError("boom")

        board.agent("bad").consumes(Start).publishes(Flag).engine(CallableEngine(boom)).max_retries(0)
        report = await board.run([Start()])
        assert report.status == "succeeded"
        assert len(report.failures) == 1
        assert report.failures[0].agent == "bad"
        assert report.agents["bad"].executions == 1
        assert report.agents["bad"].failures == 1
        failed = await board.store.query(run_id=report.run_id, types={type_name_of(AgentFailed)})
        assert len(failed) == 1
        assert failed[0].payload.error_type == "RuntimeError"
        lines = board.explain_untriggered("bad")
        assert any("dispatched=1" in line for line in lines)


async def test_runtime_budget_cancels_inflight_work():
    budget = Budget(max_steps=10, max_artifacts=100, max_tokens=1000, max_seconds=0.2)
    async with Board(store="memory://", mcp_config=[], budget=budget) as board:

        async def slow(inputs, ctx):
            await asyncio.sleep(2)
            return [Flag()]

        board.agent("slow").consumes(Start).publishes(Flag).engine(CallableEngine(slow))
        report = await board.run([Start()])
        assert report.status == "budget_exceeded"
        assert report.reason is not None
        assert "max_seconds" in report.reason
        assert report.agents["slow"].executions == 1
        leftover = [t for t in asyncio.all_tasks() if t.get_name().startswith("bb:")]
        assert leftover == []


async def test_run_timeout_cancels_pump_and_inflight():
    async with Board(store="memory://", mcp_config=[]) as board:

        async def slow(inputs, ctx):
            await asyncio.sleep(2)
            return [Flag()]

        board.agent("slow").consumes(Start).publishes(Flag).engine(CallableEngine(slow))
        report = await board.run([Start()], timeout=0.05)
        assert report.status == "timed_out"
        assert report.reason is not None
        leftover = [t for t in asyncio.all_tasks() if t.get_name().startswith("bb:")]
        assert leftover == []


async def test_external_cancellation_cancels_pump_and_inflight():
    async with Board(store="memory://", mcp_config=[]) as board:

        async def slow(inputs, ctx):
            await asyncio.sleep(2)
            return [Flag()]

        board.agent("slow").consumes(Start).publishes(Flag).engine(CallableEngine(slow))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(board.run([Start()]), timeout=0.05)
        await asyncio.sleep(0)
        assert board._active is None
        leftover = [t for t in asyncio.all_tasks() if t.get_name().startswith("bb:")]
        assert leftover == []


async def test_budget_is_rechecked_after_completion():
    budget = Budget(max_steps=10, max_artifacts=100, max_tokens=10, max_seconds=10)
    async with Board(store="memory://", mcp_config=[], budget=budget) as board:

        async def expensive(inputs, ctx):
            ctx.state.add_usage(1000, 500, agent="expensive")
            return [Flag()]

        board.agent("expensive").consumes(Start).publishes(Flag).engine(CallableEngine(expensive))
        report = await board.run([Start()])
        assert report.status == "budget_exceeded"
        assert report.reason is not None
        assert "max_tokens" in report.reason
        assert report.budget is not None
        assert report.budget.tokens == 1500
        assert report.agents["expensive"].total_tokens == 1500


async def test_invoke_publish_returns_the_stored_artifacts():
    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("only").consumes(Start).publishes(Flag).engine(
            CallableEngine(lambda inputs, ctx: [Flag(n=7)])
        )
        artifacts = await board.invoke("only", Start(), publish=True)
        assert len(artifacts) == 1
        stored = await board.store.query(
            run_id=artifacts[0].run_id, types={type_name_of(Flag)}
        )
        assert [a.id for a in stored] == [artifacts[0].id]
        assert artifacts[0].payload.n == 7
        assert board._active is None